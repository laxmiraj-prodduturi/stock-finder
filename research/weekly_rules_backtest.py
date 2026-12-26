"""
Backtest of the Weekly Picks RULES (no model): the numbers-only ranking plus the live trade plan.

    python -m research.weekly_rules_backtest            # full run, report saved + uploaded
    python -m research.weekly_rules_backtest --no-upload

Each week, as of the previous Friday's close, using the app's own live code:
  universe   S&P 500 members as of that month (research.history), with a year of prices
  facts      api.weekly.dossier.technicals / exclusion / tech_score   (same as the live run)
  selection  best by numbers score, at most 2 per GICS sector (api.weekly.research.validate_rank)
  stand-down VIX close >= 30 → no trades that week (Cboe VIX)
  plan       api.weekly.plan.levels / shares (entry limit, stop, target; 1% risk, 20% cap)
  trades     api.weekly.scorecard.simulate on the week's daily bars (buy by Tuesday, stop/target,
             Friday close), then trading costs (backtest_core.Costs) on every fill
Benchmarks: SPY held through the same weeks, and random picks from the same eligible stocks with
the same plan (does the ranking beat chance?).

Validation: the live settings are tested over 2017–2026 as written beforehand (one variant), and a
walk-forward test tunes the plan on 3 years and tests on the next unseen year, 2020–2026, over a
72-variant grid; the DSR deflates the result for every variant in research/trials.jsonl.

Not testable with free data: the live candidate pool (the Top 50, which needs fundamentals as
known at the time), the earnings-week exclusion, and the AI review and ranking (tested forward).
"""
from __future__ import annotations

import argparse
import itertools
import logging
import pickle
import random
import statistics
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from research import backtest_core as core
from research import history

logger = logging.getLogger(__name__)
STRATEGY = "weekly_rules"
START, END = date(2017, 1, 1), date(2026, 11, 20)
LIVE = {"entry_atr": 0.10, "stop_atr": 1.5, "target_r": 1.5, "max_picks": 5}
GRID = [dict(zip(("stop_atr", "target_r", "entry_atr", "max_picks"), v)) for v in
        itertools.product([1.0, 1.5, 2.0], [1.0, 1.5, 2.0, 3.0], [0.0, 0.1, 0.25], [3, 5])]
SIZING = {"risk_pct": 1.0, "max_position_pct": 20.0}
TOP_K = 12          # candidates kept per week (max_picks is at most 5, plus room for the sector cap)
RANDOM_SEEDS = 20


# ── weeks and facts ──────────────────────────────────────────────────────────

def trading_weeks(spy: pd.DataFrame, start: date, end: date) -> List[dict]:
    """[{'week_of', 'asof', 'days': [Timestamp...]}] from SPY's trading days."""
    days = [d for d in spy.index if pd.Timestamp(start) <= d <= pd.Timestamp(end)]
    weeks: Dict[tuple, list] = {}
    for d in days:
        weeks.setdefault(tuple(d.isocalendar()[:2]), []).append(d)
    all_days = list(spy.index)
    out = []
    for key in sorted(weeks):
        wd = weeks[key]
        i = all_days.index(wd[0])
        if i == 0:
            continue
        monday = (wd[0] - pd.Timedelta(days=wd[0].weekday())).date()
        out.append({"week_of": monday.isoformat(), "asof": all_days[i - 1], "days": wd})
    return out


def week_facts(weeks: List[dict], monthly: dict, bars: Dict[str, pd.DataFrame], spy: pd.DataFrame,
               vix: pd.Series) -> List[dict]:
    """Per week: eligible stocks ranked by the live numbers score (top TOP_K kept) and the full eligible pool."""
    from api.weekly import dossier
    idx = {s: df.index for s, df in bars.items()}
    out = []
    for n, w in enumerate(weeks):
        asof = w["asof"]
        members = monthly.get(f"{asof:%Y-%m}", {})
        spy_t = dossier.technicals(spy.loc[:asof].tail(300))
        rows = []
        for sym, sector in members.items():
            df = bars.get(sym)
            if df is None:
                continue
            pos = idx[sym].searchsorted(asof, side="right")
            if pos < 260 or idx[sym][pos - 1] != asof:
                continue   # not enough history, or no bar that day (halted / delisted)
            sub = df.iloc[max(0, pos - 300):pos]
            t = dossier.technicals(sub)
            if dossier.exclusion(t, None):
                continue
            rows.append({"symbol": sym, "theme": sector or sym, "tech_score": dossier.tech_score(t, spy_t),
                         "close": t["close"], "atr14": t["atr14"]})
        rows.sort(key=lambda r: -r["tech_score"])
        v = vix.loc[:asof]
        out.append({**w, "vix": float(v.iloc[-1]) if len(v) else None, "eligible": len(rows), "top": rows[:TOP_K],
                    "pool": [{k: r[k] for k in ("symbol", "theme", "close", "atr14")} for r in rows]})
        if n % 50 == 0:
            logger.info("facts: week %d/%d (%s), %d eligible", n + 1, len(weeks), w["week_of"], len(rows))
    return out


