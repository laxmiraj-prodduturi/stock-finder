"""
Company quality and value, alone and with momentum: hold the 30 best-scoring S&P 500 stocks,
equal amounts, re-picked monthly.

    python -m research.quality_value_backtest

Scores are percentiles among that month's index members, from filings public at the time:
  quality   operating income / assets, operating cash flow / assets,
            cash flow minus net income / assets (earnings backed by cash), revenue growth
  value     earnings yield and free-cash-flow yield on the company's market value
  momentum  12-month return skipping the last month
A combined score is the plain average of its parts. Trading, costs, universe and prices as in
research.momentum_backtest.

Variants and the pass bar were written down before the first run:
  quality | value | quality+value | quality+momentum | quality+value+momentum
  PASS = beats SPY after costs in both 2017-21 and 2022-26, worst drop no more than 5 points
         deeper than SPY's, and DSR >= 0.95 on weekly returns in excess of SPY, counting every
         variant tried so far (holding rules, momentum and these).
"""
from __future__ import annotations

import logging
import statistics

import numpy as np
import pandas as pd

from research import backtest_core as core
from research import fundamentals, history
from research import holding_rules_backtest as hold
from research import momentum_backtest as mom

STRATEGY = "quality_value"
TOP = 30
MIN_VALUE = 1e9          # an index member "worth" less than this means a bad share count
VARIANTS = {"quality": ("quality",), "value": ("value",), "quality + value": ("quality", "value"),
            "quality + momentum": ("quality", "momentum"),
            "quality + value + momentum": ("quality", "value", "momentum")}


def company_metrics(facts: dict, day: str) -> dict:
    """The raw numbers for one company as known before `day` (absent ones are left out)."""
    get = lambda field: fundamentals.known_at(facts.get(field) or [], day)  # noqa: E731
    out: dict = {}
    assets = get("assets")
    revenue, operating, income, cash, capex = (get(f) for f in ("revenue", "operating_income", "net_income",
                                                                 "cash_flow", "capex"))
    if assets and assets[0][1] > 0:
        total = assets[0][1]
        if operating:
            out["operating_return"] = operating[0][1] / total
        if cash:
            out["cash_return"] = cash[0][1] / total
        if cash and income and cash[0][0] == income[0][0]:
            out["cash_backing"] = (cash[0][1] - income[0][1]) / total
    if len(revenue) > 1 and revenue[1][1] > 0:
        out["growth"] = revenue[0][1] / revenue[1][1] - 1
    if income:
        out["net_income"] = income[0][1]
    if cash and capex and cash[0][0] == capex[0][0]:
        out["free_cash"] = cash[0][1] - capex[0][1]
    shares = get("cover_shares")
    if shares:
        out["shares"], out["shares_date"] = shares[0][1], shares[0][0]
    else:
        shares = get("average_shares")
        if shares:
            out["shares"], out["shares_date"] = shares[0][1], shares[0][0]
    return out


