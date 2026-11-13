from __future__ import annotations

import os
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Tuple

from api.database import (
    journal_count_since,
    journal_last_symbol_event,
    journal_recent,
    risk_control_get,
)


ACTIVE_ORDER_STATUSES = {"pending", "open", "partially_filled"}


@dataclass
class RiskConfig:
    max_daily_loss: float = 300.0
    max_position_size: int = 200
    max_concurrent_trades: int = 5
    max_trades_per_day: int = 20
    max_spread: float = 0.02
    min_volume: int = 1_000_000
    cooldown_seconds: int = 120
    allowed_symbols: list[str] | None = None


def load_risk_config() -> RiskConfig:
    allowed_raw = os.environ.get("RISK_ALLOWED_SYMBOLS", "").strip()
    allowed_symbols = [
        token.strip().upper()
        for token in allowed_raw.replace(",", " ").split()
        if token.strip()
    ] or None
    return RiskConfig(
        max_daily_loss=float(os.environ.get("RISK_MAX_DAILY_LOSS", "300")),
        max_position_size=int(os.environ.get("RISK_MAX_POSITION_SIZE", "200")),
        max_concurrent_trades=int(os.environ.get("RISK_MAX_CONCURRENT_TRADES", "5")),
        max_trades_per_day=int(os.environ.get("RISK_MAX_TRADES_PER_DAY", "20")),
        max_spread=float(os.environ.get("RISK_MAX_SPREAD", "0.02")),
        min_volume=int(os.environ.get("RISK_MIN_VOLUME", "1000000")),
        cooldown_seconds=int(os.environ.get("RISK_COOLDOWN_SECONDS", "120")),
        allowed_symbols=allowed_symbols,
    )


def _safe_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _today_start_utc() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).replace(tzinfo=None)


def normalize_orders(raw_response: dict) -> list[dict]:
    orders_container = raw_response.get("orders") or {}
    raw_orders = orders_container.get("order", []) if isinstance(orders_container, dict) else []
    if isinstance(raw_orders, dict):
        raw_orders = [raw_orders]
    return raw_orders if isinstance(raw_orders, list) else []


def active_orders(raw_response: dict) -> list[dict]:
    return [
        order
        for order in normalize_orders(raw_response)
        if str(order.get("status", "")).lower() in ACTIVE_ORDER_STATUSES
    ]


def account_day_pnl(portfolio_payload: dict) -> float:
    summary = portfolio_payload.get("summary") or {}
    return _safe_float(summary.get("todayPL")) or 0.0


def current_position_quantity(portfolio_payload: dict, symbol: str) -> float:
    for row in portfolio_payload.get("stocks") or []:
        if str(row.get("symbol", "")).upper() == symbol.upper():
            return _safe_float(row.get("qty")) or 0.0
    return 0.0


# Journal event types that represent a newly submitted entry order, whether placed
# manually (/orders) or by AutoPilot. Daily trade limits and cooldowns count both.
ENTRY_EVENT_TYPES = ("submit_order", "auto_entry_order")


