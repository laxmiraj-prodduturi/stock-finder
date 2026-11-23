"""Weekly Picks: plan math, model-output checks, the run pipeline, import and paper trading."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from api.weekly import dossier, paper, plan, research, service, store

ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _tables(_isolated_db, monkeypatch):
    store.init()
    for k in ("WEEKLY_RESEARCH_ENABLED", "WEEKLY_PUSH_URL", "WEEKLY_PUSH_TOKEN", "WEEKLY_IMPORT_TOKEN",
              "WEEKLY_EXTRA_SYMBOLS", "WEEKLY_PAPER"):
        monkeypatch.delenv(k, raising=False)


def et(*a):
    return datetime(*a, tzinfo=ET)


def bars(n=260, start=100.0, drift=0.002, seed=1):
    rng = np.random.default_rng(seed)
    close = start * np.cumprod(1 + drift + rng.normal(0, 0.01, n))
    idx = pd.bdate_range(end="2026-11-20", periods=n)
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99, "Close": close,
                         "Volume": np.full(n, 2_000_000.0)}, index=idx)


# ── plan ─────────────────────────────────────────────────────────────────────

def test_levels_from_close_and_atr():
    lv = plan.levels(100.0, 2.0, {"entry_atr": 0.1, "stop_atr": 1.5, "target_r": 1.5})
    assert lv["entry_limit"] == 100.2 and lv["stop"] == 97.2 and lv["target"] == 104.7
    assert plan.levels(100.0, 0, None) is None


def test_shares_take_the_smallest_of_risk_cap_and_cash():
    p = {"risk_pct": 1.0, "max_position_pct": 20.0}
    assert plan.shares(100, 97, 25000, 25000, p) == 50        # cap: $5,000 / $100 (risk would allow 83)
    assert plan.shares(100, 90, 25000, 25000, p) == 25        # risk: $250 / $10
    assert plan.shares(100, 97, 25000, 1234, p) == 12         # cash left
    sized = plan.size_picks([{"entry_limit": 100, "stop": 97}] * 6, 25000, 25000, p)
    assert [s["shares"] for s in sized] == [50, 50, 50, 50, 50, 0]


def test_week_of_plans_the_coming_week_on_weekends():
    assert plan.week_of(date(2026, 11, 22)) == date(2026, 11, 23)   # Sunday → next Monday
    assert plan.week_of(date(2026, 11, 25)) == date(2026, 11, 23)   # Wednesday → this Monday


# ── data ─────────────────────────────────────────────────────────────────────

def test_technicals_and_exclusions():
    t = dossier.technicals(bars())
    assert t["close"] > 0 and t["atr14"] > 0 and 0 <= t["rsi14"] <= 100 and t["sma200"]
    assert dossier.technicals(bars(30)) is None
    assert dossier.exclusion(t, "2026-11-25").startswith("reports earnings")
    assert dossier.exclusion({**t, "avg_dollar_volume": 1e6}, None).startswith("average daily")
    assert dossier.exclusion(t, None) is None
    up, down = dossier.tech_score(t, {"ret_3m": 0}), dossier.tech_score(dossier.technicals(bars(drift=-0.003)), {"ret_3m": 0})
    assert up > down


# ── model output checks ──────────────────────────────────────────────────────

def test_review_falls_back_to_avoid():
    assert research.validate_review({"verdict": "BUY!!", "conviction": 42})["verdict"] == "avoid"
    r = research.validate_review({"setup": "no_setup", "verdict": "candidate", "conviction": 9})
    assert r["verdict"] == "avoid" and r["conviction"] == 9
    assert research.validate_review({"setup": "breakout", "verdict": "candidate", "conviction": "7"})["conviction"] == 7


def test_rank_keeps_real_candidates_and_caps_a_theme():
    cands = [{"symbol": s, "theme": th} for s, th in (("A", "chips"), ("B", "chips"), ("C", "chips"), ("D", "banks"))]
    out = research.validate_rank({"picks": [{"symbol": s, "why": "x"} for s in ("ZZZ", "A", "A", "B", "C", "D")]},
                                 cands, 5)
    assert [p["symbol"] for p in out["picks"]] == ["A", "B", "D"]
    assert any("ZZZ" in n for n in out["notes"]) and any("C dropped" in n for n in out["notes"])


# ── the run ──────────────────────────────────────────────────────────────────

@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("WEEKLY_RESEARCH_ENABLED", "true")
    monkeypatch.setattr(service.llm, "status", lambda: {"ok": True})
    cands = [{"symbol": s, "name": f"{s} Inc", "theme": "chips" if s in ("AAA", "BBB", "CCC") else "banks",
              "fundamentals": {}} for s in ("AAA", "BBB", "CCC", "DDD", "EEE")]
    monkeypatch.setattr(service, "_top50_candidates", lambda: (cands, "2026-11-16"))
    data = {s: bars(seed=i, drift=0.003 if s != "EEE" else -0.003) for i, s in enumerate(["AAA", "BBB", "CCC", "DDD", "EEE", "SPY"])}
    monkeypatch.setattr(dossier, "history", lambda syms: {s: data[s] for s in syms if s in data})
    monkeypatch.setattr(dossier, "vix_level", lambda: 18.0)
    monkeypatch.setattr(dossier, "earnings_in", lambda a, b: ({"DDD": "2026-11-24"}, None))
    monkeypatch.setattr(dossier, "headlines", lambda *a, **k: [{"title": "AAA wins contract", "url": "u", "published": "2026-11-20"}])
    monkeypatch.setattr(dossier, "filings", lambda *a, **k: [])
    prompts = []

    def fake_chat(system, user, schema, temperature=0.2):
        prompts.append(user)
        if "CANDIDATES" in user:
            return {"market_note": "Calm.", "picks": [{"symbol": "BBB", "why": "pullback"},
                                                       {"symbol": "NOPE", "why": "?"}, {"symbol": "AAA", "why": "trend"}]}, {"calls": 1}
        good = "STOCK AAA" in user or "STOCK BBB" in user
        return {"notes": "", "setup": "trend_continuation" if good else "no_setup", "news_read": "neutral",
                "verdict": "candidate" if good else "avoid", "conviction": 7, "thesis": ["above averages"],
                "risks": ["market"], "catalysts_this_week": []}, {"calls": 1, "seconds": 1.0}
    monkeypatch.setattr(research.llm, "chat_json", fake_chat)
    return prompts


def test_run_reviews_ranks_and_plans_in_code(world):
    res = service.run(trigger="manual", week="2026-11-23", now=et(2026, 11, 22, 19, 0))
    assert res["status"] == "ok" and res["picks"] == 2
    run = store.latest()
    assert [p["symbol"] for p in run["picks"]] == ["BBB", "AAA"]
    p = run["picks"][0]
    assert p["stop"] < p["entry_limit"] < p["target"] and p["example_shares"] > 0
    assert {x["symbol"]: x["why"] for x in run["market"]["excluded"]}["DDD"].startswith("reports earnings")
    assert run["push"]["status"] == "skipped"
    assert any("AAA wins contract" in u for u in world)   # headlines reach the model


def test_vix_stand_down_makes_no_picks(world, monkeypatch):
    monkeypatch.setattr(dossier, "vix_level", lambda: 35.0)
    res = service.run(trigger="manual", week="2026-11-23", now=et(2026, 11, 22, 19, 0))
    assert res["picks"] == 0 and not world      # the model is not called at all


def test_run_refuses_without_the_model(world, monkeypatch):
    monkeypatch.setattr(service.llm, "status", lambda: {"ok": False, "detail": "model qwen3:4b is not pulled"})
    res = service.run(trigger="manual", week="2026-11-23")
    assert res["status"] == "failed" and "not pulled" in store.get(res["run_id"])["error"]


def test_schedule_runs_once_per_week_and_catches_up(monkeypatch):
    monkeypatch.setenv("WEEKLY_RESEARCH_ENABLED", "true")
    assert service.due(et(2026, 11, 22, 18, 0)) is None             # Sunday before 19:00
    assert service.due(et(2026, 11, 22, 19, 5)) == "2026-11-23"
    assert service.due(et(2026, 11, 24, 8, 0)) == "2026-11-23"      # asleep Sunday: catch up Tuesday
    assert service.due(et(2026, 11, 26, 8, 0)) is None               # entry window over
    store.start("2026-11-23", "schedule", "m")
    assert service.due(et(2026, 11, 22, 19, 5)) is None


# ── import + paper ───────────────────────────────────────────────────────────

PICK = {"symbol": "AAA", "entry_limit": 100.0, "stop": 97.0, "target": 104.5, "name": "AAA Inc"}


def test_import_validation():
    ok = service.clean_import({"origin_id": 3, "week_of": "2026-11-23", "picks": [PICK], "host": "personal.local"})
    assert ok["picks"][0]["rank"] == 1 and ok["host"] == "personal.local"
    for bad in ({"origin_id": 3, "week_of": "2026-11-24", "picks": []},
                {"origin_id": 3, "week_of": "2026-11-23", "picks": [{**PICK, "stop": 101}]},
                {"origin_id": 3, "week_of": "2026-11-23", "picks": [{**PICK, "symbol": "a;b"}]}):
        with pytest.raises(ValueError):
            service.clean_import(bad)


def test_import_endpoint_needs_the_token(monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import app
    monkeypatch.setenv("WEEKLY_IMPORT_TOKEN", "t" * 32)
    monkeypatch.setattr(paper.plan, "week_dates", lambda m, n=None: {"first": "2026-11-23", "entry_deadline": "2099-01-01", "last": "2026-11-27"})
    c = TestClient(app)
    body = {"origin_id": 7, "week_of": "2026-11-23", "picks": [PICK], "host": "personal.local"}
    assert c.post("/weekly/import", json=body).status_code == 401
    assert c.post("/weekly/import", json=body, headers={"X-Weekly-Token": "wrong"}).status_code == 401
    r = c.post("/weekly/import", json=body, headers={"X-Weekly-Token": "t" * 32})
    assert r.status_code == 200 and r.json()["created"] and r.json()["paper"]["created"] == 1
    again = c.post("/weekly/import", json=body, headers={"X-Weekly-Token": "t" * 32}).json()
    assert again["created"] is False                      # same run sent twice is stored once


def _open(monkeypatch):
    monkeypatch.setattr(paper.plan, "week_dates", lambda m, n=None: {"first": "2026-11-23", "entry_deadline": "2026-11-24", "last": "2026-11-27"})
    monkeypatch.setattr(paper, "datetime", type("D", (datetime,), {"now": staticmethod(lambda tz=None: et(2026, 11, 22, 20))}))
    rid, _ = store.save_import(service.clean_import({"origin_id": 1, "week_of": "2026-11-23", "picks": [PICK]}), "import:x")
    return paper.open_week(rid)


def q(p):
    return {"AAA": {"price": p}}


def test_paper_trade_fills_then_hits_target(monkeypatch):
    assert _open(monkeypatch)["created"] == 1
    assert paper.check(et(2026, 11, 23, 10), q(100.5))["filled"] == 0        # above the limit
    assert paper.check(et(2026, 11, 23, 10, 5), q(99.9))["filled"] == 1
    assert paper.check(et(2026, 11, 24, 11), q(104.6))["closed"] == 1
    s = paper.summary()
    t = s["trades"][0]
    assert t["exit_reason"] == "target" and t["pnl"] == round((104.6 - 99.9) * t["shares"], 2)
    assert s["equity"] == round(25000 + t["pnl"], 2)


def test_paper_stop_and_time_exit_and_expiry(monkeypatch):
    _open(monkeypatch)
    paper.check(et(2026, 11, 23, 10), q(99.0))
    paper.check(et(2026, 11, 23, 11), q(96.5))
    assert paper.summary()["trades"][0]["exit_reason"] == "stop"

    rid, _ = store.save_import(service.clean_import({"origin_id": 2, "week_of": "2026-11-23", "picks": [PICK]}), "import:x")
    paper.open_week(rid)
    paper.check(et(2026, 11, 24, 10), q(99.5))
    assert paper.check(et(2026, 11, 27, 15, 0), q(101))["closed"] == 0
    assert paper.check(et(2026, 11, 27, 15, 51), q(101))["closed"] == 1
    assert paper.summary()["trades"][0]["exit_reason"] == "week_end"

    rid, _ = store.save_import(service.clean_import({"origin_id": 3, "week_of": "2026-11-23", "picks": [PICK]}), "import:x")
    paper.open_week(rid)
    assert paper.check(et(2026, 11, 25, 10), q(99))["expired"] == 1          # after the entry deadline


def test_weekend_import_waits_for_monday(monkeypatch):
    _open(monkeypatch)
    assert paper.check(et(2026, 11, 20, 10), q(99))["filled"] == 0           # a trading day before week_of