def week_bars(bars: Dict[str, pd.DataFrame], sym: str, days: list) -> List[dict]:
    df = bars.get(sym)
    if df is None:
        return []
    sub = df[(df.index >= days[0]) & (df.index <= days[-1])]
    return [{"date": d.date().isoformat(), "open": float(r.Open), "high": float(r.High), "low": float(r.Low),
             "close": float(r.Close)} for d, r in sub.iterrows()]


# ── simulation ───────────────────────────────────────────────────────────────

def select(top: List[dict], n: int) -> List[dict]:
    from api.weekly import research
    ranked = research.validate_rank({"picks": [{"symbol": c["symbol"], "why": ""} for c in top]}, top, n)
    by = {c["symbol"]: c for c in top}
    return [by[p["symbol"]] for p in ranked["picks"]]


def run(facts: List[dict], bars: Dict[str, pd.DataFrame], params: dict, costs: core.Costs,
        chooser=None, stand_down_vix: float = 30.0, keep_trades: bool = False) -> dict:
    """Weekly portfolio returns {'week_of': r} (and trades) for one parameter set."""
    from api.weekly import plan, scorecard
    p = {**SIZING, **params}
    equity, returns, trades = 25000.0, {}, []
    for w in facts:
        if w["vix"] is not None and w["vix"] >= stand_down_vix:
            returns[w["week_of"]] = 0.0
            continue
        picks = chooser(w, params["max_picks"]) if chooser else select(w["top"], params["max_picks"])
        days = w["days"]
        deadline = days[min(1, len(days) - 1)].date().isoformat()
        last = days[-1].date().isoformat()
        cash, pnl = equity, 0.0
        for c in picks:
            lv = plan.levels(c["close"], c["atr14"], p)
            if not lv:
                continue
            shares = plan.shares(lv["entry_limit"], lv["stop"], equity, cash, p)
            if shares < 1:
                continue
            res = scorecard.simulate({"symbol": c["symbol"], **lv}, week_bars(bars, c["symbol"], days), deadline, last)
            if not res["filled"]:
                if keep_trades:
                    trades.append({"week_of": w["week_of"], "symbol": c["symbol"], "filled": False})
                continue
            fill, exit_ = costs.buy(res["fill"]), costs.sell(res["exit"])
            cash -= shares * fill
            gain = shares * (exit_ - fill) - 2 * shares * costs.commission_per_share
            pnl += gain
            if keep_trades:
                trades.append({"week_of": w["week_of"], "symbol": c["symbol"], "filled": True, "reason": res["reason"],
                               "ret_pct": round((exit_ / fill - 1) * 100, 3),
                               "r": round((exit_ - fill) / (res["fill"] - lv["stop"]), 3) if res["fill"] > lv["stop"] else None})
        r = pnl / equity
        returns[w["week_of"]] = r
        equity *= 1 + r
    return {"returns": returns, "trades": trades}


def spy_returns(facts: List[dict], spy: pd.DataFrame) -> Dict[str, float]:
    out = {}
    for w in facts:
        a = float(spy.loc[w["asof"], "Close"])
        b = float(spy.loc[w["days"][-1], "Close"])
        out[w["week_of"]] = b / a - 1
    return out


def random_chooser(seed: int):
    rng = random.Random(seed)

    def choose(w, n):
        pool = list(w["pool"])
        rng.shuffle(pool)
        picked, themes = [], {}
        for c in pool:
            if themes.get(c["theme"], 0) >= 2:
                continue
            themes[c["theme"]] = themes.get(c["theme"], 0) + 1
            picked.append(c)
            if len(picked) >= n:
                break
        return picked
    return choose


