"""
Paper trading for Weekly Picks on the trading server: its own $25,000 account
(WEEKLY_PAPER_START_CASH), separate from AutoPilot and Trade Research.

When a week's picks arrive (open_week), each becomes a pending limit buy sized in code
(plan.size_picks). Every 5 minutes while the market is open (check), using live Tradier quotes:
  pending → filled at the quote when it is at or below the entry limit and above the stop,
            from the week's first trading day; expired after the entry deadline
  open    → closed at the quote when it reaches the stop or the target, or from 15:50 ET on
            the week's last trading day (time exit)
Prices are checked every 5 minutes, so exits fill at the first quote past the level, which
can be worse than the level itself (like a real stop in a fast market). No commissions.

A new import for a week that already has pending trades cancels those (open positions stay).

Account value = starting cash + realized P&L; cash left = value − cost of open and pending trades.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, time, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from api import database
from api.weekly import plan, store
from api.weekly.store import WeeklyTrade

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
TIME_EXIT = time(15, 50)


def start_cash() -> float:
    try:
        return float(os.environ.get("WEEKLY_PAPER_START_CASH", "") or 25000)
    except ValueError:
        return 25000.0


def enabled() -> bool:
    """On where picks are received (the trading server), unless WEEKLY_PAPER=false."""
    if os.environ.get("WEEKLY_PAPER", "true").strip().lower() in {"0", "false", "no"}:
        return False
    return bool(os.environ.get("WEEKLY_IMPORT_TOKEN", "").strip())


def _quotes(symbols: List[str]) -> Dict[str, dict]:
    from api.trade_research import service
    return service._quotes(symbols)


def _cost(t: WeeklyTrade) -> float:
    return (t.fill_price or t.entry_limit) * t.shares


def _balances(s: Session) -> dict:
    rows = s.scalars(select(WeeklyTrade)).all()
    realized = round(sum(t.pnl or 0 for t in rows if t.status == "closed"), 2)
    committed = round(sum(_cost(t) for t in rows if t.status in ("pending", "open")), 2)
    equity = round(start_cash() + realized, 2)
    return {"equity": equity, "realized": realized, "committed": committed, "cash": round(equity - committed, 2)}


def open_week(run_id: int) -> dict:
    """Create pending trades from a stored run's picks. Returns what was created and skipped."""
    run = store.get(run_id)
    if not run or not run["picks"]:
        return {"created": 0, "skipped": [], "detail": "no picks"}
    dates = plan.week_dates(datetime.fromisoformat(run["week_of"]).date())
    if not dates["first"]:
        return {"created": 0, "skipped": [], "detail": "no trading days that week"}
    today = datetime.now(ET).date().isoformat()
    if dates["entry_deadline"] < today:
        return {"created": 0, "skipped": [], "detail": f"the entry window for {run['week_of']} has passed"}
    with Session(database.engine) as s:
        cancelled = 0
        for t in s.scalars(select(WeeklyTrade).where(WeeklyTrade.week_of == run["week_of"],
                                                     WeeklyTrade.status == "pending")).all():
            t.status, t.note = "cancelled", f"replaced by research run {run_id}"
            cancelled += 1
        s.flush()
        held = {t.symbol for t in s.scalars(select(WeeklyTrade).where(WeeklyTrade.status == "open")).all()}
        bal = _balances(s)
        picks = [p for p in run["picks"] if p["symbol"] not in held]
        sized = plan.size_picks(picks, bal["equity"], bal["cash"])
        created, skipped = 0, [{"symbol": p["symbol"], "why": "already held"} for p in run["picks"] if p["symbol"] in held]
        for p in sized:
            if p["shares"] < 1:
                skipped.append({"symbol": p["symbol"], "why": "no cash left for a whole share"})
                continue
            s.add(WeeklyTrade(run_id=run_id, week_of=run["week_of"], symbol=p["symbol"], rank=p.get("rank"),
                              shares=p["shares"], entry_limit=p["entry_limit"], stop=p["stop"], target=p["target"],
                              entry_deadline=dates["entry_deadline"], exit_on=dates["last"], status="pending"))
            created += 1
        s.commit()
    logger.info("Weekly paper: week %s, %d trades pending, %d replaced, %d skipped",
                run["week_of"], created, cancelled, len(skipped))
    return {"created": created, "cancelled": cancelled, "skipped": skipped}


