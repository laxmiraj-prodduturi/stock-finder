"""
Weekly trade plans and the trading week's dates. Pure functions, no I/O except the market
calendar (which falls back to weekdays when it has no source).

Plan for each pick (all from the last daily close and the 14-day ATR):
  entry limit  close + WEEKLY_ENTRY_ATR × ATR      (default 0.10: tolerates a small gap up, no chasing)
  stop         entry − WEEKLY_STOP_ATR × ATR       (default 1.5)
  target       entry + WEEKLY_TARGET_R × risk      (default 1.5R)
  time exit    the week's last trading day near the close
  entry window the first WEEKLY_ENTRY_DAYS trading days of the week (default 2); unfilled → expired

Sizing: risk WEEKLY_RISK_PCT of equity per trade (default 1%), at most WEEKLY_MAX_POSITION_PCT
of equity in one position (default 20%), whole shares, never more than the cash left.
"""
from __future__ import annotations

import math
import os
from datetime import date, datetime, timedelta
from typing import List, Optional


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def params() -> dict:
    return {"entry_atr": _env_float("WEEKLY_ENTRY_ATR", 0.10), "stop_atr": _env_float("WEEKLY_STOP_ATR", 1.5),
            "target_r": _env_float("WEEKLY_TARGET_R", 1.5), "risk_pct": _env_float("WEEKLY_RISK_PCT", 1.0),
            "max_position_pct": _env_float("WEEKLY_MAX_POSITION_PCT", 20.0),
            "entry_days": max(1, _env_int("WEEKLY_ENTRY_DAYS", 2))}


# ── the trading week ─────────────────────────────────────────────────────────

def week_of(d: date) -> date:
    """Monday of the week the picks are for: a weekend run plans the coming week."""
    if d.weekday() >= 5:
        return d + timedelta(days=7 - d.weekday())
    return d - timedelta(days=d.weekday())


def trading_days(monday: date) -> List[date]:
    from api import market_calendar
    return [monday + timedelta(days=i) for i in range(5)
            if market_calendar.session_hours(monday + timedelta(days=i))]


def week_dates(monday: date, entry_days: Optional[int] = None) -> dict:
    """{'first', 'entry_deadline', 'last'} trading days of the week (ISO), or None values for a
    week with no trading days."""
    days = trading_days(monday)
    if not days:
        return {"first": None, "entry_deadline": None, "last": None}
    n = entry_days or params()["entry_days"]
    return {"first": days[0].isoformat(), "entry_deadline": days[min(n, len(days)) - 1].isoformat(),
            "last": days[-1].isoformat()}


# ── prices ───────────────────────────────────────────────────────────────────

def _tick(price: float) -> float:
    return round(price, 2) if price >= 1 else round(price, 4)


def levels(close: float, atr: float, p: Optional[dict] = None) -> Optional[dict]:
    """Entry limit, stop and target from the close and ATR, or None if they make no sense."""
    p = p or params()
    if not close or not atr or close <= 0 or atr <= 0:
        return None
    entry = _tick(close + p["entry_atr"] * atr)
    stop = _tick(entry - p["stop_atr"] * atr)
    if stop <= 0 or stop >= entry:
        return None
    target = _tick(entry + p["target_r"] * (entry - stop))
    return {"entry_limit": entry, "stop": stop, "target": target, "risk_per_share": round(entry - stop, 4),
            "reward_risk": p["target_r"], "atr": round(atr, 4), "close": close}


def shares(entry: float, stop: float, equity: float, cash_left: float, p: Optional[dict] = None) -> int:
    """Whole shares: the smaller of the risk budget, the position cap and the cash left."""
    p = p or params()
    risk = entry - stop
    if entry <= 0 or risk <= 0 or equity <= 0:
        return 0
    by_risk = equity * p["risk_pct"] / 100 / risk
    by_cap = equity * p["max_position_pct"] / 100 / entry
    by_cash = max(0.0, cash_left) / entry
    return max(0, math.floor(min(by_risk, by_cap, by_cash)))


def size_picks(picks: List[dict], equity: float, cash: float, p: Optional[dict] = None) -> List[dict]:
    """Add shares / cost / dollars at risk to each pick (in rank order), spending at most `cash`."""
    p = p or params()
    left = cash
    out = []
    for pk in picks:
        n = shares(pk["entry_limit"], pk["stop"], equity, left, p)
        cost = round(n * pk["entry_limit"], 2)
        left -= cost
        out.append({**pk, "shares": n, "cost": cost, "risk_usd": round(n * (pk["entry_limit"] - pk["stop"]), 2)})
    return out


def now_iso() -> str:
    return datetime.utcnow().isoformat() + "Z"
