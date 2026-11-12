"""
Daily auto-start for AutoPilot paper trading on a server (EC2).

Off unless AUTOPILOT_AUTOSTART=true. On each trading day (exchange calendar:
holidays skipped, early closes honoured) it starts a Daily Picks **paper**
session at AUTOPILOT_AUTOSTART_TIME (default 09:15 ET) and stops it, with a
flatten, 10 minutes after the close. It never starts a live session.

Rules (decide() below):
- Start once per day. If you stop the session by hand, it stays stopped for
  the rest of that day. A server restart during the day starts it again (the
  restart restores open positions first).
- A session someone started by hand is never stopped by the schedule; it
  ends at its own session end.

Settings (env):
  AUTOPILOT_AUTOSTART=true          turn the schedule on
  AUTOPILOT_AUTOSTART_TIME=09:15    ET start time
  AUTOPILOT_RISK_DOLLARS=50         $ risked per trade
  AUTOPILOT_MAX_PRICE=150           highest share price considered
"""
from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta
from typing import Optional, Tuple

DEFAULT_START = time(9, 15)
LAST_ENTRY = time(15, 0)
STOP_AFTER_CLOSE = timedelta(minutes=10)
FLATTEN_BEFORE_CLOSE = timedelta(minutes=5)
LAST_ENTRY_BEFORE_CLOSE = timedelta(minutes=60)


def enabled() -> bool:
    return os.environ.get("AUTOPILOT_AUTOSTART", "").strip().lower() in {"1", "true", "yes"}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def start_time() -> time:
    try:
        return time.fromisoformat(os.environ.get("AUTOPILOT_AUTOSTART_TIME", "") or "09:15")
    except ValueError:
        return DEFAULT_START


def _shift(t: time, delta: timedelta) -> time:
    return (datetime.combine(date(2000, 1, 3), t) + delta).time()


def session_params(hours: Tuple[time, time]) -> dict:
    """Start-request fields for a day with these regular hours."""
    _, close = hours
    return {
        "strategy": "daily_picks",
        "paper_mode": True,
        "risk_dollars": _env_float("AUTOPILOT_RISK_DOLLARS", 50.0),
        "max_price": _env_float("AUTOPILOT_MAX_PRICE", 150.0),
        # Early close (e.g. 13:00): flatten and stop entries relative to it
        "session_end": _shift(close, -FLATTEN_BEFORE_CLOSE).strftime("%H:%M"),
        "last_entry": min(LAST_ENTRY, _shift(close, -LAST_ENTRY_BEFORE_CLOSE)).strftime("%H:%M"),
    }


def decide(now_et: datetime, hours: Optional[Tuple[time, time]], *, running: bool,
           ours_running: bool, started_on: Optional[date]) -> Optional[Tuple[str, dict]]:
    """("start", params) | ("stop", {}) | None for this moment."""
    if not hours:
        return None  # weekend or holiday
    stop_at = _shift(hours[1], STOP_AFTER_CLOSE)
    t = now_et.time()
    if ours_running and t >= stop_at:
        return "stop", {}
    if not running and started_on != now_et.date() and start_time() <= t < _shift(hours[1], -FLATTEN_BEFORE_CLOSE):
        return "start", session_params(hours)
    return None
