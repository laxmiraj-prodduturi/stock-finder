"""Top 50 long-term list: metrics, filters, selection buffer, change reasons, daily run."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.top50 import finnhub, router, scoring, screener, selection, service, store, themes

NOW = datetime(2026, 11, 12, 22, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_live_claude(monkeypatch):
    """Tests never call the real model or download prices; AI tests patch ai_pick.call."""
    monkeypatch.setenv("TOP50_AI_ENABLED", "false")
    from api.top50 import labels
    labels.init()
    monkeypatch.setattr(labels, "download_bars", lambda syms: {})
YEARS = ["2023-12-31", "2024-12-31", "2025-12-31", "2026-09-30"]


def _series(values):
    return [[d, float(v)] for d, v in zip(YEARS, values)]


def make_fh(rev3=25.0, rev5=22.0, roe5=30.0, roic=(0.25, 0.26, 0.27, 0.28), gm=(0.70, 0.70, 0.71, 0.71),
            om=(0.30, 0.30, 0.31, 0.31), fcf=(0.20, 0.20, 0.21, 0.22), de=0.10, cov=50.0, pe=30.0, peg=1.4,
            ev=20.0, eps3=20.0, focf=15.0):
    """Finnhub /stock/metric shape: metric values in percent, series as fractions."""
    return {
        "metric": {"revenueGrowth3Y": rev3, "revenueGrowth5Y": rev5, "roe5Y": roe5, "epsGrowth3Y": eps3,
                   "focfCagr5Y": focf, "grossMarginTTM": gm[-1] * 100, "operatingMarginTTM": om[-1] * 100,
                   "totalDebt/totalEquityAnnual": de, "netInterestCoverageAnnual": cov, "peTTM": pe,
                   "pegTTM": peg, "evEbitdaTTM": ev},
        "series": {"roic": _series(roic), "grossMargin": _series(gm), "operatingMargin": _series(om),
                   "fcfMargin": _series(fcf)},
    }


def make_quote(industry="Software - Infrastructure", cap=50e9, price=100.0, name=None):
    theme = themes.theme_for(industry)
    return {"symbol": "X", "longName": name or "Test Co", "quoteType": "EQUITY", "marketCap": cap,
            "regularMarketPrice": price, "regularMarketTime": 1794517201, "forwardPE": 25.0,
            "firstTradeDateMilliseconds": 946684800000, "industry": industry,
            "theme_id": theme["id"] if theme else None}


# ── metrics & filters ────────────────────────────────────────────────────────

def test_metrics_from_finnhub():
    m = scoring.compute_metrics(make_quote(), make_fh(), NOW)
    assert m["rev_cagr"] == pytest.approx(0.25) and m["rev_cagr_5y"] == pytest.approx(0.22)
    assert m["rev_cagr_span"] == "3 yrs to FY2026" and m["latest_fy"] == "2026-09-30"
    assert m["roic_avg"] == pytest.approx(0.265) and m["roic_min"] == pytest.approx(0.25)
    assert m["roe_avg"] == pytest.approx(0.30)
    assert m["debt_to_equity"] == pytest.approx(0.10)
    assert m["gross_margin"] == pytest.approx(0.71)
    assert m["fcf_positive_years"] == 4 and m["price_date"] == "2026-11-12"


def test_quality_stock_passes_filters_and_scores_within_weights():
    theme = themes.by_id("software")
    m = scoring.compute_metrics(make_quote(), make_fh(), NOW)
    assert scoring.gate_failures(m, theme) == []
    s = scoring.score(m, theme, peer_ev_ebitda=25.0)
    for k, w in scoring.WEIGHTS.items():
        assert 0 <= s["components"][k] <= w
    assert s["total"] == pytest.approx(sum(s["components"].values()))


@pytest.mark.parametrize("q_kw,fh_kw,expect", [
    ({"industry": "Tobacco"}, {}, "not in a selected theme"),
    ({"cap": 5e8}, {}, "market cap below"),
    ({"price": 3}, {}, "price below"),
    ({}, {"rev3": 5.0}, "revenue CAGR 5.0%"),
    ({}, {"fcf": (0.05, 0.03, 0.01, -0.02)}, "free cash flow negative"),
    ({}, {"de": 0.9}, "debt/equity 0.90 above 0.50"),
    ({}, {"roic": (0.05,) * 4, "roe5": 6.0}, "ROIC/ROE"),
])
def test_filters_name_the_failure(q_kw, fh_kw, expect):
    q = make_quote(**q_kw)
    m = scoring.compute_metrics(q, make_fh(**fh_kw), NOW)
    failures = scoring.gate_failures(m, themes.theme_for(q["industry"]))
    assert any(expect in f for f in failures), failures


def test_missing_finnhub_data_is_excluded_not_guessed():
    m = scoring.compute_metrics(make_quote(), None, NOW)
    assert any("unverified" in f for f in scoring.hard_failures(m, themes.by_id("software")))


def test_every_industry_maps_to_one_theme():
    seen = {}
    for t in themes.THEMES:
        assert 0 < t["tailwind_points"] <= 25
        for ind in t["industries"]:
            assert ind not in seen
            seen[ind] = t["id"]


# ── selection ────────────────────────────────────────────────────────────────

def _evals(n, theme_of=lambda i: f"t{i % 8}"):
    """n passing stocks S001.. with descending scores."""
    return {f"S{i:03d}": {"theme_id": theme_of(i), "failures": [],
                          "metrics": {"market_cap": 20e9 if i % 3 else 5e9},
                          "score": {"total": 100 - i * 0.5, "flags": [],
                                    "components": {"quality": 10, "moat": 8, "management": 5, "sector": 20,
                                                   "growth": 10, "valuation": 5},
                                    "notes": {k: "x" for k in selection.COMPONENT_LABEL}}}
            for i in range(1, n + 1)}


def test_first_run_takes_top_50():
    out = selection.select(_evals(80), previous=[])
    assert out["members"] == [f"S{i:03d}" for i in range(1, 51)]


def test_member_within_keep_buffer_stays_and_new_strong_stock_enters():
    ev = _evals(80)
    prev = [f"S{i:03d}" for i in range(1, 51)]
    # S050 slips to rank 55: still within KEEP_RANK, so it stays
    ev["S050"]["score"]["total"] = ev["S055"]["score"]["total"] - 0.01
    out = selection.select(ev, prev)
    assert "S050" in out["members"]
    assert len(out["members"]) == 50

    # a newcomer jumps to #1: it enters and the weakest member leaves
    ev["NEW"] = {**ev["S001"], "score": {**ev["S001"]["score"], "total": 200}}
    out = selection.select(ev, prev)
    assert "NEW" in out["members"] and len(out["members"]) == 50


def test_member_outside_keep_buffer_leaves():
    ev = _evals(80)
    prev = [f"S{i:03d}" for i in range(1, 51)]
    ev["S010"]["score"]["total"] = 0  # last place
    out = selection.select(ev, prev)
    assert "S010" not in out["members"]
    assert "S051" in out["members"]  # next best fills the slot


def test_newcomer_ranked_41_to_50_waits_while_members_hold():
    ev = _evals(80)
    prev = [f"S{i:03d}" for i in range(1, 51) if i != 45] + ["S055"]
    out = selection.select(ev, prev)
    assert "S055" in out["members"] and "S045" not in out["members"]


def test_theme_cap():
    ev = _evals(80, theme_of=lambda i: "big" if i <= 20 else f"t{i % 8}")
    out = selection.select(ev, [])
    assert sum(1 for s in out["members"] if ev[s]["theme_id"] == "big") == selection.MAX_PER_THEME
    assert "S013" in out["cap_blocked"]


def test_tiers_sizes():
    ev = _evals(80)
    members = selection.select(ev, [])["members"]
    tiers = selection.assign_tiers(members, ev)
    counts = {t: list(tiers.values()).count(t) for t in ("core", "growth", "emerging")}
    assert counts == selection.TIER_SIZES
    assert all(ev[s]["metrics"]["market_cap"] >= 10e9 for s, t in tiers.items() if t == "core")


# ── reasons ──────────────────────────────────────────────────────────────────

def test_exit_reason_names_failed_filter():
    old = _evals(1)["S001"]
    new = {**old, "failures": ["free cash flow negative in FY2026"]}
    r = selection.explain_exit("S001", new, old, None, 3, None)
    assert "Failed a filter: free cash flow negative in FY2026" in r


def test_exit_reason_names_component_change():
    ev = _evals(1)["S001"]
    old = {**ev, "score": {**ev["score"], "total": 80, "components": {**ev["score"]["components"], "valuation": 9}}}
    new = {**ev, "score": {**ev["score"], "total": 72, "components": {**ev["score"]["components"], "valuation": 1},
                           "notes": {**ev["score"]["notes"], "valuation": "P/E 55"}}}
    r = selection.explain_exit("S001", new, old, 70, 30, None)
    assert "Fell to #70" in r and "Valuation -8.0 (P/E 55)" in r


def test_entry_reason_when_filter_newly_passes():
    ev = _evals(1)["S001"]
    old = {**ev, "failures": ["revenue CAGR 12.0% (FY2023→FY2026) below 15%"]}
    r = selection.explain_entry("S001", 12, ev, old, None)
    assert r.startswith("Entered at #12") and "yesterday it failed: revenue CAGR 12.0%" in r


# ── daily run end to end ─────────────────────────────────────────────────────

@pytest.fixture
def fake_market(monkeypatch):
    store.init()
    quotes = {
        "AAA": make_quote(name="Alpha"), "BBB": make_quote(name="Beta", cap=8e9),
        "CCC": make_quote(name="Gamma", industry="Semiconductors"),
        "BAD": make_quote(name="Slow", industry="Medical Devices"),
    }
    for sym, q in quotes.items():
        q["symbol"] = sym
    fh = {s: make_fh() for s in quotes}
    fh["BAD"] = make_fh(rev3=3.0)
    state = {"quotes": quotes, "fh": fh, "fail": set(), "screened_out": set()}
    monkeypatch.setattr(screener, "run", lambda restrict_to=None: {
        s: q for s, q in state["quotes"].items() if s not in state["screened_out"]})
    monkeypatch.setattr(screener, "universe", lambda: set(quotes) | {"NOPE"})
    monkeypatch.setattr(finnhub, "disabled_reason", lambda: None)
    monkeypatch.setattr(finnhub, "fetch", lambda s, **kw: None if s in state["fail"] else state["fh"].get(s))
    return state


def _expire_finnhub_cache():
    from api import database
    from sqlalchemy import update
    with database.engine.begin() as c:
        c.execute(update(store.Top50Fundamentals).values(statements_at=datetime(2026, 1, 1)))


def test_daily_run_records_entries_and_exits(fake_market):
    r1 = service.run(trigger="manual", now=NOW, use_ai=False)
    assert r1["status"] == "ok" and r1["summary"]["baseline"]
    first = [m["symbol"] for m in store.members(r1["run_id"])]
    assert set(first) == {"AAA", "BBB", "CCC"}  # BAD fails revenue growth
    assert store.changes() == []  # nothing to compare on the first run

    # Next day: BBB's free cash flow turns negative, BAD starts growing fast,
    # CCC drops out of the Yahoo screen, AAA's Finnhub request fails (cache used)
    fake_market["fh"]["BBB"] = make_fh(fcf=(0.2, 0.1, 0.05, -0.01))
    fake_market["fh"]["BAD"] = make_fh()
    fake_market["screened_out"].add("CCC")
    fake_market["fail"].add("AAA")
    _expire_finnhub_cache()

    r2 = service.run(trigger="manual", now=NOW, use_ai=False)
    assert r2["status"] == "ok" and not r2["summary"]["baseline"]
    second = [m["symbol"] for m in store.members(r2["run_id"])]
    assert "AAA" in second  # a failed download is not a reason to drop a stock
    assert r2["summary"]["data_gaps"]["finnhub_failed_used_cache"] == 1
    ch = {c["symbol"]: c for c in store.changes(run_id=r2["run_id"])}
    assert ch["BBB"]["change"] == "exited" and "free cash flow negative" in ch["BBB"]["reason"]
    assert ch["CCC"]["change"] == "exited" and "no longer passes the Yahoo screen" in ch["CCC"]["reason"]
    assert ch["BAD"]["change"] == "entered" and "yesterday it failed" in ch["BAD"]["reason"]


def test_finnhub_cache_avoids_refetching_same_day(fake_market, monkeypatch):
    service.run(trigger="manual", now=NOW, use_ai=False)
    calls = []
    monkeypatch.setattr(finnhub, "fetch", lambda s, **kw: calls.append(s) or fake_market["fh"][s])
    service.run(trigger="manual", now=NOW, use_ai=False)
    assert calls == []


def test_run_fails_cleanly_without_finnhub_key(fake_market, monkeypatch):
    service.run(trigger="manual", now=NOW, use_ai=False)
    monkeypatch.setattr(finnhub, "disabled_reason", lambda: "set FINNHUB_API_KEY")
    r = service.run(trigger="manual", now=NOW, use_ai=False)
    assert r["status"] == "failed" and "FINNHUB_API_KEY" in r["error"]
    assert store.last_run("ok")["id"] != r["run_id"]  # yesterday's list stays on screen


def test_new_data_source_is_a_baseline(fake_market):
    r1 = service.run(trigger="manual", now=NOW, use_ai=False)
    with store._session() as s:  # pretend the previous list came from the old Yahoo-only build
        row = s.get(store.Top50Run, r1["run_id"])
        row.summary = row.summary.replace('"data_source":"yahoo-screener+finnhub"', '"data_source":"yahoo"')
        s.commit()
    fake_market["screened_out"].add("CCC")
    r2 = service.run(trigger="manual", now=NOW, use_ai=False)
    assert r2["summary"]["baseline"] and store.changes(run_id=r2["run_id"]) == []


def test_endpoints(fake_market):
    service.run(trigger="manual", now=NOW, use_ai=False)
    app = FastAPI()
    app.include_router(router.router)
    client = TestClient(app)
    latest = client.get("/top50/latest").json()
    assert [r["symbol"] for r in latest["rows"]][:1] and latest["rows"][0]["components"]
    assert "not financial advice" in latest["disclaimer"]
    assert client.get("/top50/stock/AAA").json()["member"]["symbol"] == "AAA"
    assert client.get("/top50/stock/ZZZ").status_code == 404
    assert client.get("/top50/status").json()["last_run"]["status"] == "ok"


def test_schedule_weekly_monday_morning():
    from datetime import datetime as dt
    et = service.ET
    mon = dt(2026, 11, 16, 8, 5, tzinfo=et)                     # Monday 08:05 ET
    assert service.due(mon, "2026-11-09")
    assert not service.due(mon.replace(hour=7, minute=55), "2026-11-09")   # before 08:00
    assert not service.due(mon, "2026-11-16")                    # already ran today
    assert not service.due(dt(2026, 11, 17, 9, 0, tzinfo=et), "2026-11-09")  # Tuesday
    assert service.schedule_label() == "every Mon at 08:00 ET"


# ── Claude pick ──────────────────────────────────────────────────────────────

def _pick(sym, tier="core", total_each=10, reason=""):
    return {"symbol": sym, "tier": tier, "scores": {k: total_each for k in scoring.WEIGHTS},
            "moat_type": "switching_costs", "thesis": f"{sym} thesis", "catalyst": "c", "biggest_risk": "r",
            "thesis_breaker": "revenue CAGR below 10%", "change_reason": reason}


def _ai_out(picks, exits=()):
    return {"sector_views": [], "picks": picks, "exits": [{"symbol": s, "reason": r} for s, r in exits],
            "portfolio_risks": {"concentration": "", "macro": "", "currency": "", "regulatory": ""},
            "data_gaps": ""}


@pytest.fixture
def fake_claude(monkeypatch):
    from api.top50 import ai_pick
    monkeypatch.setenv("TOP50_AI_ENABLED", "true")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    state = {"outputs": [], "messages": []}

    def call(message):
        state["messages"].append(message)
        out = state["outputs"].pop(0)
        if isinstance(out, Exception):
            raise out
        return out, {"model": "claude-opus-5-5", "input_tokens": 1000, "output_tokens": 500, "est_cost_usd": 0.014}
    monkeypatch.setattr(ai_pick, "call", call)
    return state


def test_ai_pick_is_validated(fake_market, fake_claude):
    # ZZZ is not a candidate; scores above the weights are capped
    fake_claude["outputs"].append(_ai_out([_pick("AAA", total_each=99), _pick("CCC", "growth"), _pick("ZZZ")]))
    r = service.run(trigger="manual", now=NOW)
    assert r["summary"]["mode"] == "ai"
    assert [m["symbol"] for m in store.members(r["run_id"])] == ["AAA", "CCC"]
    assert any("ZZZ" in n for n in r["summary"]["ai"]["notes"])
    assert r["summary"]["ai"]["usage"]["est_cost_usd"] == 0.014
    ev = store.evals(r["run_id"], ["AAA"])["AAA"]
    assert ev["ai"]["total"] == sum(scoring.WEIGHTS.values())  # each component capped at its weight
    # the prompt carries real numbers with fiscal dates, never asks Claude for them
    msg = fake_claude["messages"][0]
    assert '"revenue_cagr_3y": "25.0%"' in msg and '"latest_fiscal_year_end": "2026-09-30"' in msg
    assert "NOPE" not in msg  # hard-excluded stocks are never sent


def test_ai_changes_carry_claudes_reasons(fake_market, fake_claude):
    fake_claude["outputs"].append(_ai_out([_pick("AAA"), _pick("CCC")]))
    service.run(trigger="manual", now=NOW)
    fake_claude["outputs"].append(_ai_out([_pick("AAA"), _pick("BBB", "emerging", reason="Revenue CAGR 25.0% FY2023→FY2026.")],
                                          exits=[("CCC", "Thesis-breaker hit: ROIC fell.")]))
    r = service.run(trigger="manual", now=NOW)
    ch = {c["symbol"]: c for c in store.changes(run_id=r["run_id"])}
    assert ch["BBB"]["change"] == "entered" and "Revenue CAGR 25.0%" in ch["BBB"]["reason"]
    assert ch["CCC"]["change"] == "exited" and ch["CCC"]["reason"] == "Thesis-breaker hit: ROIC fell."
    # yesterday's thesis-breaker is sent back so Claude can check it
    assert "revenue CAGR below 10%" in fake_claude["messages"][1]


def test_ai_failure_falls_back_without_false_alerts(fake_market, fake_claude):
    fake_claude["outputs"].append(_ai_out([_pick("AAA")]))
    service.run(trigger="manual", now=NOW)
    fake_claude["outputs"].append(RuntimeError("model stopped: refusal"))
    r = service.run(trigger="manual", now=NOW)
    assert r["summary"]["mode"] == "numbers" and "refusal" in r["summary"]["ai"]["error"]
    assert r["summary"]["baseline"] and store.changes(run_id=r["run_id"]) == []


def test_ai_daily_call_limit(fake_market, fake_claude, monkeypatch):
    monkeypatch.setenv("TOP50_AI_MAX_RUNS_PER_DAY", "1")
    fake_claude["outputs"].append(_ai_out([_pick("AAA")]))
    service.run(trigger="manual", now=NOW)
    r = service.run(trigger="manual", now=NOW)
    assert r["summary"]["mode"] == "numbers" and "daily limit" in r["summary"]["ai"]["off"]
    assert len(fake_claude["messages"]) == 1


def test_failed_ai_calls_count_toward_daily_limit(fake_market, fake_claude, monkeypatch):
    # a failed call (fallback to the numbers list) may still be billed: it uses up the limit
    monkeypatch.setenv("TOP50_AI_MAX_RUNS_PER_DAY", "2")
    fake_claude["outputs"] += [RuntimeError("timeout"), RuntimeError("timeout")]
    service.run(trigger="manual", now=NOW)
    service.run(trigger="manual", now=NOW)
    r = service.run(trigger="manual", now=NOW)
    assert "daily limit" in r["summary"]["ai"]["off"]
    assert len(fake_claude["messages"]) == 2


def test_run_crash_after_ai_call_still_counts(fake_market, fake_claude, monkeypatch):
    monkeypatch.setenv("TOP50_AI_MAX_RUNS_PER_DAY", "1")
    fake_claude["outputs"].append(_ai_out([_pick("AAA")]))
    def crash(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(store, "save_results", crash)
    assert service.run(trigger="manual", now=NOW)["status"] == "failed"
    assert store.ai_runs_on(NOW.astimezone(service.ET).date().isoformat()) == 1


def test_ai_theme_cap_enforced_in_code():
    from api.top50 import ai_pick
    evals = {f"S{i}": {"theme_id": "software"} for i in range(15)}
    out = _ai_out([_pick(f"S{i}") for i in range(15)])
    v = ai_pick.validate(out, list(evals), evals, [])
    assert len(v["members"]) == selection.MAX_PER_THEME
    assert sum("already has" in n for n in v["notes"]) == 3



@pytest.mark.parametrize("fh_kw,status", [
    ({}, "pass"),
    ({"rev3": 13.0}, "near_miss"),                 # within the 10% margin
    ({"rev3": 5.0}, "fail"),                       # too far
    ({"de": 0.8}, "near_miss"),                    # D/E 0.80 ≤ 1.0
    ({"de": 1.5}, "fail"),
    ({"rev3": 13.0, "de": 0.8}, "fail"),           # two misses
    ({"fcf": (0.05, 0.03, 0.01, -0.02)}, "fail"),  # hard exclusion
])
def test_near_miss_classification(fh_kw, status):
    theme = themes.by_id("software")
    m = scoring.compute_metrics(make_quote(), make_fh(**fh_kw), NOW)
    assert scoring.classify(m, theme)[0] == status


def test_fallback_ranks_full_passes_before_near_misses():
    ev = _evals(3)
    ev["S001"]["status"] = "near_miss"  # best score, but a near-miss
    assert selection.rank_candidates(ev)[-1] == "S001"


def test_interrupted_run_is_marked_failed():
    store.init()
    rid = store.run_start("2026-11-12", "manual")
    store.init()  # server restart
    assert store.run_by_id(rid)["status"] == "failed"



# ── flat holding table ───────────────────────────────────────────────────────

def test_holding_table_has_plain_columns(fake_market):
    r = service.run(trigger="manual", now=NOW, use_ai=False)
    with store._session() as s:
        rows = s.query(store.Top50Holding).filter_by(run_id=r["run_id"]).order_by(store.Top50Holding.position).all()
    assert [x.symbol for x in rows] == [m["symbol"] for m in store.members(r["run_id"])]
    aaa = next(x for x in rows if x.symbol == "AAA")
    assert aaa.revenue_cagr_3y == pytest.approx(0.25) and aaa.theme_id == "software" and aaa.scored_by == "numbers"
    assert aaa.score == pytest.approx(aaa.reference_score)


# ── 52-week labels ───────────────────────────────────────────────────────────

def _bars(closes, highs=None):
    import pandas as pd
    idx = pd.bdate_range(end="2026-11-12", periods=len(closes))
    return pd.DataFrame({"Close": closes, "High": highs or closes}, index=idx)


def _facts(drawdown, above_sma=True, new_high=False):
    from api.top50 import labels
    return {"close": 100 * (1 - drawdown), "high_52w": 100.0, "high_date": "2026-03-02", "drawdown": drawdown,
            "sma20": 1.0 if above_sma else 1e6, "above_sma20": above_sma, "new_high_recent": new_high,
            "last_date": "2026-11-12"}


@pytest.mark.parametrize("facts,ev,peer,broke,expect", [
    (_facts(0.10), 20, 25, None, "hold"),
    (_facts(0.27), 20, 25, None, "buy"),
    (_facts(0.35), 20, 25, None, "strong_buy"),
    (_facts(0.35, above_sma=False), 20, 25, None, "buy"),   # still falling
    (_facts(0.35), 30, 25, None, "buy"),                    # not cheap vs theme
    (_facts(0.50), 20, 25, None, "avoid"),
    (_facts(0.00, new_high=True), 20, 25, None, "sell"),
    (_facts(0.35), 20, 25, "free cash flow negative in FY2026", "strong_sell"),
])
def test_label_rules(facts, ev, peer, broke, expect):
    from api.top50 import labels
    label, reason = labels.label_for(facts, ev_ebitda=ev, peer_ev_ebitda=peer, broke=broke)
    assert label == expect and reason


def test_price_facts_from_bars():
    from api.top50 import labels
    closes = [100.0] * 200 + [130.0] + [100.0] * 59        # high 130 about 3 months ago, now 100
    p = labels.price_facts(_bars(closes))
    assert p["high_52w"] == 130 and p["drawdown"] == pytest.approx(1 - 100 / 130)
    assert not p["new_high_recent"]
    p2 = labels.price_facts(_bars([100.0] * 258 + [140.0, 141.0]))
    assert p2["new_high_recent"] and p2["drawdown"] == 0


def test_labels_run_for_members_and_broken_exits(fake_market, monkeypatch):
    from api.top50 import labels
    service.run(trigger="manual", now=NOW, use_ai=False)
    fake_market["fh"]["BBB"] = make_fh(fcf=(0.2, 0.1, 0.05, -0.01))
    _expire_finnhub_cache()
    service.run(trigger="manual", now=NOW, use_ai=False)   # BBB exits on a failed filter
    flat = [100.0] * 260
    falling = [100.0] * 200 + [70.0] * 60                  # 30% off, flat for 3 months
    monkeypatch.setattr(labels, "download_bars", lambda syms: {s: _bars(falling if s == "CCC" else flat) for s in syms})
    out = labels.run()
    assert out["status"] == "ok"
    got = {r["symbol"]: r["label"] for r in labels.latest()["rows"]}
    assert got["BBB"] == "strong_sell"
    assert got["CCC"] in ("buy", "strong_buy")
    assert got["AAA"] == "sell"   # flat at the high counts as a new 52-week high


def test_labels_due_after_close():
    from datetime import datetime as dt, time as t
    from api.top50 import labels
    et = service.ET
    assert not labels.due(dt(2026, 11, 12, 16, 0, tzinfo=et), t(16, 0), None)
    assert labels.due(dt(2026, 11, 12, 16, 31, tzinfo=et), t(16, 0), "2026-11-11")
    assert not labels.due(dt(2026, 11, 12, 16, 31, tzinfo=et), t(16, 0), "2026-11-12")
    assert labels.due(dt(2026, 11, 27, 13, 31, tzinfo=et), t(13, 0), "2026-11-26")  # early close
    assert not labels.due(dt(2026, 11, 26, 18, 0, tzinfo=et), None, None)           # holiday


def test_latest_list_carries_52w_labels(fake_market, monkeypatch):
    from api.top50 import labels
    service.run(trigger="manual", now=NOW, use_ai=False)
    monkeypatch.setattr(labels, "download_bars", lambda syms: {s: _bars([100.0] * 200 + [70.0] * 60) for s in syms})
    labels.run()
    app = FastAPI()
    app.include_router(router.router)
    latest = TestClient(app).get("/top50/latest").json()
    assert all(r["label52"]["label"] in labels.LABELS for r in latest["rows"])
    assert latest["labels"]["label_date"] == "2026-11-12" and latest["labels"]["rules"]["buy"] == 0.25


def test_top50_pick_defaults_to_sonnet(monkeypatch):
    from api.top50 import ai_pick
    monkeypatch.delenv("TOP50_AI_MODEL", raising=False)
    assert ai_pick.model() == "claude-sonnet-5-5"
