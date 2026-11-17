"""Performance page: both $25,000 paper accounts, daily Trade Research values, Claude spend."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from api import database, performance
from api.database import DailySummary
from api.top50 import store as top50_store
from api.trade_research import paper, store as tr_store

MON_11AM = datetime(2026, 11, 16, 16, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _tables():
    tr_store.init()
    paper.init()
    top50_store.init()
    performance.init()


@pytest.fixture
def market(monkeypatch):
    prices = {"SPY": 600.0, "NVDA": 160.0}
    monkeypatch.delenv("TRADE_RESEARCH_MODE", raising=False)
    monkeypatch.setattr(paper, "_quotes", lambda syms: {s: {"price": prices[s]} for s in syms if s in prices})
    monkeypatch.setattr(paper, "_market_open", lambda now=None: True)
    monkeypatch.setattr(paper, "_today", lambda: date(2026, 11, 16))
    monkeypatch.setattr(paper, "_next_trading_day", lambda d: d + timedelta(days=1))
    return prices


def test_max_drawdown():
    assert performance.max_drawdown([100, 120, 90, 130, 117]) == {"usd": -30.0, "pct": -25.0}
    assert performance.max_drawdown([100, 101]) == {"usd": 0.0, "pct": 0.0}


def test_autopilot_value_is_25000_plus_cumulative_pnl():
    with Session(database.engine) as s:
        s.add_all([DailySummary(trade_date="2026-11-12", trades=3, wins=0, losses=3, realized_pnl=-121.07, total_r=-2.4),
                   DailySummary(trade_date="2026-11-13", trades=2, wins=1, losses=1, realized_pnl=-43.82, total_r=-0.9),
                   DailySummary(trade_date="2026-11-16", trades=1, wins=1, losses=0, realized_pnl=99.44, total_r=2.0)])
        s.commit()
    ap = performance.build()["autopilot"]
    assert ap["start_cash"] == 25000
    assert [d["value"] for d in ap["days"]] == [24878.93, 24835.11, 24934.55]
    t = ap["totals"]
    assert t["trades"] == 6 and t["wins"] == 2 and t["pnl"] == -65.45 and t["return_pct"] == -0.26
    assert t["max_drawdown"]["usd"] == -164.89
    assert t["best_day"]["date"] == "2026-11-16" and t["worst_day"]["date"] == "2026-11-12"
    assert ap["verdict"] == "collecting"


def test_trade_research_not_started_does_not_open_the_account(market):
    assert performance.record_trade_research_day(date(2026, 11, 16)) is None
    tr = performance.build()["trade_research"]
    assert tr["started"] is False
    assert not performance._paper_started()  # reading performance never opens the paper account


def test_trade_research_daily_values_against_spy(market, monkeypatch):
    paper.account()                                               # opens: $25,000, SPY 600
    with Session(database.engine) as s:                           # opened Monday morning
        s.query(paper.PaperAccount).update({"started_at": datetime(2026, 11, 16, 14, 0)})
        s.commit()
    paper.place("NVDA", "buy", 15, 160.0, "gtc", 1, now=MON_11AM)  # fills at 160: $2,400 invested
    assert performance.record_trade_research_day(date(2026, 11, 16))["total_value"] == 25000.0

    market.update(NVDA=140.0, SPY=606.0)                          # NVDA -$300, SPY +1%
    performance.record_trade_research_day(date(2026, 11, 17))
    market.update(NVDA=180.0, SPY=612.0)                          # live now: NVDA +$300 vs cost
    tr = performance.build(now=datetime(2026, 11, 18, 16, 0, tzinfo=timezone.utc))["trade_research"]
    assert tr["started"] and tr["start_cash"] == 25000
    t = tr["totals"]
    assert t["value"] == 25300.0 and t["pnl"] == 300.0 and t["return_pct"] == 1.2
    assert t["spy_return_pct"] == 2.0 and t["vs_spy_pts"] == -0.8
    assert t["filled_buys"] == 1 and t["open_positions"] == 1
    values = [p["value"] for p in tr["days"]]
    assert [p["date"] for p in tr["days"]] == ["2026-11-16", "2026-11-16", "2026-11-17", "2026-11-18"]
    assert values == [25000.0, 25000.0, 24700.0, 25300.0] and tr["days"][-1]["live"]
    assert [p["spy_return_pct"] for p in tr["days"]] == [0.0, 0.0, 1.0, 2.0]
    assert t["max_drawdown"]["usd"] == -300.0
    with Session(database.engine) as s:
        assert s.query(performance.TradePaperDaily).count() == 2


def test_record_is_safe_to_rerun(market):
    paper.account()
    performance.record_trade_research_day(date(2026, 11, 16))
    market.update(SPY=610.0)
    performance.record_trade_research_day(date(2026, 11, 16))
    with Session(database.engine) as s:
        rows = s.query(performance.TradePaperDaily).all()
    assert len(rows) == 1 and rows[0].spy_close == 610.0


def test_ai_cost_sums_both_features():
    pid = tr_store.start("2026-11-17", {})
    tr_store.finish(pid, status="ready", proposal={"decision": {"action": "WAIT", "ticker": ""}},
                    sizing={}, usage={"est_cost_usd": 0.42})
    run_id = top50_store.run_start("2026-11-17", "manual")
    top50_store.run_finish(run_id, status="ok", summary={"mode": "ai", "ai": {"usage": {"est_cost_usd": 0.35}}})
    cost = performance.build()["ai_cost"]
    assert cost == {"trade_research_usd": 0.42, "trade_research_runs": 1, "top50_usd": 0.35, "total_usd": 0.77}


def test_endpoint(market):
    from fastapi.testclient import TestClient
    from api.main import app
    body = TestClient(app).get("/performance").json()
    assert set(body) >= {"autopilot", "trade_research", "ai_cost", "generated_at"}
