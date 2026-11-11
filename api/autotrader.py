"""
AutoTrader — fully automated intraday scalp trading engine.

Fixed entry risk per trade (configurable via env vars/API):
  AUTO_STOP_LOSS      default $0.50 per share initial stop
  trail_amount        default $0.40 per share trailing stop

Trade flow:
  1. Signal loop (every scan_interval seconds, within session window):
       scan configured symbols → qualify scalp candidates → validate risk
       → place entry limit order
  2. Position monitor (every monitor_interval seconds):
       detect filled entries → manage a trailing stop exit
       cancel stale unfilled entries (entry_timeout_seconds)
  3. EOD flat (at session_end ET):
       cancel all open orders → market-close all positions

All events are journaled to the trade_journal table.
All positions are tracked in the auto_position table.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from api.database import (
    auto_position_cancel,
    auto_position_close,
    auto_position_create,
    auto_position_list,
    auto_position_set_fill,
    journal_add,
    journal_events_since,
    paper_session_create,
    paper_session_close,
    paper_trade_open,
    paper_trade_close,
    paper_trade_close_all_open,
)
from api.market_regime import MarketRegime
from api.risk import compute_exit_prices, load_risk_config, minimal_portfolio, validate_order
from stock_finder import Scanner, ScanConfig, ScanMode
from stock_finder.config import GateConfig, WeightConfig
from stock_finder.data_providers import MarketDataProvider
from stock_finder.model import Bias, TickerOutcome
from stock_finder.providers.news_yfinance import YFinanceNewsProvider
from stock_finder.providers.tradier_provider import TradierTradingProvider

# PaperBroker imported lazily to avoid circular issues; type-hint only here.
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from api.paper_broker import PaperBroker

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
_FILLED = {"filled", "partially_filled"}
_ACTIVE = {"pending", "open", "partially_filled"}

# Sectors confirmed by research to have reliable intraday momentum + orderly execution.
# ETFs (SPY, QQQ) return sector=None from yfinance and are always allowed.
_ALLOWED_SECTORS = frozenset({
    "Technology",
    "Financial Services",
    "Energy",
    "Industrials",
    "Consumer Cyclical",
    "Communication Services",
    "Basic Materials",
})

# Daily cache keyed by "SYMBOL:YYYY-MM-DD" so it refreshes automatically at midnight ET.
# Stores: {sector, short_pct, earnings_blackout}
_symbol_meta_cache: dict = {}


def _fetch_symbol_meta(symbol: str) -> dict:
    """Fetch sector, short interest %, and earnings proximity from yfinance. Cached daily."""
    today_str = datetime.now(_ET).date().isoformat()
    cache_key = f"{symbol}:{today_str}"
    if cache_key in _symbol_meta_cache:
        return _symbol_meta_cache[cache_key]

    result: dict = {"sector": None, "short_pct": None, "earnings_blackout": False}
    try:
        import yfinance as yf

        tk = yf.Ticker(symbol)
        info = tk.info or {}
        result["sector"] = info.get("sector")
        raw_si = info.get("shortPercentOfFloat")
        result["short_pct"] = float(raw_si) if raw_si is not None else None

        # Earnings proximity check (3-day window)
        try:
            cal = tk.calendar
            today = datetime.now(_ET).date()
            cutoff = today + timedelta(days=3)
            dates: list = []
            if isinstance(cal, dict):
                raw = cal.get("Earnings Date", [])
                dates = raw if isinstance(raw, list) else ([raw] if raw else [])
            elif hasattr(cal, "loc"):
                try:
                    raw = cal.loc["Earnings Date"]
                    dates = raw.tolist() if hasattr(raw, "tolist") else [raw]
                except Exception:
                    dates = []
            for d in dates:
                if d is None:
                    continue
                if hasattr(d, "date"):
                    d = d.date()
                elif isinstance(d, str):
                    try:
                        d = date.fromisoformat(d[:10])
                    except Exception:
                        continue
                if isinstance(d, date) and today <= d <= cutoff:
                    result["earnings_blackout"] = True
                    break
        except Exception:
            pass
    except Exception:
        logger.debug("_fetch_symbol_meta: yfinance lookup failed for %s", symbol)

    _symbol_meta_cache[cache_key] = result
    return result


def _safe_decimal(value) -> Optional[Decimal]:
    try:
        return Decimal(str(value)) if value is not None else None
    except Exception:
        return None


def _extract_order_id(response: dict) -> Optional[str]:
    order = response.get("order") if isinstance(response, dict) else None
    if isinstance(order, dict):
        val = order.get("id") or order.get("order_id")
        return str(val) if val else None
    return None


def _normalize_orders(raw: dict) -> List[dict]:
    container = raw.get("orders") or {}
    orders = container.get("order", []) if isinstance(container, dict) else []
    if isinstance(orders, dict):
        orders = [orders]
    return orders if isinstance(orders, list) else []


def _normalize_positions(raw: dict) -> List[dict]:
    pos = raw.get("positions")
    if pos in (None, "null"):
        return []
    inner = pos.get("position", []) if isinstance(pos, dict) else []
    if isinstance(inner, dict):
        inner = [inner]
    return inner if isinstance(inner, list) else []


class AutoTrader:
    """
    Rule-based intraday scalp trader with fixed dollar P&L targets.

    Start/stop via start() / stop(). All state persists to the database so
    an incomplete session can be reviewed even if the process restarts.
    """

    def __init__(
        self,
        *,
        scanner: Scanner,
        market_provider: MarketDataProvider,
        trading_provider,
        symbols: List[str],
        scan_interval: int = 30,
        monitor_interval: int = 10,
        session_start: time = time(9, 30),
        session_end: time = time(15, 55),
        min_scalp_score: float = 70.0,
        profit_target: Decimal = Decimal("0.50"),
        stop_loss: Decimal = Decimal("0.50"),
        trail_amount: Decimal = Decimal("0.40"),
        quantity: int = 100,
        entry_timeout_seconds: int = 120,
        paper_mode: bool = True,
        min_rvol: float = 0.5,
        min_atr: float = 1.0,
        lunch_pause: bool = False,
        loss_cooldown_minutes: int = 10,
    ) -> None:
        self._scanner = scanner
        self._market = market_provider
        self._broker = trading_provider
        self._symbols = [s.upper() for s in symbols]
        self.scan_interval = scan_interval
        self.monitor_interval = monitor_interval
        self._session_start = session_start
        self._session_end = session_end
        self._min_scalp_score = min_scalp_score
        self._profit_target = profit_target
        self._stop_loss = stop_loss
        self._trail_amount = trail_amount
        self._quantity = quantity
        self._entry_timeout_seconds = entry_timeout_seconds
        self._paper_mode = paper_mode
        self._min_rvol = min_rvol
        self._min_atr = min_atr
        self._lunch_pause = lunch_pause
        self._loss_cooldown_minutes = loss_cooldown_minutes

        self._running = False
        # ET trading date on which the EOD flatten last ran (resets each day so
        # a session left running overnight still flattens on day two)
        self._eod_flattened_on: Optional[date] = None
        # ET trading date → realized P&L of AutoPilot exits that day
        self._realized_by_day: Dict[date, Decimal] = {}
        self._tasks: List[asyncio.Task] = []
        # order_id → {symbol, side, quantity, entry_price, initial_stop, placed_at}
        self._pending_entries: Dict[str, dict] = {}
        # symbol → trailing stop state (active positions being managed)
        self._trailing_stops: Dict[str, dict] = {}
        # symbol → UTC datetime when the loss cooldown expires
        self._loss_cooldowns: Dict[str, datetime] = {}
        # Paper mode: session key for grouping trades in DB
        self._session_key: Optional[str] = None
        # Market regime filter — four-layer directional gate
        self._regime = MarketRegime(cache_ttl=60)

    # ── Public interface ──────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        # Order matters: restore pending entries and still-held positions
        # before anything else touches the DB, so a restart never leaves a
        # live position without its trailing stop.
        self._reconcile_pending()
        self._restore_active_positions()
        self._seed_realized_today()
        if self._paper_mode:
            self._session_key = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            paper_session_create(
                self._session_key,
                self._symbols,
                config={
                    "profit_target": str(self._profit_target),
                    "stop_loss": str(self._stop_loss),
                    "quantity": self._quantity,
                    "min_scalp_score": self._min_scalp_score,
                    "min_rvol": self._min_rvol,
                },
            )
            if hasattr(self._broker, "_on_fill") or hasattr(self._broker, "on_fill"):
                self._broker._on_fill = self._paper_fill_handler
            logger.info("Paper session created: %s", self._session_key)
        journal_add(
            event_type="auto_session",
            status="started",
            payload={
                "symbols": self._symbols,
                "profit_target": str(self._profit_target),
                "stop_loss": str(self._stop_loss),
                "quantity": self._quantity,
                "paper_mode": self._paper_mode,
            },
        )
        logger.info(
            "AutoTrader started — symbols=%s profit_target=$%s stop_loss=$%s qty=%s paper=%s",
            self._symbols, self._profit_target, self._stop_loss, self._quantity, self._paper_mode,
        )
        self._tasks = [
            asyncio.create_task(self._signal_loop(), name="auto_signal_loop"),
            asyncio.create_task(self._position_monitor(), name="auto_position_monitor"),
        ]

    async def stop(self, flatten: bool = True) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if flatten:
            await asyncio.to_thread(self._flatten_all_sync, "manual_stop")
        if self._paper_mode and self._session_key:
            paper_session_close(self._session_key)
        journal_add(
            event_type="auto_session",
            status="stopped",
            payload={"flatten": flatten},
        )
        logger.info("AutoTrader stopped (flatten=%s)", flatten)

    def status(self) -> dict:
        active = auto_position_list(status="active")
        pending = auto_position_list(status="pending_fill")
        result: dict = {
            "running": self._running,
            "symbols": self._symbols,
            "session_start": self._session_start.isoformat(),
            "session_end": self._session_end.isoformat(),
            "within_session": self._is_within_session(),
            "profit_target": str(self._profit_target),
            "stop_loss": str(self._stop_loss),
            "quantity": self._quantity,
            "min_scalp_score": self._min_scalp_score,
            "min_rvol": self._min_rvol,
            "min_atr": self._min_atr,
            "active_positions": len(active),
            "pending_entries": len(pending),
            "eod_flattened": self._eod_flattened_on == datetime.now(_ET).date(),
            "day_pnl": str(round(self._day_pnl(), 2)),
            "lunch_pause_active": self._lunch_pause and self._is_lunch_chop(),
            "lunch_pause_enabled": self._lunch_pause,
            "trail_amount": str(self._trail_amount),
            "paper_mode": self._paper_mode,
            "active_trailing_stops": {
                sym: {
                    "entry_price": str(ts["entry_price"]),
                    "watermark":   str(ts["watermark"]),
                    "stop_level":  str(ts["stop_level"]),
                    "side":        ts["side"],
                    "quantity":    ts["quantity"],
                    "est_pnl":     str(round(
                        (ts["watermark"] - ts["entry_price"]) * ts["quantity"]
                        if ts["side"] == "buy"
                        else (ts["entry_price"] - ts["watermark"]) * ts["quantity"],
                        2,
                    )),
                }
                for sym, ts in self._trailing_stops.items()
            },
            "loss_cooldowns": {
                sym: {
                    "expires_at": expires.isoformat(),
                    "seconds_remaining": max(0, int((expires - datetime.now(timezone.utc)).total_seconds())),
                }
                for sym, expires in self._loss_cooldowns.items()
                if expires > datetime.now(timezone.utc)
            },
            "loss_cooldown_minutes": self._loss_cooldown_minutes,
            "paper_session_key": self._session_key,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        if self._paper_mode and self._session_key:
            result["paper_stats"] = self._db_paper_stats()
        try:
            result["market_regime"] = self._regime.get_regime().to_dict()
        except Exception:
            result["market_regime"] = None
        return result

    # ── Loops ─────────────────────────────────────────────────────────────────

    async def _signal_loop(self) -> None:
        while self._running:
            try:
                if not self._is_within_session():
                    logger.debug("AutoTrader: outside session window — signal loop idle")
                elif self._lunch_pause and self._is_lunch_chop():
                    logger.debug("AutoTrader: lunch pause (11:30–13:30 ET) — no new entries")
                else:
                    await asyncio.to_thread(self._scan_and_trade)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("AutoTrader signal loop error")
            await asyncio.sleep(self.scan_interval)

    async def _position_monitor(self) -> None:
        while self._running:
            try:
                await self._eod_check()
                if self._paper_mode and hasattr(self._broker, "tick"):
                    # Simulate fills against live prices before checking order statuses
                    await asyncio.to_thread(self._broker.tick, self._market)
                await asyncio.to_thread(self._check_fills_and_place_exits)
                await asyncio.to_thread(self._update_trailing_stops)
                await asyncio.to_thread(self._expire_stale_entries)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("AutoTrader position monitor error")
            await asyncio.sleep(self.monitor_interval)

    # ── Signal → Entry ────────────────────────────────────────────────────────

    def _scan_and_trade(self) -> None:
        # ── Market regime gate ────────────────────────────────────────────────
        regime = self._regime.get_regime()
        if regime.stand_down:
            logger.info(
                "AutoTrader: STAND-DOWN — VIX=%.1f, no new entries this cycle",
                regime.vix or 0,
            )
            journal_add(
                event_type="auto_scan_cycle",
                status="skipped",
                reasons=[f"Market stand-down: {'; '.join(regime.reasons)}"],
                payload={"regime": regime.to_dict()},
            )
            return

        # ── ORB warm-up gate: wait until 10:00 AM ET for opening-range resolution ─
        now_et = datetime.now(_ET)
        if now_et.time() < time(10, 0):
            logger.info(
                "AutoTrader: pre-ORB window (before 10:00 ET) — holding off scanning, regime=%s",
                regime.bias,
            )
            journal_add(
                event_type="auto_scan_cycle",
                status="waiting",
                reasons=["Waiting for 10:00 AM ET opening range to resolve"],
                payload={"current_et": now_et.strftime("%H:%M"), "regime": regime.bias},
            )
            return

        logger.info(
            "AutoTrader: scanning %d symbols | regime=%s | SPY=%s SMA200=%s | VIX=%.1f(%s) | ORB=%s | EMA=%s",
            len(self._symbols),
            regime.bias,
            regime.spy_price or "n/a", regime.spy_sma200 or "n/a",
            regime.vix or 0, regime.vix_regime,
            regime.orb_bias, regime.spy_ema_slope or "n/a",
        )

        cfg = ScanConfig(
            basket=self._symbols,
            mode=ScanMode.INTRADAY,
            max_top_picks=len(self._symbols),
            output_limit=len(self._symbols),
            include_news=False,
            gates=GateConfig(min_rvol=self._min_rvol, min_atr=self._min_atr, min_volume=2_000_000, min_price=10.0),
            weights=WeightConfig(volume=0.35, technical=0.45, catalyst=0.20),
        )
        result = self._scanner.run(cfg)

        candidates = 0
        skipped_regime = 0
        skipped_no_setup = []

        for outcome in result.top_picks:
            scalp = outcome.scalp
            # Regime directional filter: only block conflicting direction, allow NEUTRAL through
            if regime.bias == "LONG" and outcome.bias == Bias.SHORT:
                skipped_regime += 1
                logger.info(
                    "AutoTrader: %s SHORT signal skipped — regime is LONG-only",
                    outcome.ticker,
                )
                continue
            if regime.bias == "SHORT" and outcome.bias == Bias.LONG:
                skipped_regime += 1
                logger.info(
                    "AutoTrader: %s LONG signal skipped — regime is SHORT-only",
                    outcome.ticker,
                )
                continue

            # Log why stocks without setups are being passed over
            if not outcome.gate_pass:
                skipped_no_setup.append(f"{outcome.ticker}(gate_fail)")
            elif scalp is None or scalp.action != "scalp_candidate":
                action = scalp.action if scalp else "no_scalp"
                score = scalp.score if scalp else 0
                inv = scalp.invalidations[:1] if scalp and scalp.invalidations else []
                skipped_no_setup.append(
                    f"{outcome.ticker}({action},score={score:.0f}{',' + inv[0] if inv else ''})"
                )
            else:
                candidates += 1
                try:
                    self._process_outcome(outcome)
                except Exception:
                    logger.exception("AutoTrader: error processing %s", outcome.ticker)

        logger.info(
            "AutoTrader: scan done — %d symbols | %d candidates | %d regime-filtered | %d no-setup",
            len(result.top_picks), candidates, skipped_regime, len(skipped_no_setup),
        )
        if skipped_no_setup:
            logger.info("AutoTrader: no-setup: %s", "  ".join(skipped_no_setup[:15]))

        journal_add(
            event_type="auto_scan_cycle",
            status="completed",
            payload={
                "scanned": len(result.top_picks),
                "candidates": candidates,
                "regime_filtered": skipped_regime,
                "no_setup": len(skipped_no_setup),
                "regime_bias": regime.bias,
                "orb_bias": regime.orb_bias,
                "details": skipped_no_setup[:10],
            },
        )

    def _process_outcome(self, outcome: TickerOutcome) -> None:
        if not self._is_tradeable(outcome):
            return

        symbol = outcome.ticker
        quote = self._market.fetch_premarket_snapshot(symbol)
        ask = _safe_decimal(quote.get("ask"))
        bid = _safe_decimal(quote.get("bid"))

        if outcome.bias == Bias.LONG:
            if ask is None:
                logger.debug("AutoTrader: no ask price for %s", symbol)
                return
            side = "buy"
            entry_price = ask
        else:
            if bid is None:
                logger.debug("AutoTrader: no bid price for %s", symbol)
                return
            side = "sell_short"
            entry_price = bid

        _, initial_stop = compute_exit_prices(
            entry_price, outcome.bias.value, self._profit_target, self._stop_loss
        )

        # AutoPilot's own daily loss limit: realized exits today plus the
        # unrealized P&L of positions it is holding right now.
        max_loss = Decimal(str(abs(load_risk_config().max_daily_loss)))
        day_pnl = self._day_pnl()
        if day_pnl <= -max_loss:
            logger.info("AutoTrader: daily loss limit hit (%s) — no new entries", day_pnl)
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=symbol,
                side=side,
                reasons=[f"AutoPilot day P&L {day_pnl:.2f} breached max loss -{max_loss:.2f}"],
            )
            return

        # Validate against risk engine before touching the broker
        try:
            orders_resp = self._broker.fetch_orders()
            balances = self._broker.fetch_balances()
            positions_resp = self._broker.fetch_positions()
        except Exception:
            logger.exception("AutoTrader: could not fetch broker state for risk check on %s", symbol)
            return

        portfolio = minimal_portfolio(balances, positions_resp)
        risk = validate_order(
            symbol=symbol,
            side=side,
            quantity=self._quantity,
            price=entry_price,
            quote={
                "bid": float(bid or 0),
                "ask": float(ask or 0),
                "volume": outcome.signals.avg_daily_volume or 0,
            },
            orders_response=orders_resp,
            portfolio_payload=portfolio,
            held_positions=len(self._trailing_stops),
        )

        if not risk["allowed"]:
            logger.info("AutoTrader: risk rejected %s — %s", symbol, risk["reasons"])
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=symbol,
                side=side,
                quantity=self._quantity,
                price=entry_price,
                reasons=risk["reasons"],
                payload={
                    "scalp_score": outcome.scalp.score if outcome.scalp else None,
                    "bias": outcome.bias.value,
                },
            )
            return

        self._place_entry(symbol, side, entry_price, initial_stop)

    def _place_entry(
        self,
        symbol: str,
        side: str,
        entry_price: Decimal,
        initial_stop: Decimal,
    ) -> Optional[str]:
        try:
            response = self._broker.place_equity_limit_order(
                symbol=symbol,
                side=side,
                quantity=self._quantity,
                price=entry_price,
                duration="day",
                preview=False,
                tag="auto_entry",
            )
        except Exception as exc:
            logger.exception("AutoTrader: entry order placement failed for %s", symbol)
            journal_add(
                event_type="auto_entry_order",
                status="failed",
                symbol=symbol,
                side=side,
                quantity=self._quantity,
                price=entry_price,
                reasons=[str(exc)],
            )
            return None

        order_id = _extract_order_id(response)
        if not order_id:
            logger.warning("AutoTrader: no order_id returned for %s: %s", symbol, response)
            return None

        self._pending_entries[order_id] = {
            "symbol": symbol,
            "side": side,
            "quantity": self._quantity,
            "entry_price": entry_price,
            "initial_stop": initial_stop,
            "placed_at": datetime.now(timezone.utc),
        }
        auto_position_create(
            symbol=symbol,
            side=side,
            quantity=self._quantity,
            entry_order_id=order_id,
            profit_target=str(self._trail_amount),
            stop_price=str(initial_stop),
        )
        journal_add(
            event_type="auto_entry_order",
            status="accepted",
            symbol=symbol,
            side=side,
            quantity=self._quantity,
            price=entry_price,
            order_id=order_id,
            payload={
                "trail_amount": str(self._trail_amount),
                "initial_stop": str(initial_stop),
            },
            response=response,
        )
        logger.info(
            "AUTO ENTRY ▶ %s %s x%s @ %s | trail=$%s initial_stop=%s | id=%s",
            side.upper(), symbol, self._quantity, entry_price,
            self._trail_amount, initial_stop, order_id,
        )
        return order_id

    # ── Fill detection → trailing stop init ──────────────────────────────────

    def _check_fills_and_place_exits(self) -> None:
        # Include any pending_fill positions from the DB (recovers after restart)
        db_pending = auto_position_list(status="pending_fill")
        order_ids = set(self._pending_entries.keys())
        for pos in db_pending:
            oid = pos.get("entry_order_id")
            if oid and oid not in order_ids:
                initial_stop = _safe_decimal(pos.get("stop_price") or "0") or Decimal("0")
                self._pending_entries[oid] = {
                    "symbol": pos["symbol"],
                    "side": pos["side"],
                    "quantity": pos["quantity"],
                    "entry_price": _safe_decimal(pos.get("fill_price") or "0") or Decimal("0"),
                    "initial_stop": initial_stop,
                    "placed_at": datetime.now(timezone.utc),
                }
                order_ids.add(oid)

        if not order_ids:
            return

        try:
            orders_response = self._broker.fetch_orders()
        except Exception:
            logger.exception("AutoTrader: could not fetch orders for fill check")
            return

        orders_by_id = {
            str(o.get("id") or ""): o
            for o in _normalize_orders(orders_response)
        }

        for order_id in list(order_ids):
            order = orders_by_id.get(order_id)
            if order is None:
                continue
            status = str(order.get("status", "")).lower()
            if status not in _FILLED:
                continue

            entry = self._pending_entries.get(order_id)
            if entry is None:
                continue

            fill_price = _safe_decimal(
                order.get("avg_fill_price") or order.get("price")
            ) or entry["entry_price"]

            symbol = entry["symbol"]
            side = entry["side"]
            quantity = entry["quantity"]
            initial_stop = entry["initial_stop"]

            # Initialize trailing stop state for this position
            self._trailing_stops[symbol] = {
                "entry_price": fill_price,
                "watermark": fill_price,
                "stop_level": initial_stop,
                "initial_stop": initial_stop,
                "side": side,
                "quantity": quantity,
                "entry_order_id": order_id,
            }

            auto_position_set_fill(order_id, fill_price=str(fill_price), exit_order_id=None)

            if self._paper_mode and self._session_key:
                try:
                    paper_trade_open(
                        session_key=self._session_key,
                        symbol=symbol,
                        side=side,
                        quantity=quantity,
                        entry_order_id=order_id,
                        entry_price=str(fill_price),
                        profit_target=str(self._trail_amount),
                        stop_price=str(initial_stop),
                    )
                except Exception:
                    logger.exception("Failed to record paper trade open for %s", symbol)

            journal_add(
                event_type="auto_entry_filled",
                status="filled",
                symbol=symbol,
                side=side,
                quantity=quantity,
                price=fill_price,
                order_id=order_id,
                payload={
                    "fill_price": str(fill_price),
                    "initial_stop": str(initial_stop),
                    "trail_amount": str(self._trail_amount),
                },
            )
            logger.info(
                "AUTO FILLED ▶ %s %s x%s @ %s | trail=$%s initial_stop=%s",
                side.upper(), symbol, quantity, fill_price,
                self._trail_amount, initial_stop,
            )
            del self._pending_entries[order_id]

    # ── Trailing stop management ──────────────────────────────────────────────

    def _update_trailing_stops(self) -> None:
        """Fetch live quotes for all trailing-stop positions, update watermarks, exit if triggered."""
        if not self._trailing_stops:
            return

        for symbol in list(self._trailing_stops.keys()):
            ts = self._trailing_stops.get(symbol)
            if ts is None:
                continue
            try:
                quote = self._market.fetch_premarket_snapshot(symbol)
                # Use last trade price; fall back to mid if unavailable
                last = _safe_decimal(quote.get("last") or quote.get("close"))
                if last is None:
                    bid = _safe_decimal(quote.get("bid"))
                    ask = _safe_decimal(quote.get("ask"))
                    if bid and ask:
                        last = (bid + ask) / 2
                if last is None:
                    continue

                ts["last"] = last
                side = ts["side"]
                trail = self._trail_amount

                if side == "buy":
                    # Long: watermark is the highest price seen
                    if last > ts["watermark"]:
                        ts["watermark"] = last
                    new_stop = ts["watermark"] - trail
                    ts["stop_level"] = max(ts["initial_stop"], new_stop)
                    triggered = last <= ts["stop_level"]
                else:
                    # Short: watermark is the lowest price seen
                    if last < ts["watermark"]:
                        ts["watermark"] = last
                    new_stop = ts["watermark"] + trail
                    ts["stop_level"] = min(ts["initial_stop"], new_stop)
                    triggered = last >= ts["stop_level"]

                if triggered:
                    logger.info(
                        "AUTO TRAIL STOP ▶ %s %s last=%s stop=%s watermark=%s",
                        symbol, side.upper(), last, ts["stop_level"], ts["watermark"],
                    )
                    # A market exit fills at the bid (long) or ask (short), not
                    # at the last trade — use that for the recorded P&L.
                    book = _safe_decimal(quote.get("bid") if side == "buy" else quote.get("ask"))
                    self._exit_trailing_stop(symbol, ts, book or last)

            except Exception:
                logger.exception("AutoTrader: trailing stop update failed for %s", symbol)

    def _exit_trailing_stop(self, symbol: str, ts: dict, trigger_price: Decimal) -> None:
        """Place a market exit for a trailing-stop-triggered position."""
        side = ts["side"]
        quantity = ts["quantity"]
        exit_side = "sell" if side == "buy" else "buy_to_cover"
        entry_price = ts["entry_price"]

        try:
            resp = self._broker.place_market_order(
                symbol=symbol,
                side=exit_side,
                quantity=quantity,
                tag="auto_trail_exit",
            )
            exit_order_id = _extract_order_id(resp)
        except Exception as exc:
            logger.exception("AutoTrader: trailing stop market exit failed for %s", symbol)
            journal_add(
                event_type="auto_trail_exit",
                status="failed",
                symbol=symbol,
                side=exit_side,
                quantity=quantity,
                reasons=[str(exc)],
            )
            # Still remove from trailing stops to avoid infinite re-trigger
            self._trailing_stops.pop(symbol, None)
            return

        fill_price = trigger_price
        pnl = (
            (fill_price - entry_price) if side == "buy" else (entry_price - fill_price)
        ) * quantity

        auto_position_close(ts["entry_order_id"], reason="trail_stop")

        if self._paper_mode and self._session_key:
            try:
                paper_trade_close(
                    session_key=self._session_key,
                    symbol=symbol,
                    exit_price=str(fill_price),
                    exit_type="trail_stop",
                    realized_pnl=str(round(pnl, 2)),
                )
            except Exception:
                logger.exception("paper trail exit: failed to close trade for %s", symbol)

        self._record_realized(pnl)
        is_loss = pnl < 0

        # Impose cooldown on the symbol after a stop-out to prevent re-entering a falling knife
        if is_loss and self._loss_cooldown_minutes > 0:
            cooldown_until = datetime.now(timezone.utc).replace(microsecond=0)
            cooldown_until = cooldown_until + timedelta(minutes=self._loss_cooldown_minutes)
            self._loss_cooldowns[symbol] = cooldown_until
            logger.info(
                "AutoTrader: %s on cooldown until %s ET (%d min) after stop-out",
                symbol,
                cooldown_until.astimezone(_ET).strftime("%H:%M"),
                self._loss_cooldown_minutes,
            )

        journal_add(
            event_type="auto_trail_exit",
            status="accepted",
            symbol=symbol,
            side=exit_side,
            quantity=quantity,
            price=fill_price,
            order_id=exit_order_id,
            payload={
                "entry_price": str(entry_price),
                "watermark": str(ts["watermark"]),
                "stop_level": str(ts["stop_level"]),
                "trail_amount": str(self._trail_amount),
                "realized_pnl": str(round(pnl, 2)),
                "cooldown_minutes": self._loss_cooldown_minutes if is_loss else 0,
            },
        )
        logger.info(
            "AUTO TRAIL EXIT ■ %s %s x%s entry=%s exit=%s pnl=%+.2f%s",
            side.upper(), symbol, quantity, entry_price, fill_price, pnl,
            f" | COOLDOWN {self._loss_cooldown_minutes}min" if is_loss else "",
        )
        self._trailing_stops.pop(symbol, None)

    # ── Entry timeout ─────────────────────────────────────────────────────────

    def _expire_stale_entries(self) -> None:
        now = datetime.now(timezone.utc)
        for order_id, entry in list(self._pending_entries.items()):
            age = (now - entry["placed_at"]).total_seconds()
            if age < self._entry_timeout_seconds:
                continue
            symbol = entry["symbol"]
            logger.info(
                "AutoTrader: entry %s for %s timed out after %ds — cancelling",
                order_id, symbol, int(age),
            )
            try:
                self._broker.cancel_order(order_id)
            except Exception:
                logger.exception("AutoTrader: cancel timed-out entry %s failed", order_id)
            auto_position_cancel(order_id)
            journal_add(
                event_type="auto_entry_timeout",
                status="cancelled",
                symbol=symbol,
                order_id=order_id,
                payload={"age_seconds": int(age), "timeout": self._entry_timeout_seconds},
            )
            del self._pending_entries[order_id]

    # ── EOD flat ──────────────────────────────────────────────────────────────

    async def _eod_check(self) -> None:
        now = datetime.now(_ET)
        if self._eod_flattened_on == now.date():
            return
        if now.time() >= self._session_end:
            logger.info(
                "AutoTrader: session end %s ET reached — flattening all positions",
                self._session_end,
            )
            await asyncio.to_thread(self._flatten_all_sync, "eod_flat")
            self._eod_flattened_on = now.date()

    def _flatten_all_sync(self, reason: str) -> None:
        """Cancel AutoPilot's pending entries and market-close the positions AutoPilot opened.

        Only positions AutoPilot itself opened are closed. Other holdings in the
        brokerage account (long-term stocks, options) are never touched.
        """
        # 1. Snapshot what AutoPilot owns before clearing trailing-stop tracking
        owned = self._owned_positions()
        self._trailing_stops.clear()

        # 1b. Cancel any pending trailing stop exit market orders to prevent double-sell.
        #     Without this, a trailing stop market order placed but not yet filled gets
        #     paired with the EOD flat market order → two sells hit one position →
        #     second fill has no tracked position (avg_price=0) → phantom P&L.
        if hasattr(self._broker, "_orders"):
            with self._broker._lock:
                for order in self._broker._orders.values():
                    if (
                        order.get("status") == "open"
                        and order.get("tag") == "auto_trail_exit"
                        and order.get("type") == "market"
                    ):
                        order["status"] = "canceled"
                        logger.debug(
                            "AutoTrader flatten: cancelled pending trail exit for %s",
                            order.get("symbol"),
                        )

        # 2. Cancel all tracked pending entries
        for order_id, entry in list(self._pending_entries.items()):
            try:
                self._broker.cancel_order(order_id)
                auto_position_cancel(order_id)
                journal_add(
                    event_type="auto_flat_cancel",
                    status="cancelled",
                    symbol=entry["symbol"],
                    order_id=order_id,
                    payload={"reason": reason},
                )
            except Exception:
                logger.exception("AutoTrader: failed to cancel entry %s during flatten", order_id)
        self._pending_entries.clear()

        # 3. Market-close AutoPilot's positions, capped at what the broker
        #    actually holds in the same direction
        try:
            held = {
                str(p.get("symbol", "")).upper(): int(float(p.get("quantity") or 0))
                for p in _normalize_positions(self._broker.fetch_positions())
            }
        except Exception:
            logger.exception("AutoTrader: could not fetch positions for flatten")
            held = {}

        closed = 0
        exit_prices: Dict[str, Decimal] = {}
        for symbol, (side, own_qty) in owned.items():
            broker_qty = held.get(symbol, 0)
            if side == "buy":
                qty = min(own_qty, max(broker_qty, 0))
                exit_side = "sell"
            else:
                qty = min(own_qty, max(-broker_qty, 0))
                exit_side = "buy_to_cover"
            if qty <= 0:
                logger.warning(
                    "AutoTrader flatten: %s %s x%s not held at broker (holding %s) — skipping",
                    side, symbol, own_qty, broker_qty,
                )
                continue
            try:
                quote = self._market.fetch_premarket_snapshot(symbol)
                px = _safe_decimal(quote.get("bid") if side == "buy" else quote.get("ask")) \
                    or _safe_decimal(quote.get("last"))
                if px:
                    exit_prices[symbol] = px
            except Exception:
                logger.debug("AutoTrader flatten: no quote for %s", symbol)
            try:
                resp = self._broker.place_market_order(
                    symbol=symbol,
                    side=exit_side,
                    quantity=qty,
                    tag="auto_flat",
                )
                closed += 1
                journal_add(
                    event_type="auto_flat_market",
                    status="accepted",
                    symbol=symbol,
                    side=exit_side,
                    quantity=abs(qty),
                    payload={"reason": reason},
                    response=resp,
                )
                logger.info(
                    "AUTO FLAT ■ %s %s x%s (%s)",
                    exit_side.upper(), symbol, abs(qty), reason,
                )
            except Exception as exc:
                logger.exception("AutoTrader: market flatten failed for %s", symbol)
                journal_add(
                    event_type="auto_flat_market",
                    status="failed",
                    symbol=symbol,
                    side=exit_side,
                    quantity=abs(qty),
                    reasons=[str(exc)],
                    payload={"reason": reason},
                )

        if self._paper_mode and hasattr(self._broker, "tick"):
            try:
                self._broker.tick(self._market)
            except Exception:
                logger.exception("AutoTrader: paper flatten fill simulation failed")

        # Mark all active DB positions as closed
        for pos in auto_position_list(status="active"):
            auto_position_close(pos.get("entry_order_id"), reason=reason)

        if self._paper_mode and self._session_key:
            # Trades not already closed by a simulated fill get the quoted exit price
            paper_trade_close_all_open(
                self._session_key,
                exit_type=reason,
                exit_prices={k: str(v) for k, v in exit_prices.items()},
            )
            if reason in ("eod_flat",):
                paper_session_close(self._session_key)

        journal_add(
            event_type="auto_session_flat",
            status="completed",
            payload={"reason": reason, "positions_closed": closed},
        )
        logger.info("AutoTrader: flatten complete — %d positions closed (%s)", closed, reason)

    # ── Paper fill handler ────────────────────────────────────────────────────

    def _paper_fill_handler(self, order: dict, fill_price: Decimal) -> None:
        """Called by PaperBroker after every fill. Records exits to paper_trade table."""
        if not self._session_key:
            return
        tag = order.get("tag", "")
        sym = order.get("symbol", "")

        # Trailing stop exits are already recorded by _exit_trailing_stop — skip
        if tag == "auto_trail_exit":
            return

        if tag in ("auto_flat", "auto_flat_cancel"):
            exit_type = "flat"
        else:
            return  # Only handle exit fills we care about

        # Find the open paper trade for this symbol in this session and compute P&L
        try:
            from api.database import paper_session_trades
            open_trades = [
                t for t in paper_session_trades(self._session_key)
                if t["symbol"] == sym and t["status"] == "open"
            ]
            if open_trades:
                t = open_trades[0]
                entry  = Decimal(str(t["entry_price"] or 0))
                qty    = t["quantity"]
                is_long = t["side"] == "buy"
                pnl = ((fill_price - entry) if is_long else (entry - fill_price)) * qty
                paper_trade_close(
                    session_key=self._session_key,
                    symbol=sym,
                    exit_price=str(fill_price),
                    exit_type=exit_type,
                    realized_pnl=str(round(pnl, 2)),
                )
                self._record_realized(pnl)
                logger.info(
                    "PAPER %s ■ %s exit@%s pnl=%s",
                    exit_type.upper(), sym, fill_price, round(pnl, 2),
                )
        except Exception:
            logger.exception("paper_fill_handler: failed to close trade for %s", sym)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _is_within_session(self) -> bool:
        now_et = datetime.now(_ET).time()
        return self._session_start <= now_et < self._session_end

    def _is_lunch_chop(self) -> bool:
        """11:30–13:30 ET: low follow-through, high whipsaw — no new entries."""
        now_et = datetime.now(_ET).time()
        return time(11, 30) <= now_et < time(13, 30)

    def _db_paper_stats(self) -> dict:
        """Compute paper trading stats from DB paper_trade records — always accurate."""
        from api.database import paper_session_trades
        try:
            trades = paper_session_trades(self._session_key)
        except Exception:
            return {"realized_pnl": 0.0, "wins": 0, "losses": 0, "win_rate": None, "open_positions": 0}

        wins = losses = open_count = 0
        realized_pnl = 0.0
        for t in trades:
            pnl = t.get("realized_pnl")
            if pnl is not None:
                pnl_f = float(pnl)
                realized_pnl += pnl_f
                if pnl_f > 0:
                    wins += 1
                else:
                    losses += 1
            else:
                open_count += 1

        closed = wins + losses
        win_rate = round(wins / closed * 100, 1) if closed else None
        # Cash estimate: starting cash adjusted for open positions cost basis
        try:
            cash = float(self._broker._cash) if hasattr(self._broker, "_cash") else None
        except Exception:
            cash = None
        return {
            "realized_pnl": round(realized_pnl, 2),
            "cash": cash,
            "open_positions": open_count,
            "wins": wins,
            "losses": losses,
            "win_rate": win_rate,
        }

    def _is_tradeable(self, outcome: TickerOutcome) -> bool:
        if not outcome.gate_pass:
            return False
        scalp = outcome.scalp
        if scalp is None or scalp.action != "scalp_candidate":
            return False
        if scalp.score < self._min_scalp_score:
            return False
        if outcome.bias not in (Bias.LONG, Bias.SHORT):
            return False
        # Skip if we already have a PENDING (unfilled) entry for this symbol — avoid double entries.
        # Re-entry after a completed trade is allowed (supports same-symbol scalping style).
        tracked = {v["symbol"] for v in self._pending_entries.values()}
        pending_db = {p["symbol"] for p in auto_position_list(status="pending_fill")}
        if outcome.ticker in tracked | pending_db:
            return False
        # Also skip if an active trailing-stop position is still open for this symbol
        if outcome.ticker in self._trailing_stops:
            return False

        # Skip if symbol is in loss cooldown (stop-out protection)
        cooldown_until = self._loss_cooldowns.get(outcome.ticker)
        if cooldown_until and cooldown_until > datetime.now(timezone.utc):
            remaining = int((cooldown_until - datetime.now(timezone.utc)).total_seconds() / 60)
            logger.info(
                "AutoTrader: %s in loss cooldown — %d min remaining, skipping",
                outcome.ticker, remaining,
            )
            journal_add(
                event_type="auto_cooldown",
                status="skipped",
                symbol=outcome.ticker,
                reasons=[f"Loss cooldown: {remaining} min remaining"],
                payload={"expires_at": cooldown_until.isoformat()},
            )
            return False

        # ── Quality filters (earnings, short interest, sector) ────────────────
        meta = _fetch_symbol_meta(outcome.ticker)

        if meta["earnings_blackout"]:
            logger.info("AutoTrader: %s has earnings within 3 days — skipping", outcome.ticker)
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=outcome.ticker,
                reasons=["Earnings within 3 days"],
            )
            return False

        si = meta["short_pct"]
        if si is not None and si > 0.15:
            logger.info(
                "AutoTrader: %s short interest %.1f%% > 15%% — meme/squeeze risk, skipping",
                outcome.ticker, si * 100,
            )
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=outcome.ticker,
                reasons=[f"Short interest {si*100:.1f}% exceeds 15% threshold"],
            )
            return False

        sector = meta["sector"]
        if sector is not None and sector not in _ALLOWED_SECTORS:
            logger.info(
                "AutoTrader: %s sector '%s' not in allowed list — skipping",
                outcome.ticker, sector,
            )
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=outcome.ticker,
                reasons=[f"Sector '{sector}' not in approved trading sectors"],
            )
            return False

        return True

    def _restore_active_positions(self) -> None:
        """On start-up, put still-held positions from a previous run back under a trailing stop.

        A DB 'active' position whose shares are still held at the broker gets its
        trailing stop rebuilt from the recorded fill and initial stop. Positions
        the broker no longer holds are marked closed.
        """
        active = auto_position_list(status="active")
        if not active:
            return
        try:
            held = {
                str(p.get("symbol", "")).upper(): int(float(p.get("quantity") or 0))
                for p in _normalize_positions(self._broker.fetch_positions())
            }
        except Exception:
            logger.exception("AutoTrader: could not fetch positions to restore trailing stops")
            held = None

        restored = closed = 0
        for pos in active:
            oid = pos.get("entry_order_id")
            symbol = str(pos.get("symbol", "")).upper()
            side = pos.get("side")
            qty = int(pos.get("quantity") or 0)
            fill = _safe_decimal(pos.get("fill_price"))
            stop = _safe_decimal(pos.get("stop_price"))
            broker_qty = (held or {}).get(symbol, 0)
            still_held = broker_qty > 0 if side == "buy" else broker_qty < 0
            if held is not None and still_held and fill and stop and symbol not in self._trailing_stops:
                self._trailing_stops[symbol] = {
                    "entry_price": fill,
                    "watermark": fill,
                    "stop_level": stop,
                    "initial_stop": stop,
                    "side": side,
                    "quantity": min(qty, abs(broker_qty)),
                    "entry_order_id": oid,
                }
                restored += 1
            elif held is not None and oid:
                auto_position_close(oid, reason="not_held_at_start")
                closed += 1
            # held is None → broker unreachable: leave the DB row active so the
            # next start can try again rather than forgetting the position

        logger.info(
            "AutoTrader: start-up — restored %d trailing stop(s), closed %d stale position(s)",
            restored, closed,
        )
        journal_add(
            event_type="auto_session",
            status="restore",
            payload={"restored": restored, "stale_closed": closed},
        )

    def _owned_positions(self) -> Dict[str, tuple]:
        """symbol → (side, quantity) for every position AutoPilot opened and still tracks."""
        owned: Dict[str, tuple] = {
            sym: (ts["side"], int(ts["quantity"])) for sym, ts in self._trailing_stops.items()
        }
        for pos in auto_position_list(status="active"):
            sym = str(pos.get("symbol", "")).upper()
            if sym and sym not in owned:
                owned[sym] = (pos.get("side"), int(pos.get("quantity") or 0))
        return owned

    def _seed_realized_today(self) -> None:
        """Load today's realized trailing-stop P&L from the journal so a restart
        mid-day doesn't reset the daily loss limit."""
        today = datetime.now(_ET).date()
        start_utc = datetime.combine(today, time(0, 0), tzinfo=_ET).astimezone(timezone.utc).replace(tzinfo=None)
        total = Decimal("0")
        try:
            for ev in journal_events_since("auto_trail_exit", "accepted", start_utc):
                pnl = _safe_decimal((ev.get("payload") or {}).get("realized_pnl"))
                if pnl is not None:
                    total += pnl
        except Exception:
            logger.exception("AutoTrader: could not load today's realized P&L")
        self._realized_by_day[today] = total

    def _record_realized(self, pnl) -> None:
        today = datetime.now(_ET).date()
        self._realized_by_day[today] = self._realized_by_day.get(today, Decimal("0")) + Decimal(str(pnl))

    def _day_pnl(self) -> Decimal:
        """Realized P&L of today's AutoPilot exits plus unrealized P&L of open positions."""
        total = self._realized_by_day.get(datetime.now(_ET).date(), Decimal("0"))
        for ts in self._trailing_stops.values():
            last = ts.get("last")
            if last is None:
                continue
            move = (last - ts["entry_price"]) if ts["side"] == "buy" else (ts["entry_price"] - last)
            total += move * ts["quantity"]
        return total

    def _reconcile_pending(self) -> None:
        """On start-up, reload any pending_fill positions from DB into memory."""
        for pos in auto_position_list(status="pending_fill"):
            oid = pos.get("entry_order_id")
            if not oid or oid in self._pending_entries:
                continue
            initial_stop = _safe_decimal(pos.get("stop_price") or "0") or Decimal("0")
            self._pending_entries[oid] = {
                "symbol": pos["symbol"],
                "side": pos["side"],
                "quantity": pos["quantity"],
                "entry_price": _safe_decimal(pos.get("fill_price") or "0") or Decimal("0"),
                "initial_stop": initial_stop,
                "placed_at": datetime.now(timezone.utc),
            }
        if self._pending_entries:
            logger.info(
                "AutoTrader: reconciled %d pending entries from DB",
                len(self._pending_entries),
            )
