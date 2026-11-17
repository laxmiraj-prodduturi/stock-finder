"""
Performance of the two paper accounts, side by side (GET /performance).

Each feature has its own $25,000 of paper money; nothing is shared:

  AutoPilot       Daily Picks day trading. Its simulated broker starts every session
                  with $25,000 and is flat at the close, so the account view here is
                  $25,000 plus the cumulative realized P&L (from daily_summary).
                  Trade quality (R per trade, win rate, go-live verdict) comes from
                  paper_report, so both pages use one definition.
  Trade Research  Buys from the Top 50, held. One account for the whole test period.
                  Its value is recorded once a day after the close (trade_paper_daily,
                  written by analytics.run_daily) and compared with holding SPY over
                  the same dates.

Claude spend is reported next to the results, so returns can be judged net of it.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import Column, DateTime, Float, Integer, String, Text, select
from sqlalchemy.orm import Session

from api import database
from api.database import Base, DailySummary
from api.paper_broker import DEFAULT_STARTING_CASH as AUTOPILOT_START_CASH

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")


class TradePaperDaily(Base):
    """Trade Research paper account value at one day's close."""
    __tablename__ = "trade_paper_daily"
    id           = Column(Integer, primary_key=True, autoincrement=True)
    trade_date   = Column(String(10), unique=True, nullable=False, index=True)   # ET date
    total_value  = Column(Float, nullable=False)
    cash         = Column(Float, nullable=True)
    settled_cash = Column(Float, nullable=True)
    spy_close    = Column(Float, nullable=True)
    holdings     = Column(Text, nullable=True)                                    # JSON
    recorded_at  = Column(DateTime, default=datetime.utcnow)


def init() -> None:
    Base.metadata.create_all(database.engine, tables=[TradePaperDaily.__table__])


# ── recording ────────────────────────────────────────────────────────────────

def _paper_started() -> bool:
    from api.trade_research.paper import PaperAccount
    with Session(database.engine) as s:
        return s.scalars(select(PaperAccount.id).limit(1)).first() is not None


def record_trade_research_day(day: Optional[date] = None) -> Optional[dict]:
    """Upsert today's Trade Research account value. Does nothing before the account exists
    (reading the account would open it). Safe to rerun; never raises."""
    try:
        init()  # the CLI run-daily path may not have created the table
        if not _paper_started():
            return None
        from api.trade_research import paper
        day = day or datetime.now(ET).date()
        acct = paper.account()
        sc = acct["scorecard"]
        holdings = [{k: h.get(k) for k in ("symbol", "quantity", "avg_cost", "price", "value")}
                    for h in acct["holdings"]]
        with Session(database.engine) as s:
            row = s.scalars(select(TradePaperDaily).where(TradePaperDaily.trade_date == day.isoformat())).first()
            if row is None:
                row = TradePaperDaily(trade_date=day.isoformat())
                s.add(row)
            row.total_value = acct["total_value"]
            row.cash = round(acct["total_value"] - sum(h["value"] or 0 for h in acct["holdings"]), 2)
            row.settled_cash = acct["settled_cash"]
            row.spy_close = sc.get("spy_now")
            row.holdings = json.dumps(holdings)
            row.recorded_at = datetime.utcnow()
            s.commit()
        return {"trade_date": day.isoformat(), "total_value": acct["total_value"], "spy_close": sc.get("spy_now")}
    except Exception:
        logger.exception("performance: could not record the Trade Research day")
        return None


# ── metrics ──────────────────────────────────────────────────────────────────

def max_drawdown(values: List[float]) -> Dict[str, Optional[float]]:
    """Largest peak-to-trough fall of an account value series, in $ and % of the peak."""
    peak, worst, worst_pct = None, 0.0, 0.0
    for v in values:
        peak = v if peak is None else max(peak, v)
        if peak:
            worst = min(worst, v - peak)
            worst_pct = min(worst_pct, (v - peak) / peak * 100)
    return {"usd": round(worst, 2), "pct": round(worst_pct, 2)}


def _autopilot() -> dict:
    from api import paper_report
    with Session(database.engine) as s:
        rows = s.scalars(select(DailySummary).order_by(DailySummary.trade_date)).all()
    days, cum = [], 0.0
    for r in rows:
        pnl = float(r.realized_pnl or 0)
        cum += pnl
        days.append({"date": r.trade_date, "pnl": round(pnl, 2), "cum_pnl": round(cum, 2),
                     "value": round(AUTOPILOT_START_CASH + cum, 2), "trades": r.trades or 0,
                     "wins": r.wins or 0, "losses": r.losses or 0,
                     "total_r": float(r.total_r) if r.total_r is not None else None})
    report = paper_report.build(weeks=52)
    overall = report.get("overall") or {}
    traded = [d for d in days if d["trades"]]
    return {
        "start_cash": AUTOPILOT_START_CASH,
        "note": "Day trading, flat every night: value = $25,000 + all realized P&L so far.",
        "days": days,
        "totals": {
            "trading_days": len(days),
            "trades": sum(d["trades"] for d in days),
            "wins": sum(d["wins"] for d in days),
            "losses": sum(d["losses"] for d in days),
            "pnl": round(cum, 2),
            "return_pct": round(cum / AUTOPILOT_START_CASH * 100, 2),
            "max_drawdown": max_drawdown([AUTOPILOT_START_CASH] + [d["value"] for d in days]),
            "best_day": max(traded, key=lambda d: d["pnl"]) if traded else None,
            "worst_day": min(traded, key=lambda d: d["pnl"]) if traded else None,
            "win_rate": overall.get("win_rate"),
            "avg_r": overall.get("avg_r"),
            "avg_r_after_costs": overall.get("avg_r_after_costs"),
            "avg_r_stderr": overall.get("avg_r_stderr"),
        },
        "verdict": report.get("verdict"),
        "verdict_detail": report.get("verdict_detail"),
    }