def validate_order(
    *,
    symbol: str,
    side: str,
    quantity: int,
    price: Decimal,
    quote: dict | None,
    orders_response: dict,
    portfolio_payload: dict,
    config: RiskConfig | None = None,
    held_positions: int = 0,
    held_symbols: set[str] | None = None,
) -> dict:
    """Validate an order against risk limits.

    held_positions: open positions that have no working order at the broker
    (e.g. AutoPilot positions protected by a software trailing stop). They
    count toward max_concurrent_trades alongside open orders.

    held_symbols: symbols of open positions, used instead of held_positions.
    Concurrent trades are then counted per symbol, so a position and its own
    broker exit orders (stop and target legs) count as one trade, not three.
    """
    cfg = config or load_risk_config()
    symbol = symbol.upper()
    reasons: list[str] = []

    kill_switch = risk_control_get("kill_switch")
    if kill_switch["enabled"]:
        reasons.append(f"Kill switch is enabled: {kill_switch['reason'] or 'manual halt'}")

    if cfg.allowed_symbols and symbol not in cfg.allowed_symbols:
        reasons.append(f"{symbol} is not in RISK_ALLOWED_SYMBOLS")

    daily_pnl = account_day_pnl(portfolio_payload)
    if daily_pnl <= -abs(cfg.max_daily_loss):
        reasons.append(f"Daily P&L {daily_pnl:.2f} breached max loss -{abs(cfg.max_daily_loss):.2f}")

    position_qty = current_position_quantity(portfolio_payload, symbol)
    projected_qty = position_qty
    if side in {"buy", "buy_to_cover"}:
        projected_qty += quantity
    elif side in {"sell", "sell_short"}:
        projected_qty -= quantity
    if abs(projected_qty) > cfg.max_position_size:
        reasons.append(f"Projected position {projected_qty:g} exceeds max position size {cfg.max_position_size}")

    open_orders = active_orders(orders_response)
    if held_symbols is not None:
        order_symbols = {str(o.get("symbol", "")).upper() for o in open_orders}
        concurrent = len(order_symbols | {s.upper() for s in held_symbols})
    else:
        concurrent = len(open_orders) + held_positions
    if concurrent >= cfg.max_concurrent_trades:
        reasons.append(
            f"Open orders + positions ({concurrent}) reached max concurrent trades {cfg.max_concurrent_trades}"
        )

    for order in open_orders:
        if str(order.get("symbol", "")).upper() == symbol:
            reasons.append(f"Active order already exists for {symbol}")
            break

    trades_today = journal_count_since(ENTRY_EVENT_TYPES, "accepted", _today_start_utc())
    if trades_today >= cfg.max_trades_per_day:
        reasons.append(f"Trades today {trades_today} reached max trades per day {cfg.max_trades_per_day}")

    last_submit = journal_last_symbol_event(symbol, ENTRY_EVENT_TYPES, "accepted")
    cooldown_until = None
    if last_submit and last_submit.get("created_at"):
        try:
            created = datetime.fromisoformat(last_submit["created_at"])
            cooldown_until = created + timedelta(seconds=cfg.cooldown_seconds)
            # Strip tzinfo from both sides to avoid naive/aware comparison crash
            now_naive = datetime.utcnow()
            cu_naive = cooldown_until.replace(tzinfo=None) if cooldown_until.tzinfo else cooldown_until
            if now_naive < cu_naive:
                reasons.append(f"{symbol} is in cooldown until {cooldown_until.isoformat()}")
        except ValueError:
            cooldown_until = None

    bid = _safe_float((quote or {}).get("bid"))
    ask = _safe_float((quote or {}).get("ask"))
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        reasons.append("Valid bid/ask quote is required for risk validation")
    spread = ask - bid if ask is not None and bid is not None else None
    if spread is not None and spread > cfg.max_spread:
        reasons.append(f"Spread {spread:.3f} exceeds max spread {cfg.max_spread:.3f}")

    volume = _safe_float((quote or {}).get("volume"))
    if volume is None or volume <= 0:
        reasons.append("Valid volume is required for risk validation")
    elif volume < cfg.min_volume:
        reasons.append(f"Volume {volume:g} is below minimum volume {cfg.min_volume:g}")

    return {
        "allowed": not reasons,
        "reasons": reasons,
        "checks": {
            "kill_switch": kill_switch,
            "daily_pnl": daily_pnl,
            "position_qty": position_qty,
            "projected_qty": projected_qty,
            "open_orders": len(open_orders),
            "trades_today": trades_today,
            "spread": spread,
            "volume": volume,
            "cooldown_until": cooldown_until.isoformat() if cooldown_until else None,
        },
        "config": asdict(cfg),
    }


def load_trade_targets() -> Tuple[Decimal, Decimal]:
    """Return (profit_target_per_share, stop_loss_per_share) from env vars.

    Env vars: AUTO_PROFIT_TARGET (default 0.10), AUTO_STOP_LOSS (default 0.50).
    These are the fixed dollar amounts enforced on every automated trade.
    """
    profit = Decimal(os.environ.get("AUTO_PROFIT_TARGET", "0.10"))
    stop = Decimal(os.environ.get("AUTO_STOP_LOSS", "0.50"))
    return profit, stop


def compute_exit_prices(
    entry: Decimal,
    direction: str,
    profit_target: Decimal,
    stop_loss: Decimal,
) -> Tuple[Decimal, Decimal]:
    """Return (profit_price, stop_price) for OCO exit orders.

    direction: "LONG" → profit above entry, stop below.
               "SHORT" → profit below entry, stop above.
    """
    if direction == "LONG":
        return entry + profit_target, entry - stop_loss
    return entry - profit_target, entry + stop_loss


def minimal_portfolio(balances: dict, positions_response: dict) -> dict:
    """Build a minimal portfolio payload for risk validation from raw Tradier responses."""
    balance = balances.get("balances") or {}
    # Realized and unrealized P&L are independent components. Using `or`
    # discarded open losses whenever close_pl was non-zero.
    today_pl = (
        (_safe_float(balance.get("close_pl")) or 0.0)
        + (_safe_float(balance.get("open_pl")) or 0.0)
    )
    raw_pos = positions_response.get("positions")
    if raw_pos in (None, "null"):
        raw_list: list = []
    elif isinstance(raw_pos, dict):
        inner = raw_pos.get("position", [])
        raw_list = [inner] if isinstance(inner, dict) else (inner if isinstance(inner, list) else [])
    else:
        raw_list = []

    stocks = [
        {"symbol": str(p.get("symbol", "")).upper(), "qty": _safe_float(p.get("quantity")) or 0.0}
        for p in raw_list
        if isinstance(p, dict)
    ]
    return {"summary": {"todayPL": today_pl}, "stocks": stocks}


def risk_status(*, portfolio_payload: dict, orders_response: dict) -> dict:
    cfg = load_risk_config()
    open_orders = active_orders(orders_response)
    trades_today = journal_count_since(ENTRY_EVENT_TYPES, "accepted", _today_start_utc())
    daily_pnl = account_day_pnl(portfolio_payload)
    return {
        "kill_switch": risk_control_get("kill_switch"),
        "daily_pnl": daily_pnl,
        "daily_loss_remaining": max(abs(cfg.max_daily_loss) + daily_pnl, 0),
        "open_orders": len(open_orders),
        "trades_today": trades_today,
        "trades_remaining": max(cfg.max_trades_per_day - trades_today, 0),
        "config": asdict(cfg),
        "recent_events": journal_recent(20),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
