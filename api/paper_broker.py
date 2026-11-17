"""
PaperBroker — drop-in replacement for TradierTradingProvider.

Simulates order placement and fill detection using live market data.
No real orders are sent. All state is in-memory (reset on restart).

Usage:
    broker = PaperBroker(starting_cash=25_000)
    # Pass to AutoTrader as trading_provider=broker
    # Call broker.tick(market_provider) in the position monitor loop
    #   before check_fills_and_place_exits so fills are detected.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# AutoPilot's paper money per session (Trade Research has its own account: trade_research/paper.py)
DEFAULT_STARTING_CASH = 25_000

_BUY_SIDES  = {"buy", "buy_to_cover"}
_SELL_SIDES = {"sell", "sell_short"}


def _d(value) -> Decimal:
    try:
        return Decimal(str(value)) if value is not None else Decimal("0")
    except Exception:
        return Decimal("0")


class PaperBroker:
    """
    In-memory paper broker that mimics TradierTradingProvider's interface.

    tick(market_provider) must be called once per monitor cycle so that
    limit/stop orders are simulated against live quotes.
    """

    def __init__(
        self,
        starting_cash: float = 25_000.0,
        on_fill: Optional[Callable[[dict, Decimal], None]] = None,
    ) -> None:
        self._lock    = threading.Lock()
        self._counter = 0
        # Order IDs are stored in auto_position.entry_order_id (UNIQUE) across
        # sessions, so a per-broker counter alone would repeat PAPER-000001
        # every day. The creation timestamp keeps IDs unique between sessions.
        self._id_prefix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        self._on_fill = on_fill  # called after every fill: (order_dict, fill_price)
        self._orders: Dict[str, dict]    = {}   # order_id → order
        self._positions: Dict[str, dict] = {}   # symbol → position
        self._cash          = Decimal(str(starting_cash))
        self._realized_pnl  = Decimal("0")
        self._starting_cash = Decimal(str(starting_cash))
        self._wins          = 0
        self._losses        = 0

    # ── ID generator ─────────────────────────────────────────────────────────

    def _new_id(self) -> str:
        with self._lock:
            self._counter += 1
            return f"PAPER-{self._id_prefix}-{self._counter:06d}"

    # ── Order placement (mirrors TradierTradingProvider public API) ───────────

    def place_equity_limit_order(
        self, *, symbol: str, side: str, quantity: int,
        price, duration: str = "day", preview: bool = False, tag=None,
    ) -> dict:
        if preview:
            return {
                "order": {
                    "id": None,
                    "status": "preview",
                    "symbol": symbol.upper(),
                    "side": side,
                    "quantity": quantity,
                    "type": "limit",
                    "price": float(_d(price)),
                    "duration": duration,
                    "tag": tag,
                }
            }

        oid = self._new_id()
        with self._lock:
            self._orders[oid] = {
                "id": oid, "symbol": symbol.upper(), "side": side,
                "quantity": quantity, "type": "limit",
                "price": _d(price), "stop": None,
                "status": "open", "avg_fill_price": None,
                "tag": tag, "class": "equity",
                "created_at": datetime.now(timezone.utc),
                "oco_siblings": [],
            }
        logger.info("PAPER order %s: %s %s x%s @ %s", oid, side.upper(), symbol, quantity, price)
        return {"order": {"id": oid, "status": "open"}}

    def place_oco_exit(
        self, *, symbol: str, side: str, quantity: int,
        profit_price, stop_price, duration: str = "day", tag=None,
    ) -> dict:
        profit_id = self._new_id()
        stop_id   = self._new_id()
        with self._lock:
            self._orders[profit_id] = {
                "id": profit_id, "symbol": symbol.upper(), "side": side,
                "quantity": quantity, "type": "limit",
                "price": _d(profit_price), "stop": None,
                "status": "open", "avg_fill_price": None,
                "tag": tag, "class": "oco",
                "created_at": datetime.now(timezone.utc),
                "oco_siblings": [stop_id],
            }
            self._orders[stop_id] = {
                "id": stop_id, "symbol": symbol.upper(), "side": side,
                "quantity": quantity, "type": "stop",
                "price": None, "stop": _d(stop_price),
                "status": "open", "avg_fill_price": None,
                "tag": tag, "class": "oco",
                "created_at": datetime.now(timezone.utc),
                "oco_siblings": [profit_id],
            }
        logger.info(
            "PAPER OCO %s: %s x%s | profit@%s stop@%s",
            symbol, side.upper(), quantity, profit_price, stop_price,
        )
        return {"order": {"id": profit_id, "status": "open"}}

    def place_market_order(
        self, *, symbol: str, side: str, quantity: int,
        duration: str = "day", tag=None,
    ) -> dict:
        oid = self._new_id()
        with self._lock:
            self._orders[oid] = {
                "id": oid, "symbol": symbol.upper(), "side": side,
                "quantity": quantity, "type": "market",
                "price": None, "stop": None,
                "status": "open", "avg_fill_price": None,
                "tag": tag, "class": "equity",
                "created_at": datetime.now(timezone.utc),
                "oco_siblings": [],
            }
        logger.info("PAPER market %s: %s x%s", symbol, side.upper(), quantity)
        return {"order": {"id": oid, "status": "open"}}

    def cancel_order(self, order_id) -> dict:
        oid = str(order_id)
        with self._lock:
            order = self._orders.get(oid)
            if order and order["status"] == "open":
                order["status"] = "canceled"
                logger.info("PAPER cancel %s (%s %s)", oid, order["side"], order["symbol"])
        return {"order": {"id": oid, "status": "canceled"}}

    # ── Fetch methods (return Tradier-compatible JSON) ────────────────────────

    def fetch_orders(self) -> dict:
        with self._lock:
            orders = [self._serialize_order(o) for o in self._orders.values()]
        if not orders:
            return {"orders": "null"}
        return {"orders": {"order": orders if len(orders) > 1 else orders[0]}}

    def fetch_positions(self) -> dict:
        with self._lock:
            positions = [self._serialize_position(p) for p in self._positions.values() if p["quantity"] != 0]
        if not positions:
            return {"positions": "null"}
        return {"positions": {"position": positions if len(positions) > 1 else positions[0]}}

    def fetch_balances(self) -> dict:
        with self._lock:
            cash = float(self._cash)
            realized = float(self._realized_pnl)
            mkt_value = sum(float(p["quantity"]) * float(p["avg_price"]) for p in self._positions.values())
        return {
            "balances": {
                "total_cash":       cash,
                "total_equity":     cash + mkt_value,
                "market_value":     mkt_value,
                "open_pl":          0.0,
                "close_pl":         realized,
                "account_type":     "paper",
                "pending_orders_count": 0,
            }
        }

    # ── Stubs for methods called by main.py (not used by AutoTrader directly) ─

    def fetch_order(self, order_id) -> dict:
        oid = str(order_id)
        with self._lock:
            order = self._orders.get(oid)
        if order:
            return {"order": self._serialize_order(order)}
        return {"order": {}}

    def change_order(self, order_id, *, order_type, duration, price, tag=None) -> dict:
        oid = str(order_id)
        with self._lock:
            order = self._orders.get(oid)
            if order and order["status"] == "open":
                order["price"] = _d(price)
        return {"order": {"id": oid, "status": "open"}}

    # ── Tick — simulate fills against live prices ─────────────────────────────

    def tick(self, market_provider) -> None:
        """
        Check each open order against live bid/ask and fill if conditions met.
        Must be called once per monitor cycle BEFORE check_fills_and_place_exits.
        """
        with self._lock:
            open_orders = [o for o in self._orders.values() if o["status"] == "open"]

        if not open_orders:
            return

        symbols = list({o["symbol"] for o in open_orders})
        try:
            quotes = market_provider.fetch_batch_quotes(symbols)
        except Exception:
            logger.debug("PaperBroker.tick: quote fetch failed — skipping this cycle")
            return

        for order in open_orders:
            symbol = order["symbol"]
            quote  = quotes.get(symbol, {})

            try:
                last = _d(quote.get("last") or 0)
                ask  = _d(quote.get("ask")  or 0) or last
                bid  = _d(quote.get("bid")  or 0) or last
            except Exception:
                continue

            if not last:
                continue

            fill_price = self._check_fill_price(order, ask, bid, last)
            if fill_price is not None:
                self._execute_fill(order["id"], fill_price)

    def _check_fill_price(self, order: dict, ask: Decimal, bid: Decimal, last: Decimal) -> Optional[Decimal]:
        """Return fill price if this order should fill now, else None."""
        side  = order["side"]
        otype = order["type"]

        if otype == "market":
            return ask if side in _BUY_SIDES else bid

        if otype == "limit":
            limit = order["price"]
            if side in _BUY_SIDES:
                # Buy limit: fill when ask drops to/below limit
                return limit if ask and ask <= limit else None
            else:
                # Sell limit: fill when bid rises to/above limit
                return limit if bid and bid >= limit else None

        if otype == "stop":
            stop = order["stop"]
            if side in _SELL_SIDES:
                # Stop loss (long position): fill when bid falls to/below stop
                return bid if bid and bid <= stop else None
            else:
                # Buy stop: fill when ask rises to/above stop
                return ask if ask and ask >= stop else None

        return None

    def _execute_fill(self, order_id: str, fill_price: Decimal) -> None:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None or order["status"] != "open":
                return

            order["status"]         = "filled"
            order["avg_fill_price"] = fill_price

            symbol   = order["symbol"]
            side     = order["side"]
            quantity = order["quantity"]

            pos = self._positions.get(symbol, {
                "symbol": symbol, "quantity": 0, "avg_price": Decimal("0"),
            })

            realized = self._apply_fill_to_position(pos, side, quantity, fill_price)
            if pos["quantity"] == 0:
                self._positions.pop(symbol, None)
            else:
                self._positions[symbol] = pos

            if realized is not None:
                self._realized_pnl += realized
                if realized > 0:
                    self._wins += 1
                elif realized < 0:
                    self._losses += 1

            # Cancel the other leg of any OCO pair
            for sibling_id in order.get("oco_siblings", []):
                sibling = self._orders.get(sibling_id)
                if sibling and sibling["status"] == "open":
                    sibling["status"] = "canceled"

        logger.info(
            "PAPER FILL %s: %s %s x%s @ %s | realized_pnl=%s",
            order_id, order["side"].upper(), order["symbol"],
            order["quantity"], fill_price, self._realized_pnl,
        )

        if self._on_fill:
            try:
                self._on_fill(dict(order), fill_price)
            except Exception:
                logger.exception("PaperBroker on_fill callback failed")

    def _apply_fill_to_position(
        self,
        pos: dict,
        side: str,
        quantity: int,
        fill_price: Decimal,
    ) -> Optional[Decimal]:
        """Apply a fill to signed paper inventory and return realized P&L, if any."""
        remaining = Decimal(str(quantity))
        realized = Decimal("0")
        closed_any = False

        def close_long(qty: Decimal) -> None:
            nonlocal realized, closed_any
            realized += qty * (fill_price - pos["avg_price"])
            pos["quantity"] -= int(qty)
            self._cash += qty * fill_price
            closed_any = True

        def close_short(qty: Decimal) -> None:
            nonlocal realized, closed_any
            realized += qty * (pos["avg_price"] - fill_price)
            pos["quantity"] += int(qty)
            self._cash -= qty * fill_price
            closed_any = True

        def open_long(qty: Decimal) -> None:
            old_qty = Decimal(str(max(pos["quantity"], 0)))
            old_cost = old_qty * pos["avg_price"]
            new_qty = old_qty + qty
            pos["avg_price"] = (old_cost + qty * fill_price) / new_qty if new_qty else Decimal("0")
            pos["quantity"] += int(qty)
            self._cash -= qty * fill_price

        def open_short(qty: Decimal) -> None:
            old_qty = Decimal(str(abs(min(pos["quantity"], 0))))
            old_cost = old_qty * pos["avg_price"]
            new_qty = old_qty + qty
            pos["avg_price"] = (old_cost + qty * fill_price) / new_qty if new_qty else Decimal("0")
            pos["quantity"] -= int(qty)
            self._cash += qty * fill_price

        if side == "buy":
            if pos["quantity"] < 0:
                qty = min(remaining, Decimal(str(abs(pos["quantity"]))))
                close_short(qty)
                remaining -= qty
                if pos["quantity"] == 0:
                    pos["avg_price"] = Decimal("0")
            if remaining > 0:
                open_long(remaining)
        elif side == "buy_to_cover":
            if pos["quantity"] < 0:
                qty = min(remaining, Decimal(str(abs(pos["quantity"]))))
                close_short(qty)
                remaining -= qty
                if pos["quantity"] == 0:
                    pos["avg_price"] = Decimal("0")
            if remaining > 0:
                logger.warning("PAPER over-cover for %s — ignoring excess quantity %s", pos["symbol"], remaining)
        elif side == "sell":
            if pos["quantity"] > 0:
                qty = min(remaining, Decimal(str(pos["quantity"])))
                close_long(qty)
                remaining -= qty
                if pos["quantity"] == 0:
                    pos["avg_price"] = Decimal("0")
            if remaining > 0:
                logger.warning("PAPER phantom sell for %s — ignoring excess quantity %s", pos["symbol"], remaining)
        elif side == "sell_short":
            if pos["quantity"] > 0:
                qty = min(remaining, Decimal(str(pos["quantity"])))
                close_long(qty)
                remaining -= qty
                if pos["quantity"] == 0:
                    pos["avg_price"] = Decimal("0")
            if remaining > 0:
                open_short(remaining)
        else:
            logger.warning("PAPER unsupported side %s for %s", side, pos["symbol"])

        return realized if closed_any else None

    # ── Stats ─────────────────────────────────────────────────────────────────

    def paper_stats(self) -> dict:
        """Return paper trading summary for UI display."""
        with self._lock:
            cash      = float(self._cash)
            realized  = float(self._realized_pnl)
            open_pos  = sum(1 for p in self._positions.values() if p["quantity"] != 0)
            fills     = sum(1 for o in self._orders.values() if o["status"] == "filled")
            wins      = self._wins
            losses    = self._losses
        closed_trades = wins + losses
        win_rate = round(wins / closed_trades * 100, 1) if closed_trades else None
        return {
            "realized_pnl":   realized,
            "cash":           cash,
            "open_positions": open_pos,
            "filled_orders":  fills,
            "wins":           wins,
            "losses":         losses,
            "win_rate":       win_rate,
        }

    # ── Serializers ───────────────────────────────────────────────────────────

    def _serialize_order(self, order: dict) -> dict:
        filled = order["status"] == "filled"
        executed = order["quantity"] if filled else int(order.get("exec_quantity") or 0)
        return {
            "id":              order["id"],
            "symbol":          order["symbol"],
            "side":            order["side"],
            "quantity":        order["quantity"],
            "type":            order["type"],
            "price":           float(order["price"]) if order.get("price") else None,
            "stop":            float(order["stop"])  if order.get("stop")  else None,
            "status":          order["status"],
            "avg_fill_price":  float(order["avg_fill_price"]) if order.get("avg_fill_price") else None,
            "exec_quantity":   executed,
            "remaining_quantity": max(0, order["quantity"] - executed),
            "last_fill_quantity": executed if filled else int(order.get("last_fill_quantity") or 0),
            "tag":             order.get("tag"),
            "class":           order.get("class", "equity"),
        }

    def _serialize_position(self, pos: dict) -> dict:
        qty = pos["quantity"]
        avg = float(pos["avg_price"])
        return {
            "symbol":        pos["symbol"],
            "quantity":      qty,
            "average_price": avg,
            "cost_basis":    abs(qty) * avg,
        }