def scores(p: dict) -> dict:
    """{'quality'|'value'|'momentum': days x names percentile array}, filled on month-end rows."""
    days, names = p["days"], p["names"]
    ciks = fundamentals.monthly_ciks()
    facts = fundamentals.companies(c for m, table in ciks.items() if m >= "2016-12" for c in table.values())
    raw = fundamentals.raw_closes(names, hold.DATA_START, hold.END).reindex(index=days, columns=names).ffill()
    close = pd.DataFrame(p["close"], index=days, columns=names)
    unsplit = (raw / close).to_numpy()          # turns an adjusted price into the price of that day
    out = {k: np.full((len(days), len(names)), np.nan) for k in ("quality", "value", "momentum")}
    have = members = 0
    month_end = [i for i in range(len(days) - 1)
                 if days[i].month != days[i + 1].month and days[i] >= pd.Timestamp("2016-12-01")]
    for i in month_end:
        month = f"{days[i]:%Y-%m}"
        table, seen, rows = ciks.get(month, {}), set(), {}
        for c, sym in enumerate(names):
            if not p["entries"]["any"][i, c]:
                continue
            members += 1
            cik = table.get(sym)
            if not cik or cik in seen or cik not in facts:     # one share class per company
                continue
            m = company_metrics(facts[cik], days[i + 1].date().isoformat())
            if "shares" not in m or "net_income" not in m:
                continue
            j = max(0, int(days.searchsorted(pd.Timestamp(m["shares_date"]), side="right")) - 1)
            worth = m["shares"] * unsplit[j, c] * p["close"][i, c]
            if not worth >= MIN_VALUE:
                continue
            m["earnings_yield"] = m["net_income"] / worth
            if "free_cash" in m:
                m["cash_yield"] = m["free_cash"] / worth
            rows[c] = m
            seen.add(cik)
        have += len(rows)
        if not rows:
            continue
        table_ = pd.DataFrame.from_dict(rows, orient="index")
        for key, cols in (("quality", ["operating_return", "cash_return", "cash_backing", "growth"]),
                          ("value", ["earnings_yield", "cash_yield"])):
            out[key][i, table_.index] = table_.reindex(columns=cols).rank(pct=True).mean(axis=1).to_numpy()
        ret = pd.Series(p["momentum"][i, table_.index], index=table_.index)
        out["momentum"][i, table_.index] = ret.rank(pct=True).to_numpy()
    p["fundamentals_coverage"] = round(have / members * 100, 1) if members else None
    return out


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("research.fundamentals").setLevel(logging.INFO)
    from dotenv import load_dotenv
    load_dotenv()
    p, costs = hold.panel(), core.Costs()
    parts = scores(p)
    spy = p["bench"]["SPY"][str(hold.START):].dropna()
    spy_row, spy_weekly = hold.row(spy), np.array(hold.weekly(spy))
    results, trials, excess, latest = {}, [], {}, {}
    for name, keys in VARIANTS.items():
        score = sum(parts[k] for k in keys) / len(keys)          # NaN unless every part is known
        q = {**p, "momentum": score, "entries": {**p["entries"], "any": ~np.isnan(score)}}
        # the month-end row is the one simulate() reads on the next month's first day
        values, turnover = mom.simulate(q, n=TOP, market_filter=False, costs=costs)
        excess[name] = list(np.array(hold.weekly(values)) - spy_weekly)
        results[name] = {**hold.row(values), "turnover_pct": round(turnover * 100)}
        trials.append({"params": {"score": list(keys), "n": TOP}, "window": "2017..2026",
                       "sharpe": core.sharpe(excess[name]), "periods": len(excess[name])})
        last = max(i for i in range(len(score)) if not np.isnan(score[i]).all())
        order = [c for c in np.argsort(-score[last]) if not np.isnan(score[last, c])]
        latest[name] = [p["names"][c] for c in order[:TOP]]
    core.log_trials(STRATEGY, trials)
    n_trials = sum(core.distinct_trials(s) for s in (STRATEGY, mom.STRATEGY, hold.STRATEGY))
    variance = statistics.pvariance([t["sharpe"] for t in trials])
    for name, r in results.items():
        r["dsr_vs_spy"] = core.dsr(excess[name], n_trials, variance)
        r["passes"] = bool(r["cagr_2017_21"] > spy_row["cagr_2017_21"] and r["cagr_2022_26"] > spy_row["cagr_2022_26"]
                           and r["max_dd"] >= spy_row["max_dd"] - 5 and (r["dsr_vs_spy"] or 0) >= 0.95)
    results["hold SPY"] = spy_row
    path = core.save_report({"strategy": STRATEGY, "title": "Quality and value", "created": core.stamp(),
                             "period": {"start": str(hold.START), "end": str(hold.END)},
                             "costs": core.asdict_costs(costs),
                             "data": {"price_coverage": p["coverage"], "fundamentals_coverage_pct": p["fundamentals_coverage"]},
                             "results": results, "latest_picks": latest})
    print(pd.DataFrame(results).T.to_string())
    print("fundamentals coverage % of member-months:", p["fundamentals_coverage"])
    for name, picks in latest.items():
        print(f"latest {name}: {' '.join(picks[:15])}")
    print("report:", path, "| price coverage %:", history and p["coverage"]["pct"])


if __name__ == "__main__":
    main()
