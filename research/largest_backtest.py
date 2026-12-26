"""
Hold the N largest S&P 500 companies, weighted by company value like the index, re-set each quarter.

    python -m research.largest_backtest

Company value = reported share count (public at the time) x price of the day. Universe, costs and
prices as in research.momentum_backtest. Variants written before the first run: top 10, 30 and 50
by value weight, and top 30 in equal amounts.
"""
from __future__ import annotations

import json
import time

import numpy as np
import pandas as pd
import requests

from research import backtest_core as core
from research import fundamentals
from research import holding_rules_backtest as hold
from research import quality_value_backtest as qv

STRATEGY = "largest"
VARIANTS = {"top 10": (10, True), "top 30": (30, True), "top 50": (50, True), "top 30, equal amounts": (30, False)}


def public_float(cik: str, session: requests.Session) -> list:
    """[[as_of, filed, value, 0]] of EntityPublicFloat (market value of publicly held shares). Companies
    with several share classes (Berkshire, Visa) report no total share count, but do report this."""
    path = fundamentals.SEC_DIR / "float" / f"{cik}.json"
    if path.exists():
        return json.loads(path.read_text())
    time.sleep(0.25)
    r = session.get(fundamentals.FACTS_URL.format(cik), timeout=60)
    r.raise_for_status()
    units = (((r.json().get("facts") or {}).get("dei") or {}).get("EntityPublicFloat") or {}).get("units") or {}
    rows = sorted([f["end"], f["filed"], f["val"], 0] for u in units.values() for f in u)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows))
    return rows


def company_values(p: dict) -> np.ndarray:
    """days x names company value, filled on month-end rows."""
    days, names = p["days"], p["names"]
    ciks = fundamentals.monthly_ciks()
    facts = fundamentals.companies(c for m, t in ciks.items() if m >= "2016-12" for c in t.values())
    raw = fundamentals.raw_closes(names, hold.DATA_START, hold.END).reindex(index=days, columns=names).ffill()
    unsplit = (raw / pd.DataFrame(p["close"], index=days, columns=names)).to_numpy()
    out = np.full((len(days), len(names)), np.nan)
    session = requests.Session()
    session.headers["User-Agent"] = "stock-finder-research (personal backtesting)"
    used_float = set()
    for i in range(len(days) - 1):
        if days[i].month == days[i + 1].month or days[i] < pd.Timestamp("2016-12-01"):
            continue
        table, seen = ciks.get(f"{days[i]:%Y-%m}", {}), set()
        for c, sym in enumerate(names):
            cik = table.get(sym)
            if not p["entries"]["any"][i, c] or not cik or cik in seen or cik not in facts:
                continue
            day = days[i + 1].date().isoformat()
            m = qv.company_metrics(facts[cik], day)
            worth = np.nan
            if "shares" in m:
                j = max(0, int(days.searchsorted(pd.Timestamp(m["shares_date"]), side="right")) - 1)
                worth = m["shares"] * unsplit[j, c] * p["close"][i, c]
            if not qv.MIN_VALUE <= worth < 1e13:
                known = fundamentals.known_at(public_float(cik, session), day, max_age_days=800)
                if known:
                    j = max(0, int(days.searchsorted(pd.Timestamp(known[0][0]), side="right")) - 1)
                    worth = known[0][1] * p["close"][i, c] / p["close"][j, c]
                    used_float.add(sym)
            if qv.MIN_VALUE <= worth < 1e13:
                out[i, c] = worth
                seen.add(cik)
    print("sized from public float:", len(used_float), "companies")
    return out


def simulate(p, worth, n, by_value, costs):
    days, opens, closes = p["days"], p["open"], p["close"]
    first = int(np.searchsorted(days, pd.Timestamp(hold.START)))
    cash, shares, values, traded = 1.0, {}, [], 0.0
    for i in range(first, len(days)):
        for c in [c for c in shares if i > p["last_row"][c]]:
            cash += costs.sell(shares.pop(c) * closes[i - 1, c])
        if i == first or (days[i].month != days[i - 1].month and days[i].month in (1, 4, 7, 10)):
            y = i - 1
            price = lambda c: closes[y, c] if np.isnan(opens[i, c]) else opens[i, c]  # noqa: E731
            value = cash + sum(q * price(c) for c, q in shares.items())
            top = [c for c in np.argsort(-np.nan_to_num(worth[y], nan=-1))
                   if not np.isnan(worth[y, c]) and not np.isnan(opens[i, c])][:n]
            weight = np.array([worth[y, c] if by_value else 1.0 for c in top])
            target = {c: value * w for c, w in zip(top, weight / weight.sum())}
            turnover = sum(abs(target.get(c, 0.0) - shares.get(c, 0.0) * price(c)) for c in set(shares) | set(target))
            shares = {c: v / price(c) for c, v in target.items()}
            cash = value - sum(target.values()) - turnover * costs.per_side
            traded += turnover / value
        values.append(cash + sum(q * closes[i, c] for c, q in shares.items()))
    series = pd.Series(values, index=days[first:])
    return series, traded / 2 / ((series.index[-1] - series.index[0]).days / 365.25)


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv()
    p, costs = hold.panel(), core.Costs()
    worth = company_values(p)
    spy = p["bench"]["SPY"][str(hold.START):].dropna()
    results, trials = {}, []
    for name, (n, by_value) in VARIANTS.items():
        values, turnover = simulate(p, worth, n, by_value, costs)
        results[name] = {**hold.row(values), "turnover_pct": round(turnover * 100)}
        r = hold.weekly(values)
        trials.append({"params": {"n": n, "by_value": by_value}, "window": "2017..2026",
                       "sharpe": core.sharpe(r), "periods": len(r)})
    core.log_trials(STRATEGY, trials)
    results["hold SPY"] = hold.row(spy)
    core.save_report({"strategy": STRATEGY, "title": "Largest companies", "created": core.stamp(),
                      "period": {"start": str(hold.START), "end": str(hold.END)},
                      "costs": core.asdict_costs(costs), "results": results})
    print(pd.DataFrame(results).T.to_string())
    last = max(i for i in range(len(worth)) if not np.isnan(worth[i]).all())
    top = sorted((c for c in range(len(p["names"])) if not np.isnan(worth[last, c])), key=lambda c: -worth[last, c])[:30]
    print("latest top 30:", " ".join(f"{p['names'][c]}:{worth[last, c] / 1e9:.0f}" for c in top))


if __name__ == "__main__":
    main()