def trade_stats(trades: List[dict]) -> dict:
    filled = [t for t in trades if t["filled"]]
    rs = [t["r"] for t in filled if t.get("r") is not None]
    reasons: Dict[str, int] = {}
    for t in filled:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    return {"picks": len(trades), "filled": len(filled), "fill_rate_pct": round(len(filled) / len(trades) * 100, 1) if trades else None,
            "win_rate_pct": round(sum(1 for t in filled if t["ret_pct"] > 0) / len(filled) * 100, 1) if filled else None,
            "avg_r": round(statistics.fmean(rs), 3) if rs else None,
            "avg_trade_pct": round(statistics.fmean(t["ret_pct"] for t in filled), 3) if filled else None,
            "exits": reasons}


def _subset(returns: Dict[str, float], start: str, end: str) -> List[float]:
    return [r for d, r in sorted(returns.items()) if start <= d <= end]


# ── the study ────────────────────────────────────────────────────────────────

def study(upload: bool = True) -> dict:
    costs = core.Costs()
    monthly = history.sp500_monthly(date(2016, 1, 1), END)
    syms = sorted({s for m in monthly.values() for s in m} | {"SPY"})
    bars = history.daily_bars(syms, date(2015, 1, 2), END)
    spy, vix = bars.pop("SPY"), history.vix()
    weeks = trading_weeks(spy, START, END)

    cache = history.CACHE / f"weekly_facts_{END.isoformat()}.pkl"
    if cache.exists():
        facts = pickle.loads(cache.read_bytes())
    else:
        facts = week_facts(weeks, monthly, bars, spy, vix)
        cache.write_bytes(pickle.dumps(facts))
    spy_r = spy_returns(facts, spy)

    # 1. live settings, as written before this test (one variant)
    live = run(facts, bars, LIVE, costs, keep_trades=True)
    live_r = list(dict(sorted(live["returns"].items())).values())
    core.log_trials(STRATEGY, [{"params": LIVE, "window": f"{START.year}..{END.year}", "sharpe": core.sharpe(live_r),
                                "periods": len(live_r), "kind": "live settings"}])

    # 2. random picks, same pool and plan
    rand = []
    for seed in range(RANDOM_SEEDS):
        rr = list(dict(sorted(run(facts, bars, LIVE, costs, chooser=random_chooser(seed))["returns"].items())).values())
        rand.append(core.metrics(rr))
    rand_sharpes = sorted(m["sharpe"] for m in rand)
    rand_cagrs = sorted(m["cagr_pct"] for m in rand if m.get("cagr_pct") is not None)

    # 3. walk-forward: tune on 3 years, test on the next one
    full = {}
    for g in GRID:
        rr = run(facts, bars, g, costs)["returns"]
        full[json_key(g)] = rr
    trial_rows = []
    oos: Dict[str, float] = {}
    chosen = []
    for test_year in range(2020, END.year + 1):
        tr_start, tr_end = f"{test_year - 3}-01-01", f"{test_year - 1}-12-31"
        scored = []
        for g in GRID:
            s = core.sharpe(_subset(full[json_key(g)], tr_start, tr_end))
            scored.append((s, g))
            trial_rows.append({"params": g, "window": f"{test_year - 3}..{test_year - 1}", "sharpe": s, "kind": "walk-forward train"})
        best_s, best = max(scored, key=lambda x: x[0])
        test = {d: r for d, r in full[json_key(best)].items() if d.startswith(str(test_year))}
        oos.update(test)
        chosen.append({"test_year": test_year, "params": best, "train_sharpe_ann": round(best_s * 52 ** 0.5, 3),
                       "test_return_pct": core.yearly(test).get(str(test_year))})
    core.log_trials(STRATEGY, trial_rows)
    n_trials = core.distinct_trials(STRATEGY)
    sr_var = statistics.pvariance([core.sharpe(list(dict(sorted(v.items())).values())) for v in full.values()])
    oos_r = list(dict(sorted(oos.items())).values())
    spy_oos = [spy_r[d] for d in sorted(oos)]

    live_m, oos_m = core.metrics(live_r), core.metrics(oos_r)
    spy_m_full = core.metrics(list(dict(sorted(spy_r.items())).values()))
    spy_m_oos = core.metrics(spy_oos)
    oos_dsr = core.dsr(oos_r, n_trials, sr_var)
    p90 = rand_sharpes[int(0.9 * (len(rand_sharpes) - 1))] if rand_sharpes else None

    checks = [
        {"test": "Walk-forward Sharpe beats SPY over the same weeks", "pass": oos_m["sharpe"] > spy_m_oos["sharpe"],
         "detail": f"{oos_m['sharpe']} vs SPY {spy_m_oos['sharpe']}"},
        {"test": "Deflated Sharpe ratio ≥ 0.95 (not explained by trying many variants)", "pass": (oos_dsr or 0) >= 0.95,
         "detail": f"DSR {oos_dsr} with {n_trials} variants tried"},
        {"test": "Live settings beat 90% of random picks (the ranking adds something)", "pass": p90 is not None and live_m["sharpe"] > p90,
         "detail": f"Sharpe {live_m['sharpe']} vs random 90th percentile {p90}"},
        {"test": "Live settings beat SPY over 2017–2026", "pass": live_m["sharpe"] > spy_m_full["sharpe"],
         "detail": f"Sharpe {live_m['sharpe']} vs SPY {spy_m_full['sharpe']}"},
    ]
    verdict = "pass" if all(c["pass"] for c in checks) else "not proven"
    cov = history.coverage({m: v for m, v in monthly.items() if m >= f"{START:%Y-%m}"}, {**bars, "SPY": spy})
    report = {
        "strategy": STRATEGY, "title": "Weekly Picks rules (numbers-only ranking + trade plan)", "created": core.stamp(),
        "period": {"start": START.isoformat(), "end": END.isoformat(), "weeks": len(facts),
                   "stand_down_weeks": sum(1 for w in facts if w["vix"] is not None and w["vix"] >= 30)},
        "data": {"prices": "Alpaca market data (official, split/dividend adjusted, includes delisted companies)",
                 "universe": "S&P 500 membership as of each month (Wikipedia revision history)",
                 "vix": "Cboe daily VIX history", "coverage": cov,
                 "avg_eligible_per_week": round(statistics.fmean(w["eligible"] for w in facts), 1)},
        "costs": core.asdict_costs(costs), "live_params": LIVE, "sizing": SIZING,
        "results": {
            "live": {"metrics": live_m, "trades": trade_stats(live["trades"]), "yearly": core.yearly(live["returns"]),
                     "curve": core.curve(live["returns"])},
            "spy": {"metrics": spy_m_full, "yearly": core.yearly(spy_r), "curve": core.curve(spy_r)},
            "random": {"seeds": RANDOM_SEEDS, "sharpe_median": statistics.median(rand_sharpes) if rand_sharpes else None,
                       "sharpe_p90": p90, "cagr_median": statistics.median(rand_cagrs) if rand_cagrs else None},
            "walk_forward": {"metrics": oos_m, "spy_metrics": spy_m_oos, "chosen": chosen, "dsr": oos_dsr,
                             "n_trials": n_trials, "yearly": core.yearly(oos), "curve": core.curve(oos)},
        },
        "checks": checks, "verdict": verdict,
        "caveats": [
            "Candidate pool is the whole S&P 500, not the live Top 50 (fundamentals as known at the time aren't in free data).",
            "No earnings-week exclusion (historical earnings dates aren't in free data).",
            "The AI review and ranking can't be backtested fairly (the models have seen these years); they are tested forward only.",
            "Membership is monthly: a mid-month index change shows from the next month.",
            "Fills from daily bars: when one day touches both stop and target, the stop is assumed first.",
            f"Price coverage of point-in-time members: {cov['pct']}%.",
        ],
    }
    path = core.save_report(report)
    logger.info("report saved: %s", path)
    if upload:
        logger.info("upload: %s", core.upload_report(report))
    return report


def json_key(params: dict) -> str:
    import json
    return json.dumps(params, sort_keys=True)


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-upload", action="store_true")
    a = ap.parse_args()
    rep = study(upload=not a.no_upload)
    print(f"\n{rep['title']}: {rep['verdict'].upper()}")
    for c in rep["checks"]:
        print(f"  {'PASS' if c['pass'] else 'FAIL'}  {c['test']}: {c['detail']}")
    lm, sm = rep["results"]["live"]["metrics"], rep["results"]["spy"]["metrics"]
    print(f"  live settings: CAGR {lm['cagr_pct']}%, Sharpe {lm['sharpe']}, max DD {lm['max_drawdown_pct']}%  |  "
          f"SPY: CAGR {sm['cagr_pct']}%, Sharpe {sm['sharpe']}, max DD {sm['max_drawdown_pct']}%")
