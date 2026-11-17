"""
Trade research tables (shares the app's database engine; touches no other table).

  trade_proposal  one row per research run: the inputs sent, Claude's proposal, the
                  sizing computed in code, usage/cost, and any order placed from it
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import List, Optional

from sqlalchemy import Column, DateTime, Integer, String, Text, select
from sqlalchemy.orm import Session

from api import database
from api.database import Base


class TradeProposal(Base):
    __tablename__ = "trade_proposal"
    id          = Column(Integer, primary_key=True, autoincrement=True)
    created_at  = Column(DateTime, default=datetime.utcnow, index=True)   # naive UTC
    run_date    = Column(String(10), nullable=False, index=True)          # ET date
    status      = Column(String(16), nullable=False, default="running")   # running | ready | failed
    decision    = Column(String(8), nullable=True)                        # BUY | WAIT
    ticker      = Column(String(16), nullable=True)
    inputs      = Column(Text, nullable=True)
    proposal    = Column(Text, nullable=True)
    sizing      = Column(Text, nullable=True)
    usage       = Column(Text, nullable=True)
    orders      = Column(Text, nullable=True)                             # JSON list of orders placed
    error       = Column(Text, nullable=True)


def init() -> None:
    Base.metadata.create_all(database.engine, tables=[TradeProposal.__table__])
    with Session(database.engine) as s:  # a run cut off by a restart
        for r in s.scalars(select(TradeProposal).where(TradeProposal.status == "running")).all():
            r.status, r.error = "failed", "interrupted (server stopped)"
        s.commit()


def _j(v):
    return json.dumps(v, default=str) if v is not None else None


def _l(v):
    return json.loads(v) if v else None


def row(r: TradeProposal) -> dict:
    return {"id": r.id, "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
            "run_date": r.run_date, "status": r.status, "decision": r.decision, "ticker": r.ticker,
            "inputs": _l(r.inputs), "proposal": _l(r.proposal), "sizing": _l(r.sizing), "usage": _l(r.usage),
            "orders": _l(r.orders) or [], "error": r.error}


def start(run_date: str, inputs: dict) -> int:
    with Session(database.engine) as s:
        r = TradeProposal(run_date=run_date, status="running", inputs=_j(inputs))
        s.add(r)
        s.commit()
        return r.id


def finish(pid: int, *, status: str, proposal=None, sizing=None, usage=None, error=None) -> None:
    with Session(database.engine) as s:
        r = s.get(TradeProposal, pid)
        r.status, r.error = status, error
        if proposal is not None:
            r.proposal = _j(proposal)
            r.decision = proposal["decision"]["action"]
            r.ticker = proposal["decision"].get("ticker") or None
        if sizing is not None:
            r.sizing = _j(sizing)
        if usage is not None:
            r.usage = _j(usage)
        s.commit()


def add_order(pid: int, order: dict) -> None:
    with Session(database.engine) as s:
        r = s.get(TradeProposal, pid)
        orders = _l(r.orders) or []
        orders.append(order)
        r.orders = _j(orders)
        s.commit()


def get(pid: int) -> Optional[dict]:
    with Session(database.engine) as s:
        r = s.get(TradeProposal, pid)
        return row(r) if r else None


def recent(limit: int = 20) -> List[dict]:
    with Session(database.engine) as s:
        rows = s.scalars(select(TradeProposal).order_by(TradeProposal.id.desc()).limit(limit)).all()
        return [row(r) for r in rows]


def _params(inputs: Optional[str]) -> dict:
    try:
        return (json.loads(inputs) or {}).get("params") or {}
    except (TypeError, ValueError):
        return {}


def runs_on(run_date: str) -> int:
    """Claude runs started on this date, failed ones included: a run that fails mid-research
    has usually already paid for Claude turns and web searches, so it counts toward the
    daily limit (otherwise a failing run could be retried without end). Free rules-engine
    runs don't count."""
    with Session(database.engine) as s:
        rows = s.scalars(select(TradeProposal.inputs).where(TradeProposal.run_date == run_date)).all()
    return sum(1 for i in rows if _params(i).get("engine", "claude") != "rules")


def ran_today(run_date: str, source: str) -> bool:
    """Whether a run from this source (auto | manual) started on this date, failed ones included."""
    with Session(database.engine) as s:
        rows = s.scalars(select(TradeProposal.inputs).where(TradeProposal.run_date == run_date)).all()
    return any(_params(i).get("source") == source for i in rows)