def _market_open(now: datetime) -> bool:
    from api import market_calendar
    et = now.astimezone(ET)
    hours = market_calendar.session_hours(et.date())
    return bool(hours) and hours[0] <= et.time() < hours[1]


def _close(t: WeeklyTrade, price: float, reason: str, now: datetime) -> None:
    t.status, t.exit_price, t.exit_reason = "closed", round(price, 4), reason
    t.exited_at = now.astimezone(timezone.utc).replace(tzinfo=None)
    t.pnl = round((price - t.fill_price) * t.shares, 2)
    risk = t.fill_price - t.stop
    t.r = round((price - t.fill_price) / risk, 3) if risk > 0 else None


def check(now: Optional[datetime] = None, quotes: Optional[Dict[str, dict]] = None) -> dict:
    """Fill, exit and expire trades against live quotes. Safe to call at any time."""
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    today = et.date().isoformat()
    out = {"filled": 0, "closed": 0, "expired": 0}
    with Session(database.engine) as s:
        rows = s.scalars(select(WeeklyTrade).where(WeeklyTrade.status.in_(("pending", "open")))).all()
        for t in rows:
            if t.status == "pending" and t.entry_deadline < today:
                t.status, t.note = "expired", "the entry limit was not reached in the entry window"
                out["expired"] += 1
        live = [t for t in rows if t.status in ("pending", "open")]
        if not live or not _market_open(now):
            s.commit()
            return out
        quotes = quotes if quotes is not None else _quotes(sorted({t.symbol for t in live}))
        for t in live:
            price = (quotes.get(t.symbol) or {}).get("price")
            if not price:
                continue
            if t.status == "pending":
                if today < t.week_of:
                    continue  # imported over the weekend: wait for the week's open
                if t.stop < price <= t.entry_limit:
                    t.status, t.fill_price = "open", round(price, 4)
                    t.filled_at = now.astimezone(timezone.utc).replace(tzinfo=None)
                    out["filled"] += 1
                continue
            if price <= t.stop:
                _close(t, price, "stop", now)
            elif price >= t.target:
                _close(t, price, "target", now)
            elif today > t.exit_on or (today == t.exit_on and et.time() >= TIME_EXIT):
                _close(t, price, "week_end", now)
            else:
                continue
            out["closed"] += 1
        s.commit()
    return out


def summary(limit: int = 60) -> dict:
    with Session(database.engine) as s:
        bal = _balances(s)
        rows = s.scalars(select(WeeklyTrade).order_by(WeeklyTrade.id.desc()).limit(limit)).all()
        trades = [store.trade_row(t) for t in rows]
        closed = [t for t in s.scalars(select(WeeklyTrade).where(WeeklyTrade.status == "closed")).all()]
    rs = [t.r for t in closed if t.r is not None]
    held = [t for t in trades if t["status"] == "open"]
    if held:
        q = _quotes(sorted({t["symbol"] for t in held}))
        for t in held:
            price = (q.get(t["symbol"]) or {}).get("price")
            t["price"] = price
            t["unrealized"] = round((price - t["fill_price"]) * t["shares"], 2) if price else None
    unrealized = round(sum(t.get("unrealized") or 0 for t in held), 2)
    return {"start_cash": start_cash(), **bal, "unrealized": unrealized,
            "value": round(bal["equity"] + unrealized, 2),
            "return_pct": round((bal["equity"] + unrealized) / start_cash() * 100 - 100, 2),
            "closed": len(closed), "wins": sum(1 for t in closed if (t.pnl or 0) > 0),
            "avg_r": round(sum(rs) / len(rs), 3) if rs else None, "trades": trades}