def _trade_research(now: Optional[datetime] = None) -> dict:
    if not _paper_started():
        return {"started": False, "start_cash": None, "days": [], "totals": {},
                "note": "Starts with the first research run in paper mode."}
    from api.trade_research import paper
    from api.trade_research.paper import PaperAccount, PaperOrder
    with Session(database.engine) as s:
        acct_row = s.scalars(select(PaperAccount).order_by(PaperAccount.id).limit(1)).first()
        daily = s.scalars(select(TradePaperDaily).order_by(TradePaperDaily.trade_date)).all()
        filled = s.scalars(select(PaperOrder).where(PaperOrder.status == "filled")).all()
        start_cash, spy_start = acct_row.starting_cash, acct_row.spy_start
        start_date = acct_row.started_at.replace(tzinfo=timezone.utc).astimezone(ET).date().isoformat()
        buys = sum(1 for o in filled if o.side == "buy")
        sells = sum(1 for o in filled if o.side == "sell")
        points = [{"date": start_date, "value": start_cash, "spy": spy_start}]
        points += [{"date": d.trade_date, "value": d.total_value, "spy": d.spy_close} for d in daily
                   if d.trade_date >= start_date]
    live = paper.account()
    sc = live["scorecard"]
    today = (now or datetime.now(timezone.utc)).astimezone(ET).date().isoformat()
    if points[-1]["date"] != today:
        points.append({"date": today, "value": live["total_value"], "spy": sc.get("spy_now"), "live": True})
    elif len(points) > 1:  # today already recorded after the close; the live value replaces it
        points[-1] = {"date": today, "value": live["total_value"], "spy": sc.get("spy_now"), "live": True}
    for p in points:
        p["return_pct"] = round((p["value"] / start_cash - 1) * 100, 2)
        p["spy_return_pct"] = (round((p["spy"] / spy_start - 1) * 100, 2) if p.get("spy") and spy_start
                               else None)
    excess = (round(sc["return_pct"] - sc["spy_return_pct"], 2) if sc.get("spy_return_pct") is not None
              else None)
    return {
        "started": True,
        "start_cash": start_cash,
        "note": "Buy and hold from the Top 50. Value recorded after each close, compared with holding SPY.",
        "days": points,
        "holdings": live["holdings"],
        "totals": {
            "value": live["total_value"],
            "pnl": round(live["total_value"] - start_cash, 2),
            "return_pct": sc["return_pct"],
            "spy_return_pct": sc.get("spy_return_pct"),
            "vs_spy_pts": excess,
            "max_drawdown": max_drawdown([p["value"] for p in points]),
            "day": sc["day"], "test_days": sc["test_days"], "ends_on": sc["ends_on"],
            "filled_buys": buys, "filled_sells": sells, "open_positions": len(live["holdings"]),
            "settled_cash": live["settled_cash"],
        },
    }


def _ai_cost() -> dict:
    """Claude spend recorded by the features (estimates from token counts)."""
    from api.top50.store import Top50Run
    from api.trade_research.store import TradeProposal
    with Session(database.engine) as s:
        tr = [json.loads(u) for u in s.scalars(select(TradeProposal.usage)).all() if u]
        t50 = [json.loads(u) for u in s.scalars(select(Top50Run.summary)).all() if u]
    tr_cost = sum(float(u.get("est_cost_usd") or 0) for u in tr)
    tr_claude = [u for u in tr if u.get("engine", "claude") != "rules"]
    t50_cost = sum(float(((u.get("ai") or {}).get("usage") or {}).get("est_cost_usd") or 0) for u in t50)
    return {"trade_research_usd": round(tr_cost, 2), "trade_research_runs": len(tr_claude),
            "top50_usd": round(t50_cost, 2), "total_usd": round(tr_cost + t50_cost, 2)}


def build(now: Optional[datetime] = None) -> dict:
    out: dict = {"generated_at": (now or datetime.now(timezone.utc)).astimezone(ET).isoformat(timespec="seconds")}
    for key, fn in (("autopilot", _autopilot), ("trade_research", lambda: _trade_research(now)),
                    ("ai_cost", _ai_cost)):
        try:
            out[key] = fn()
        except Exception as exc:
            logger.exception("performance: %s failed", key)
            out[key] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    return out
