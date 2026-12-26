"""
Ranked momentum: hold the N S&P 500 stocks with the best 12-month return (skipping the last
month), equal amounts, re-picked monthly.

    python -m research.momentum_backtest

Signals use the last close of the month; trades fill at the next day's open, with costs on the
amount traded. Universe and data as in research.holding_rules_backtest (point-in-time members,
delisted included, dividends included).

Variants and the pass bar were written down before the first run:
  top 20, top 30, and each with a market filter (all cash while SPY is below its 200-day average)
  PASS = beats SPY after costs in both 2017-21 and 2022-26, worst drop no more than 5 points
         deeper than SPY's, and DSR >= 0.95 on the weekly returns in excess of SPY, counting
         these variants and the holding-rule variants already tried.
"""
from __future__ import annotations

import logging
import statistics

import numpy as np
import pandas as pd

from research import backtest_core as core
from research import holding_rules_backtest as hold

STRATEGY = "momentum_rank"
VARIANTS = {f"top {n}{' + market filter' if f else ''}": {"n": n, "market_filter": f}
            for f in (False, True) for n in (20, 30)}


def simulate(p: dict, n: int, market_filter: bool, costs: core.Costs):
    """Daily account values from hold.START (start value 1.0) and the average yearly turnover."""
    days, opens, closes = p["days"], p["open"], p["close"]
    spy = p["bench"]["SPY"]
    bull = (spy > spy.rolling(200).mean()).to_numpy()
    score = np.where(p["entries"]["any"], p["momentum"], np.nan)
    first = int(np.searchsorted(days, pd.Timestamp(hold.START)))
    cash, shares, values, traded = 1.0, {}, [], 0.0
    for i in range(first, len(days)):
        for c in [c for c in shares if i > p["last_row"][c]]:      # delisted or acquired
            cash += costs.sell(shares.pop(c) * closes[i - 1, c])
        if i == first or days[i].month != days[i - 1].month:
            y = i - 1
            price = lambda c: closes[y, c] if np.isnan(opens[i, c]) else opens[i, c]  # noqa: E731
            value = cash + sum(q * price(c) for c, q in shares.items())
            target = {}
            if bull[y] or not market_filter:
                ranked = [c for c in np.argsort(-score[y]) if not np.isnan(score[y, c]) and not np.isnan(opens[i, c])]
                target = {c: value / n for c in ranked[:n]}
            turnover = 0.0
            for c in set(shares) | set(target):
                turnover += abs(target.get(c, 0.0) - shares.get(c, 0.0) * price(c))
            shares = {c: v / price(c) for c, v in target.items()}
            cash = value - sum(target.values()) - turnover * costs.per_side
            traded += turnover / value
        values.append(cash + sum(q * closes[i, c] for c, q in shares.items()))
    series = pd.Series(values, index=days[first:])
    return series, traded / 2 / ((series.index[-1] - series.index[0]).days / 365.25)


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    from dotenv import load_dotenv
    load_dotenv()
    p, costs = hold.panel(), core.Costs()
    spy = p["bench"]["SPY"][str(hold.START):].dropna()
    spy_row, spy_weekly = hold.row(spy), np.array(hold.weekly(spy))
    results, trials, excess = {}, [], {}
    for name, params in VARIANTS.items():
        values, turnover = simulate(p, costs=costs, **params)
        excess[name] = list(np.array(hold.weekly(values)) - spy_weekly)
        results[name] = {**hold.row(values), "turnover_pct": round(turnover * 100)}
        trials.append({"params": params, "window": "2017..2026", "sharpe": core.sharpe(excess[name]),
                       "periods": len(excess[name])})
    core.log_trials(STRATEGY, trials)
    n_trials = core.distinct_trials(STRATEGY) + core.distinct_trials(hold.STRATEGY)
    variance = statistics.pvariance([t["sharpe"] for t in trials])
    for name, r in results.items():
        r["dsr_vs_spy"] = core.dsr(excess[name], n_trials, variance)
        r["passes"] = bool(r["cagr_2017_21"] > spy_row["cagr_2017_21"] and r["cagr_2022_26"] > spy_row["cagr_2022_26"]
                           and r["max_dd"] >= spy_row["max_dd"] - 5 and (r["dsr_vs_spy"] or 0) >= 0.95)
    results["hold SPY"] = spy_row
    path = core.save_report({"strategy": STRATEGY, "title": "Ranked momentum", "created": core.stamp(),
                             "period": {"start": str(hold.START), "end": str(hold.END)},
                             "costs": core.asdict_costs(costs), "data": {"coverage": p["coverage"]},
                             "results": results})
    print(pd.DataFrame(results).T.to_string())
    print("report:", path)


if __name__ == "__main__":
    main()
