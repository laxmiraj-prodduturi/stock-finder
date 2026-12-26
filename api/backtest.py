"""
Backtest reports (research/*_backtest.py) stored on the trading server for the Backtests page.

  POST /backtest/import          a report from a research run (X-Weekly-Token, no login)
  GET  /backtest/reports         one summary per report, newest first (behind the login)
  GET  /backtest/reports/{id}    the full report (behind the login)

Table backtest_report (this module only).
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import Column, DateTime, Integer, String, Text, select
from sqlalchemy.orm import Session

from api import database
from api.database import Base

router = APIRouter(prefix="/backtest", tags=["backtest"])
TOKEN_PATHS = {"/backtest/import"}
MAX_BYTES = 8_000_000


class BacktestReport(Base):
    __tablename__ = "backtest_report"
    id          = Column(Integer, primary_key=True, autoincrement=True)
    strategy    = Column(String(40), nullable=False, index=True)
    title       = Column(String(200), nullable=True)
    created     = Column(String(32), nullable=False)        # when the research run finished (UTC ISO)
    verdict     = Column(String(20), nullable=True)
    received_at = Column(DateTime, default=datetime.utcnow)
    report      = Column(Text, nullable=False)


def init() -> None:
    Base.metadata.create_all(database.engine, tables=[BacktestReport.__table__])


def summary(r: BacktestReport) -> dict:
    rep = json.loads(r.report)
    res = rep.get("results") or {}
    return {"id": r.id, "strategy": r.strategy, "title": r.title, "created": r.created, "verdict": r.verdict,
            "period": rep.get("period"), "live": (res.get("live") or {}).get("metrics"),
            "spy": (res.get("spy") or {}).get("metrics"), "walk_forward": (res.get("walk_forward") or {}).get("metrics"),
            "checks": rep.get("checks")}


@router.post("/import")
async def receive(request: Request):
    from api.weekly.router import import_token_ok
    if not import_token_ok(request):
        raise HTTPException(401, "bad or missing X-Weekly-Token")
    raw = await request.body()
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, "report too large")
    try:
        rep = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "not JSON")
    if not isinstance(rep, dict) or not rep.get("strategy") or not rep.get("created") or not isinstance(rep.get("results"), dict):
        raise HTTPException(400, "strategy, created and results are required")
    with Session(database.engine) as s:
        dup = s.scalars(select(BacktestReport).where(BacktestReport.strategy == str(rep["strategy"])[:40],
                                                     BacktestReport.created == str(rep["created"])[:32])).first()
        if dup:
            return {"id": dup.id, "created": False}
        r = BacktestReport(strategy=str(rep["strategy"])[:40], title=str(rep.get("title") or "")[:200],
                           created=str(rep["created"])[:32], verdict=str(rep.get("verdict") or "")[:20], report=raw.decode())
        s.add(r)
        s.commit()
        return {"id": r.id, "created": True}


@router.get("/reports")
def reports(limit: int = 30):
    with Session(database.engine) as s:
        rows = s.scalars(select(BacktestReport).order_by(BacktestReport.id.desc()).limit(min(max(limit, 1), 100))).all()
        return {"reports": [summary(r) for r in rows]}


@router.get("/reports/{rid}")
def report(rid: int):
    with Session(database.engine) as s:
        r: Optional[BacktestReport] = s.get(BacktestReport, rid)
        if not r:
            raise HTTPException(404, "report not found")
        return {"id": r.id, **json.loads(r.report)}
