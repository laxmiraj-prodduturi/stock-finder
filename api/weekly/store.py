"""
Weekly Picks tables (shares the app's database engine; touches no other table).

  weekly_run    one row per research run: made here (source "local") or received from the
                research machine (source "import:<host>")
  weekly_trade  one paper trade per pick on the trading server
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import List, Optional

from sqlalchemy import Column, DateTime, Float, Integer, String, Text, select
from sqlalchemy.orm import Session

from api import database
from api.database import Base


class WeeklyRun(Base):
    __tablename__ = "weekly_run"
    id         = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)   # naive UTC
    week_of    = Column(String(10), nullable=False, index=True)          # Monday, ET date
    status     = Column(String(16), nullable=False, default="running")   # running | ready | failed
    trigger    = Column(String(16), nullable=True)                       # schedule | manual | import
    source     = Column(String(80), nullable=False, default="local")
    origin_id  = Column(Integer, nullable=True)                          # run id on the research machine
    model      = Column(String(80), nullable=True)
    market     = Column(Text, nullable=True)
    picks      = Column(Text, nullable=True)
    candidates = Column(Text, nullable=True)
    usage      = Column(Text, nullable=True)
    push       = Column(Text, nullable=True)
    error      = Column(Text, nullable=True)


class WeeklyTrade(Base):
    __tablename__ = "weekly_trade"
    id             = Column(Integer, primary_key=True, autoincrement=True)
    run_id         = Column(Integer, nullable=False, index=True)
    week_of        = Column(String(10), nullable=False, index=True)
    symbol         = Column(String(16), nullable=False)
    rank           = Column(Integer, nullable=True)
    shares         = Column(Integer, nullable=False)
    entry_limit    = Column(Float, nullable=False)
    stop           = Column(Float, nullable=False)
    target         = Column(Float, nullable=False)
    entry_deadline = Column(String(10), nullable=False)   # last ET date an entry may fill
    exit_on        = Column(String(10), nullable=False)   # ET date of the time exit
    status         = Column(String(10), nullable=False, default="pending")  # pending|open|closed|expired|cancelled
    created_at     = Column(DateTime, default=datetime.utcnow)
    filled_at      = Column(DateTime, nullable=True)
    fill_price     = Column(Float, nullable=True)
    exited_at      = Column(DateTime, nullable=True)
    exit_price     = Column(Float, nullable=True)
    exit_reason    = Column(String(16), nullable=True)    # stop | target | week_end
    pnl            = Column(Float, nullable=True)
    r              = Column(Float, nullable=True)
    note           = Column(Text, nullable=True)


TABLES = [WeeklyRun.__table__, WeeklyTrade.__table__]


def init() -> None:
    Base.metadata.create_all(database.engine, tables=TABLES)
    with Session(database.engine) as s:  # a run cut off by a restart
        for r in s.scalars(select(WeeklyRun).where(WeeklyRun.status == "running")).all():
            r.status, r.error = "failed", "interrupted (server stopped)"
        s.commit()


def _j(v):
    return json.dumps(v, default=str) if v is not None else None


def _l(v):
    return json.loads(v) if v else None


def run_row(r: WeeklyRun, full: bool = True) -> dict:
    out = {"id": r.id, "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
           "week_of": r.week_of, "status": r.status, "trigger": r.trigger, "source": r.source,
           "origin_id": r.origin_id, "model": r.model, "picks": _l(r.picks) or [], "market": _l(r.market),
           "usage": _l(r.usage), "push": _l(r.push), "error": r.error}
    if full:
        out["candidates"] = _l(r.candidates) or []
    return out


def start(week_of: str, trigger: str, model: str) -> int:
    with Session(database.engine) as s:
        r = WeeklyRun(week_of=week_of, status="running", trigger=trigger, source="local", model=model)
        s.add(r)
        s.commit()
        return r.id


def finish(run_id: int, *, status: str, market=None, picks=None, candidates=None, usage=None,
           error: Optional[str] = None) -> None:
    with Session(database.engine) as s:
        r = s.get(WeeklyRun, run_id)
        r.status, r.error = status, error
        for k, v in (("market", market), ("picks", picks), ("candidates", candidates), ("usage", usage)):
            if v is not None:
                setattr(r, k, _j(v))
        s.commit()


def set_push(run_id: int, push: dict) -> None:
    with Session(database.engine) as s:
        r = s.get(WeeklyRun, run_id)
        r.push = _j(push)
        s.commit()


def save_import(payload: dict, source: str) -> tuple:
    """(run id, created?) — the same research run sent twice is stored once."""
    with Session(database.engine) as s:
        dup = s.scalars(select(WeeklyRun).where(WeeklyRun.source == source,
                                                WeeklyRun.origin_id == payload["origin_id"])).first()
        if dup:
            return dup.id, False
        r = WeeklyRun(week_of=payload["week_of"], status="ready", trigger="import", source=source,
                      origin_id=payload["origin_id"], model=payload.get("model"), market=_j(payload.get("market")),
                      picks=_j(payload["picks"]), candidates=_j(payload.get("candidates")),
                      usage=_j(payload.get("usage")))
        s.add(r)
        s.commit()
        return r.id, True


def get(run_id: int) -> Optional[dict]:
    with Session(database.engine) as s:
        r = s.get(WeeklyRun, run_id)
        return run_row(r) if r else None


def latest(status: Optional[str] = "ready") -> Optional[dict]:
    with Session(database.engine) as s:
        q = select(WeeklyRun).order_by(WeeklyRun.id.desc()).limit(1)
        if status:
            q = q.where(WeeklyRun.status == status)
        r = s.scalars(q).first()
        return run_row(r) if r else None


def recent(limit: int = 12) -> List[dict]:
    with Session(database.engine) as s:
        rows = s.scalars(select(WeeklyRun).order_by(WeeklyRun.id.desc()).limit(limit)).all()
        return [run_row(r, full=False) for r in rows]


def ran_for_week(week_of: str, trigger: str) -> bool:
    """Whether a run with this trigger already started for the week (failed ones included)."""
    with Session(database.engine) as s:
        return s.scalars(select(WeeklyRun.id).where(WeeklyRun.week_of == week_of, WeeklyRun.source == "local",
                                                    WeeklyRun.trigger == trigger).limit(1)).first() is not None


def trade_row(t: WeeklyTrade) -> dict:
    iso = (lambda d: d.isoformat() + "Z" if d else None)
    return {"id": t.id, "run_id": t.run_id, "week_of": t.week_of, "symbol": t.symbol, "rank": t.rank,
            "shares": t.shares, "entry_limit": t.entry_limit, "stop": t.stop, "target": t.target,
            "entry_deadline": t.entry_deadline, "exit_on": t.exit_on, "status": t.status,
            "created_at": iso(t.created_at), "filled_at": iso(t.filled_at), "fill_price": t.fill_price,
            "exited_at": iso(t.exited_at), "exit_price": t.exit_price, "exit_reason": t.exit_reason,
            "pnl": t.pnl, "r": t.r, "note": t.note}
