"""
Do five factor scores pick winners among the 100 most valuable S&P 500 companies over three months?

    python -m research.scores_backtest

At each month end the 100 largest members are scored as percentiles among themselves, using only
prices and filings public then:
  momentum  12-month return skipping the last month
  trend     price against its 200-day average
  value     earnings yield and free-cash-flow yield
  quality   operating income / assets, operating cash flow / assets, cash backing of earnings
  growth    revenue growth
The overall score is the plain average. BUY = the 10 best, SELL = the 10 worst. Each list is bought
at the next open and measured 63 trading days later (no costs on these windows; the monthly
portfolio of the 10 best is also shown, with costs).

Written before the first run. PASS = in both 2017-21 and 2022-26 the BUY list's average 3-month
return beats SPY's and the SELL list's, and over the whole period BUY minus SELL has t >= 2
(overlapping months counted as a third as many). Single factors are diagnostics, not candidates.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from research import backtest_core as core
from research import fundamentals
from research import holding_rules_backtest as hold
from research import largest_backtest as largest
from research import momentum_backtest as mom
from research import quality_value_backtest as qv

STRATEGY = "scores"
UNIVERSE, PICKS, HORIZON = 100, 10, 63
FACTORS = ("momentum", "trend", "value", "quality", "growth")
GROUPS = {"value": ["earnings_yield", "cash_yield"],
          "quality": ["operating_return", "cash_return", "cash_backing"], "growth": ["growth"]}


def scores(p: dict, worth: np.ndarray):
    """({factor|'all': days x names percentile}, month-end rows)."""
    days, names = p["days"], p["names"]
    ciks = fundamentals.monthly_ciks()
    facts = fundamentals.companies(c for m, t in ciks.items() if m >= "2016-12" for c in t.values())
    close = pd.DataFrame(p["close"], index=days, columns=names)
    trend = (close / close.rolling(200, min_periods=150).mean() - 1).to_numpy()
    out = {k: np.full((len(days), len(names)), np.nan) for k in (*FACTORS, "all")}
    rows = []
    for i in range(len(days) - 1):
        if days[i].month == days[i + 1].month or days[i] < pd.Timestamp("2016-12-01"):
            continue
        top = [c for c in np.argsort(-np.nan_to_num(worth[i], nan=-1))[:UNIVERSE] if not np.isnan(worth[i, c])]
        table = ciks.get(f"{days[i]:%Y-%m}", {})
        metrics = {}
        for c in top:
            m = qv.company_metrics(facts[table[names[c]]], days[i + 1].date().isoformat())
            if "net_income" in m:
                m["earnings_yield"] = m["net_income"] / worth[i, c]
            if "free_cash" in m:
                m["cash_yield"] = m["free_cash"] / worth[i, c]
            metrics[c] = m
        frame = pd.DataFrame.from_dict(metrics, orient="index")
        ranks = {k: frame.reindex(columns=cols).rank(pct=True).mean(axis=1) for k, cols in GROUPS.items()}
        ranks["momentum"] = pd.Series(p["momentum"][i, top], index=top).rank(pct=True)
        ranks["trend"] = pd.Series(trend[i, top], index=top).rank(pct=True)
        ranks = pd.DataFrame(ranks)
        ranks["all"] = ranks[list(FACTORS)].mean(axis=1).where(ranks[list(FACTORS)].count(axis=1) >= 4)
        for k in out:
            out[k][i, ranks.index] = ranks[k].to_numpy()
        rows.append(i)
    return out, rows


def windows(p: dict, score: np.ndarray, rows: list) -> pd.DataFrame:
    """One row per month: average 3-month return of the BUY list, the SELL list, all, and SPY."""
    days, opens, closes = p["days"], p["open"], p["close"]
    spy = p["bench"]["SPY"]
    out = []
    for y in rows:
        i, j = y + 1, y + HORIZON
        if days[i] < pd.Timestamp(hold.START) or j >= len(days):
            continue
        names = [c for c in np.argsort(-np.nan_to_num(score[y], nan=-1))
                 if not np.isnan(score[y, c]) and not np.isnan(opens[i, c])]
        if len(names) < 2 * PICKS:
            print("skipped, too few scores:", days[y].date())
            continue
        ret = closes[j, names] / opens[i, names] - 1
        market = spy.iloc[j] / spy.iloc[y] - 1
        out.append({"date": days[i], "buy": ret[:PICKS].mean(), "sell": ret[-PICKS:].mean(), "all": ret.mean(),
                    "spy": market, "buy_hit": (ret[:PICKS] > market).mean(), "sell_hit": (ret[-PICKS:] < market).mean()})
    return pd.DataFrame(out).set_index("date")


def summary(w: pd.DataFrame) -> dict:
    spread = w["buy"] - w["sell"]
    out = {k: round(w[k].mean() * 100, 2) for k in ("buy", "sell", "all", "spy")}
    out.update({"t_spread": round(float(spread.mean() / spread.std() * np.sqrt(len(w) / 3)), 2),
                "months_buy_beat_spy": round((w["buy"] > w["spy"]).mean() * 100),
                "buy_picks_beat_spy": round(w["buy_hit"].mean() * 100),
                "sell_picks_lagged_spy": round(w["sell_hit"].mean() * 100), "months": len(w)})
    return out


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv()
    p, costs = hold.panel(), core.Costs()
    parts, rows = scores(p, largest.company_values(p))
    results, trials = {}, []
    for name in ("all", *FACTORS):
        w = windows(p, parts[name], rows)
        results[name] = {"2017..2026": summary(w), "2017-21": summary(w[:"2021"]), "2022-26": summary(w["2022":])}
        q = {**p, "momentum": parts[name], "entries": {**p["entries"], "any": ~np.isnan(parts[name])}}
        values, turnover = mom.simulate(q, n=PICKS, market_filter=False, costs=costs)
        results[name]["portfolio"] = {**hold.row(values), "turnover_pct": round(turnover * 100)}
        r = hold.weekly(values)
        trials.append({"params": {"score": name, "n": PICKS, "universe": UNIVERSE}, "window": "2017..2026",
                       "sharpe": core.sharpe(r), "periods": len(r)})
    core.log_trials(STRATEGY, trials)
    a = results["all"]
    passes = all(a[k]["buy"] > a[k]["spy"] and a[k]["buy"] > a[k]["sell"] for k in ("2017-21", "2022-26")) \
        and a["2017..2026"]["t_spread"] >= 2
    spy = hold.row(p["bench"]["SPY"][str(hold.START):].dropna())
    path = core.save_report({"strategy": STRATEGY, "title": "Three-month factor scores", "created": core.stamp(),
                             "period": {"start": str(hold.START), "end": str(hold.END)},
                             "costs": core.asdict_costs(costs), "passes": bool(passes),
                             "results": {**results, "hold SPY": spy}})
    for k in ("2017..2026", "2017-21", "2022-26"):
        print(f"\n== average 3-month return %, {k}")
        print(pd.DataFrame({n: r[k] for n, r in results.items()}).T.to_string())
    print("\n== 10 best, re-picked monthly, with costs")
    print(pd.DataFrame({**{n: r["portfolio"] for n, r in results.items()}, "hold SPY": spy}).T.to_string())
    print("\nPASS" if passes else "\nFAIL", "| report:", path)


if __name__ == "__main__":
    main()
