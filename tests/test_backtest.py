"""Backtest machinery: statistics and overfitting checks, the weekly rules simulation, report storage."""
import random

import numpy as np
import pandas as pd
import pytest

from research import backtest_core as core
from research import weekly_rules_backtest as wk


def test_sharpe_psr_and_deflation():
    rng = random.Random(1)
    good = [rng.gauss(0.004, 0.02) for _ in range(500)]
    noise = [rng.gauss(0.0, 0.02) for _ in range(500)]
    assert core.sharpe(good) > core.sharpe(noise)
    assert core.psr(good) > 0.95 and core.psr(noise) < 0.95
    # the same returns look less convincing the more variants were tried
    one, many = core.dsr(good, 1, 0.001), core.dsr(good, 500, 0.001)
    assert one == core.psr(good) and many < one
    assert core.expected_max_sharpe(1, 0.01) == 0.0 and core.expected_max_sharpe(100, 0.01) > 0


def test_metrics_drawdown_and_yearly():
    m = core.metrics([0.10, -0.50, 0.20])
    assert m["max_drawdown_pct"] == -50.0 and m["periods"] == 3
    assert core.yearly({"2020-01-06": 0.1, "2020-06-01": 0.1, "2021-01-04": -0.1}) == {"2020": 21.0, "2021": -10.0}
    assert core.curve({"2020-01-06": 0.1, "2020-01-13": 0.1})[-1] == ["2020-01-13", 1.21]


def test_costs_cut_both_sides():
    c = core.Costs(slippage_bps=5, half_spread_bps=2)
    assert c.buy(100) == pytest.approx(100.07) and c.sell(100) == pytest.approx(99.93)


def test_trial_log_counts_distinct_variants(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "TRIALS", tmp_path / "trials.jsonl")
    core.log_trials("s", [{"params": {"a": 1}, "sharpe": 0.1}, {"params": {"a": 2}, "sharpe": 0.2}])
    core.log_trials("s", [{"params": {"a": 1}, "sharpe": 0.3}])
    core.log_trials("other", [{"params": {"a": 9}, "sharpe": 0.3}])
    assert core.distinct_trials("s") == 2


def _bars(start="2019-12-02", n=60, drift=0.004):
    idx = pd.bdate_range(start, periods=n)
    c = 100 * np.cumprod(np.full(n, 1 + drift))
    return pd.DataFrame({"Open": c, "High": c * 1.012, "Low": c * 0.995, "Close": c, "Volume": 1e6}, index=idx)


def test_weeks_use_the_previous_close():
    spy = _bars()
    weeks = wk.trading_weeks(spy, pd.Timestamp("2019-12-09").date(), pd.Timestamp("2019-12-31").date())
    assert weeks[0]["week_of"] == "2019-12-09" and weeks[0]["asof"] == pd.Timestamp("2019-12-06")
    assert len(weeks[0]["days"]) == 5


def test_run_trades_with_costs_and_stands_down():
    bars = {"AAA": _bars()}
    spy = _bars()
    weeks = wk.trading_weeks(spy, pd.Timestamp("2019-12-09").date(), pd.Timestamp("2019-12-20").date())
    cand = {"symbol": "AAA", "theme": "Tech", "close": float(bars["AAA"].loc[weeks[0]["asof"], "Close"]), "atr14": 1.0, "tech_score": 50}
    facts = [{**weeks[0], "vix": 15.0, "top": [cand], "pool": [cand]},
             {**weeks[1], "vix": 35.0, "top": [cand], "pool": [cand]}]
    out = wk.run(facts, bars, {**wk.LIVE, "entry_atr": 0.5}, core.Costs(), keep_trades=True)
    assert out["returns"][weeks[1]["week_of"]] == 0.0              # VIX >= 30: cash
    t = out["trades"][0]
    assert t["filled"] and t["reason"] in ("target", "week_end") and t["ret_pct"] > 0
    no_cost = wk.run(facts, bars, {**wk.LIVE, "entry_atr": 0.5}, core.Costs(0, 0))
    assert no_cost["returns"][weeks[0]["week_of"]] > out["returns"][weeks[0]["week_of"]]   # costs reduce returns


def test_report_import_needs_the_token(monkeypatch):
    from fastapi.testclient import TestClient
    from api import backtest
    from api.main import app
    backtest.init()
    monkeypatch.setenv("WEEKLY_IMPORT_TOKEN", "t" * 32)
    c = TestClient(app)
    rep = {"strategy": "weekly_rules", "title": "T", "created": "2026-11-22T00:00:00+00:00", "verdict": "not proven",
           "results": {"live": {"metrics": {"sharpe": 0.4}}, "spy": {"metrics": {"sharpe": 0.8}}}, "checks": []}
    assert c.post("/backtest/import", json=rep).status_code == 401
    r = c.post("/backtest/import", json=rep, headers={"X-Weekly-Token": "t" * 32}).json()
    assert r["created"] is True
    assert c.post("/backtest/import", json=rep, headers={"X-Weekly-Token": "t" * 32}).json()["created"] is False
    lst = c.get("/backtest/reports").json()["reports"]
    assert lst[0]["verdict"] == "not proven" and lst[0]["live"]["sharpe"] == 0.4
    assert c.get(f"/backtest/reports/{lst[0]['id']}").json()["title"] == "T"
