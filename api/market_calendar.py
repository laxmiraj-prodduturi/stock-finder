"""
Exchange calendar: regular-session hours per day, with holidays and early closes.

Source: Tradier /v1/markets/calendar (one call per month, cached). Without a
configured source — or if it fails — falls back to weekdays 09:30–16:00 and
reports the result as assumed, not confirmed.

    from api import market_calendar
    market_calendar.configure(tradier_provider._get)   # once at startup
    hours = market_calendar.session_hours(date.today())  # (open, close) or None
"""
from __future__ import annotations

import logging
import threading
import time as _time
from datetime import date, time
from typing import Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

REGULAR = (time(9, 30), time(16, 0))
_CACHE_TTL = 6 * 3600  # re-fetch a month's calendar a few times a day at most

Fetch = Callable[[str, dict], dict]

_fetch: Optional[Fetch] = None
_months: Dict[Tuple[int, int], Tuple[float, Dict[date, Optional[Tuple[time, time]]]]] = {}
_lock = threading.Lock()


def configure(fetch: Optional[Fetch]) -> None:
    """Set the calendar source: a callable like TradierMarketProvider._get."""
    global _fetch
    _fetch = fetch
    with _lock:
        _months.clear()


def _parse_month(data: dict) -> Dict[date, Optional[Tuple[time, time]]]:
    days = ((data.get("calendar") or {}).get("days") or {}).get("day") or []
    if isinstance(days, dict):
        days = [days]
    out: Dict[date, Optional[Tuple[time, time]]] = {}
    for d in days:
        day = date.fromisoformat(d["date"])
        session = d.get("open") or {}
        if d.get("status") == "open" and session.get("start") and session.get("end"):
            h1, m1 = map(int, session["start"].split(":"))
            h2, m2 = map(int, session["end"].split(":"))
            out[day] = (time(h1, m1), time(h2, m2))
        else:
            out[day] = None
    return out


def _month(year: int, month: int) -> Optional[Dict[date, Optional[Tuple[time, time]]]]:
    if _fetch is None:
        return None
    key = (year, month)
    with _lock:
        hit = _months.get(key)
        if hit and _time.monotonic() - hit[0] < _CACHE_TTL:
            return hit[1]
    try:
        parsed = _parse_month(_fetch("v1/markets/calendar", {"month": month, "year": year}))
    except Exception as exc:
        logger.warning("market calendar fetch failed (%s-%02d): %s", year, month, type(exc).__name__)
        return hit[1] if hit else None
    if not parsed:
        return hit[1] if hit else None
    with _lock:
        _months[key] = (_time.monotonic(), parsed)
    return parsed


def session_info(day: date) -> dict:
    """{"hours": (open, close) | None, "confirmed": bool, "early_close": bool}."""
    month = _month(day.year, day.month)
    if month is not None and day in month:
        hours = month[day]
        return {"hours": hours, "confirmed": True,
                "early_close": bool(hours and hours[1] < REGULAR[1])}
    hours = REGULAR if day.weekday() < 5 else None
    return {"hours": hours, "confirmed": False, "early_close": False}


def session_hours(day: date) -> Optional[Tuple[time, time]]:
    return session_info(day)["hours"]
