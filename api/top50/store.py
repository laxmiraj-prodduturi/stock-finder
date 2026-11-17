"""
Top 50 tables. They share the app's database engine (SQLite or MySQL) but
nothing else: no existing table is read or written here.

  top50_fundamentals  cached data per symbol: `info` = Yahoo screener quote,
                      `statements` = Finnhub metrics (column names kept from v1)
  top50_run           one row per refresh
  top50_eval          every screened stock's metrics, filters and score, per run
  top50_member        the 50 stocks of a run, in order, with tier
  top50_change        entered / exited alerts with the reason
  top50_holding       flat copy of each list for downstream use: one row per stock
                      per run, plain columns (no JSON to parse)
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, Text, select
from sqlalchemy.orm import Session

from api import database
from api.database import Base


class Top50Fundamentals(Base):
    __tablename__ = "top50_fundamentals"
    symbol        = Column(String(16), primary_key=True)
    info          = Column(Text, nullable=True)
    statements    = Column(Text, nullable=True)
    info_at       = Column(DateTime, nullable=True)   # naive UTC
    statements_at = Column(DateTime, nullable=True)


class Top50Run(Base):
    __tablename__ = "top50_run"
    id          = Column(Integer, primary_key=True, autoincrement=True)
    run_date    = Column(String(10), nullable=False, index=True)   # ET trading date
    started_at  = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    status      = Column(String(16), nullable=False, default="running")  # running | ok | failed
    trigger     = Column(String(16), nullable=False, default="schedule")  # schedule | manual
    summary     = Column(Text, nullable=True)
    error       = Column(Text, nullable=True)


class Top50Eval(Base):
    __tablename__ = "top50_eval"
    id       = Column(Integer, primary_key=True, autoincrement=True)
    run_id   = Column(Integer, nullable=False, index=True)
    symbol   = Column(String(16), nullable=False, index=True)
    theme_id = Column(String(32), nullable=True)
    passed   = Column(Boolean, nullable=False, default=False)
    rank     = Column(Integer, nullable=True)
    score    = Column(Float, nullable=True)
    payload  = Column(Text, nullable=False)


class Top50Member(Base):
    __tablename__ = "top50_member"
    id       = Column(Integer, primary_key=True, autoincrement=True)
    run_id   = Column(Integer, nullable=False, index=True)
    symbol   = Column(String(16), nullable=False)
    position = Column(Integer, nullable=False)
    tier     = Column(String(16), nullable=False)


class Top50Change(Base):
    __tablename__ = "top50_change"
    id         = Column(Integer, primary_key=True, autoincrement=True)
    run_id     = Column(Integer, nullable=False, index=True)
    run_date   = Column(String(10), nullable=False, index=True)
    symbol     = Column(String(16), nullable=False, index=True)
    change     = Column(String(8), nullable=False)   # entered | exited
    position   = Column(Integer, nullable=True)
    reason     = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Top50Holding(Base):
    """One row per listed stock per run, in plain columns, for downstream code.

    Latest list:  SELECT * FROM top50_holding
                  WHERE run_id = (SELECT MAX(run_id) FROM top50_holding) ORDER BY position
    """
    __tablename__ = "top50_holding"
    id                 = Column(Integer, primary_key=True, autoincrement=True)
    run_id             = Column(Integer, nullable=False, index=True)
    run_date           = Column(String(10), nullable=False, index=True)
    position           = Column(Integer, nullable=False)
    symbol             = Column(String(16), nullable=False, index=True)
    name               = Column(String(128), nullable=True)
    tier               = Column(String(16), nullable=False)
    theme_id           = Column(String(32), nullable=True)
    theme              = Column(String(64), nullable=True)
    industry           = Column(String(64), nullable=True)
    market_cap         = Column(Float, nullable=True)           # USD
    cap_bucket         = Column(String(8), nullable=True)       # large | mid | small
    price              = Column(Float, nullable=True)
    price_date         = Column(String(10), nullable=True)
    scored_by          = Column(String(8), nullable=False)      # ai | numbers
    score              = Column(Float, nullable=True)           # out of 100
    score_sector       = Column(Float, nullable=True)           # out of 25
    score_growth       = Column(Float, nullable=True)           # out of 20
    score_quality      = Column(Float, nullable=True)           # out of 20
    score_moat         = Column(Float, nullable=True)           # out of 15
    score_management   = Column(Float, nullable=True)           # out of 10
    score_valuation    = Column(Float, nullable=True)           # out of 10
    reference_score    = Column(Float, nullable=True)           # numbers-based baseline
    criteria_status    = Column(String(10), nullable=True)      # pass | near_miss
    criterion_missed   = Column(Text, nullable=True)
    fiscal_year_end    = Column(String(10), nullable=True)
    revenue_cagr_3y    = Column(Float, nullable=True)           # 0.25 = 25%
    revenue_cagr_5y    = Column(Float, nullable=True)
    eps_cagr_3y        = Column(Float, nullable=True)
    roic_avg           = Column(Float, nullable=True)
    roic_min           = Column(Float, nullable=True)
    roe_5y             = Column(Float, nullable=True)
    gross_margin       = Column(Float, nullable=True)
    operating_margin   = Column(Float, nullable=True)
    fcf_margin         = Column(Float, nullable=True)
    debt_to_equity     = Column(Float, nullable=True)
    pe                 = Column(Float, nullable=True)
    forward_pe         = Column(Float, nullable=True)
    peg                = Column(Float, nullable=True)
    ev_ebitda          = Column(Float, nullable=True)
    theme_ev_ebitda    = Column(Float, nullable=True)           # theme median
    moat_type          = Column(String(32), nullable=True)
    thesis             = Column(Text, nullable=True)
    catalyst           = Column(Text, nullable=True)
    biggest_risk       = Column(Text, nullable=True)
    thesis_breaker     = Column(Text, nullable=True)
    flags              = Column(Text, nullable=True)            # "; "-separated
    created_at         = Column(DateTime, default=datetime.utcnow)


def holding_row(run_id: int, run_date: str, position: int, sym: str, tier: str, e: dict) -> Top50Holding:
    from api.top50 import scoring

    m, ai, ref = e["metrics"], e.get("ai"), e.get("score") or {}
    comps = ai["scores"] if ai else ref.get("components", {})
    return Top50Holding(
        run_id=run_id, run_date=run_date, position=position, symbol=sym, name=(m.get("name") or "")[:128],
        tier=tier, theme_id=e.get("theme_id"), theme=e.get("theme_name"), industry=m.get("industry"),
        market_cap=m.get("market_cap"), cap_bucket=scoring.cap_bucket(m.get("market_cap")),
        price=m.get("price"), price_date=m.get("price_date"), scored_by="ai" if ai else "numbers",
        score=ai["total"] if ai else ref.get("total"),
        score_sector=comps.get("sector"), score_growth=comps.get("growth"), score_quality=comps.get("quality"),
        score_moat=comps.get("moat"), score_management=comps.get("management"),
        score_valuation=comps.get("valuation"), reference_score=ref.get("total"),
        criteria_status=e.get("status"), criterion_missed=(e.get("near_miss") or [None])[0],
        fiscal_year_end=m.get("latest_fy"), revenue_cagr_3y=m.get("rev_cagr"), revenue_cagr_5y=m.get("rev_cagr_5y"),
        eps_cagr_3y=m.get("eps_cagr"), roic_avg=m.get("roic_avg"), roic_min=m.get("roic_min"),
        roe_5y=m.get("roe_avg"), gross_margin=m.get("gross_margin"), operating_margin=m.get("op_margin"),
        fcf_margin=m.get("fcf_margin"), debt_to_equity=m.get("debt_to_equity"), pe=m.get("pe"),
        forward_pe=m.get("forward_pe"), peg=m.get("peg"), ev_ebitda=m.get("ev_ebitda"),
        theme_ev_ebitda=e.get("peer_ev_ebitda"),
        moat_type=(ai or {}).get("moat_type"), thesis=(ai or {}).get("thesis"),
        catalyst=(ai or {}).get("catalyst"), biggest_risk=(ai or {}).get("biggest_risk"),
        thesis_breaker=(ai or {}).get("thesis_breaker"), flags="; ".join(ref.get("flags") or []) or None)


TABLES = [Top50Fundamentals.__table__, Top50Run.__table__, Top50Eval.__table__,
          Top50Member.__table__, Top50Change.__table__, Top50Holding.__table__]


def init() -> None:
    Base.metadata.create_all(database.engine, tables=TABLES)
    # A run still marked "running" at startup was cut off by a restart
    with _session() as s:
        for r in s.scalars(select(Top50Run).where(Top50Run.status == "running")).all():
            r.status, r.finished_at, r.error = "failed", datetime.utcnow(), "interrupted (server stopped)"
        s.commit()


def _session() -> Session:
    return Session(database.engine)


def _dumps(v) -> str:
    return json.dumps(v, default=str, separators=(",", ":"))


def _loads(v):
    return json.loads(v) if v else None


# ── fundamentals cache ───────────────────────────────────────────────────────

def load_fundamentals(symbols: List[str]) -> Dict[str, dict]:
    with _session() as s:
        rows = s.scalars(select(Top50Fundamentals).where(Top50Fundamentals.symbol.in_(symbols))).all()
        return {r.symbol: {"info": _loads(r.info), "statements": _loads(r.statements),
                           "info_at": r.info_at, "statements_at": r.statements_at} for r in rows}


def save_fundamentals(symbol: str, *, info: Optional[dict] = None, statements: Optional[dict] = None) -> None:
    now = datetime.utcnow()
    with _session() as s:
        row = s.get(Top50Fundamentals, symbol) or Top50Fundamentals(symbol=symbol)
        if info is not None:
            row.info, row.info_at = _dumps(info), now
        if statements is not None:
            row.statements, row.statements_at = _dumps(statements), now
        s.merge(row)
        s.commit()


# ── runs ─────────────────────────────────────────────────────────────────────

def run_start(run_date: str, trigger: str) -> int:
    with _session() as s:
        r = Top50Run(run_date=run_date, started_at=datetime.utcnow(), status="running", trigger=trigger)
        s.add(r)
        s.commit()
        return r.id


def run_finish(run_id: int, *, status: str, summary: Optional[dict] = None, error: Optional[str] = None) -> None:
    with _session() as s:
        r = s.get(Top50Run, run_id)
        r.status, r.finished_at = status, datetime.utcnow()
        r.summary = _dumps(summary) if summary is not None else r.summary
        r.error = error
        s.commit()


def save_results(run_id: int, run_date: str, evals: Dict[str, dict], ranks: Dict[str, int],
                 members: List[str], tiers: Dict[str, str], changes: List[dict]) -> None:
    with _session() as s:
        for sym, e in evals.items():
            s.add(Top50Eval(run_id=run_id, symbol=sym, theme_id=e.get("theme_id"), passed=not e["failures"],
                            rank=ranks.get(sym), score=(e.get("score") or {}).get("total"), payload=_dumps(e)))
        for i, sym in enumerate(members, 1):
            s.add(Top50Member(run_id=run_id, symbol=sym, position=i, tier=tiers[sym]))
            s.add(holding_row(run_id, run_date, i, sym, tiers[sym], evals[sym]))
        for c in changes:
            s.add(Top50Change(run_id=run_id, run_date=run_date, symbol=c["symbol"], change=c["change"],
                              position=c.get("rank"), reason=c["reason"]))
        s.commit()


def _run_row(r: Top50Run) -> dict:
    return {"id": r.id, "run_date": r.run_date, "status": r.status, "trigger": r.trigger,
            "started_at": r.started_at.isoformat() + "Z" if r.started_at else None,
            "finished_at": r.finished_at.isoformat() + "Z" if r.finished_at else None,
            "summary": _loads(r.summary), "error": r.error}


def last_run(status: Optional[str] = "ok") -> Optional[dict]:
    with _session() as s:
        q = select(Top50Run).order_by(Top50Run.id.desc()).limit(1)
        if status:
            q = q.where(Top50Run.status == status)
        r = s.scalars(q).first()
        return _run_row(r) if r else None


def ai_runs_on(run_date: str) -> int:
    """How many runs on this date called Claude (for the daily call limit).

    Counts every attempt, including calls that failed and fell back to the numbers-based
    list: a failed call may still have been billed, and must not be retried without end.
    """
    with _session() as s:
        rows = s.scalars(select(Top50Run.summary).where(Top50Run.run_date == run_date)).all()
    return sum(1 for r in rows if r and ('"mode":"ai"' in r or '"ai_attempted":true' in r))


def mark_ai_attempt(run_id: int) -> None:
    """Record that this run is about to call Claude, before the call (see ai_runs_on)."""
    with _session() as s:
        r = s.get(Top50Run, run_id)
        summary = _loads(r.summary) if r.summary else {}
        summary["ai_attempted"] = True
        r.summary = _dumps(summary)
        s.commit()


def run_by_id(run_id: int) -> Optional[dict]:
    with _session() as s:
        r = s.get(Top50Run, run_id)
        return _run_row(r) if r else None


def members(run_id: int) -> List[dict]:
    with _session() as s:
        rows = s.scalars(select(Top50Member).where(Top50Member.run_id == run_id)
                         .order_by(Top50Member.position)).all()
        return [{"symbol": r.symbol, "position": r.position, "tier": r.tier} for r in rows]


def evals(run_id: int, symbols: Optional[List[str]] = None) -> Dict[str, dict]:
    with _session() as s:
        q = select(Top50Eval).where(Top50Eval.run_id == run_id)
        if symbols is not None:
            q = q.where(Top50Eval.symbol.in_(symbols))
        return {r.symbol: {**_loads(r.payload), "rank": r.rank} for r in s.scalars(q).all()}


def ranks(run_id: int) -> Dict[str, int]:
    with _session() as s:
        rows = s.execute(select(Top50Eval.symbol, Top50Eval.rank)
                         .where(Top50Eval.run_id == run_id, Top50Eval.rank.is_not(None))).all()
        return {sym: rk for sym, rk in rows}


def changes(limit: int = 200, run_id: Optional[int] = None) -> List[dict]:
    with _session() as s:
        q = select(Top50Change).order_by(Top50Change.id.desc()).limit(limit)
        if run_id is not None:
            q = q.where(Top50Change.run_id == run_id)
        return [{"id": c.id, "run_id": c.run_id, "run_date": c.run_date, "symbol": c.symbol,
                 "change": c.change, "position": c.position, "reason": c.reason,
                 "created_at": c.created_at.isoformat() + "Z" if c.created_at else None}
                for c in s.scalars(q).all()]


def symbol_history(symbol: str, limit: int = 60) -> List[dict]:
    with _session() as s:
        rows = s.execute(select(Top50Run.run_date, Top50Eval.rank, Top50Eval.score, Top50Eval.passed)
                         .join(Top50Run, Top50Run.id == Top50Eval.run_id)
                         .where(Top50Eval.symbol == symbol, Top50Run.status == "ok")
                         .order_by(Top50Run.id.desc()).limit(limit)).all()
        return [{"run_date": d, "rank": r, "score": sc, "passed": p} for d, r, sc, p in rows]
