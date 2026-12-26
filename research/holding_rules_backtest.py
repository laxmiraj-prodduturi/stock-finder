"""
Backtest of the Trade Research holding rules (api/top50/labels.py + api/trade_research/rules.py).

    python -m research.holding_rules_backtest

Each day, signals come from the previous close and orders fill at the day's open, with costs:
  buy    at most one new stock a day that is 25–45% below its 52-week high; "strong buys"
         (30–45% and above the 20-day average) come first
  sell   the whole position, by the variant's exit rule
  cash   from a sale is spendable the next day

Universe: S&P 500 members as of each month, including later delisted ones (research.history).
NOT testable: the live universe is the Top 50 (fundamentals + a Claude review) and its score
picks among candidates; neither exists point-in-time for free. The score is replaced by a random
choice and every variant is run with SEEDS seeds, so results show the price rules, not the list.

The variants were written down before the first run. The three ENTRY_VARIANTS were added after
seeing that every exit/sizing variant trailed SPY, to ask whether the entry rule is the cause. Dividends are included (adjusted bars);
idle cash earns nothing.
"""
from __future__ import annotations

import logging
import statistics
from datetime import date
from typing import Dict, List

import numpy as np
import pandas as pd

from research import backtest_core as core
from research import history

logger = logging.getLogger(__name__)
STRATEGY = "holding_rules"
DATA_START, START, END = date(2016, 1, 1), date(2017, 1, 1), date(2026, 11, 20)
SEEDS = 30
CASH = 25_000.0

#   sizing  cash10 = 10% of settled cash (live)   slot5 = 5% of account value
#   exit    new_high (live) | never | trail25 (25% below the best close since buying) | year (252 sessions)
VARIANTS = {
    "live rules": {"sizing": "cash10", "exit": "new_high"},
    "equal 5% sizing": {"sizing": "slot5", "exit": "new_high"},
    "5%, never sell": {"sizing": "slot5", "exit": "never"},
    "5%, 25% trailing stop": {"sizing": "slot5", "exit": "trail25"},
    "5%, hold one year": {"sizing": "slot5", "exit": "year"},
}
# Round 2: which stocks to buy (all: 5% sizing, hold one year)
#   entry   any (random member: the control) | momentum (best tenth by 12-month return, skipping
#           the last month) | dip_uptrend (the live 25–45% drop, only while above the 200-day average)
ENTRY_VARIANTS = {
    "entry: any stock (control)": {"sizing": "slot5", "exit": "year", "entry": "any"},
    "entry: momentum": {"sizing": "slot5", "exit": "year", "entry": "momentum"},
    "entry: dip in uptrend": {"sizing": "slot5", "exit": "year", "entry": "dip_uptrend"},
}
VARIANTS.update(ENTRY_VARIANTS)


def panel():
    monthly = history.sp500_monthly(start=DATA_START, end=END)
    symbols = sorted({s for m in monthly.values() for s in m})
    bars = history.daily_bars(symbols + ["SPY", "RSP"], DATA_START, END)
    days = bars["SPY"].index
    names = sorted(s for s in symbols if s in bars)

    def frame(col):
        return pd.DataFrame({s: bars[s][col] for s in names}).reindex(days)

    open_, high, close = frame("Open"), frame("High"), frame("Close")
    top = high.rolling(252, min_periods=200).max()
    drawdown = 1 - close / top
    above = close > close.rolling(20).mean()
    new_high = (high >= high.shift(1).rolling(252, min_periods=200).max()).rolling(5, min_periods=1).max() > 0
    member = pd.DataFrame(False, index=days, columns=names)
    for month, members in monthly.items():
        rows = days.strftime("%Y-%m") == month
        member.loc[rows, [s for s in members if s in member.columns]] = True
    buy = member & (drawdown >= 0.25) & (drawdown <= 0.45)
    strong = buy & (drawdown >= 0.30) & above
    momentum = (close.shift(21) / close.shift(252) - 1).where(member)
    entries = {"any": member & close.notna(), "momentum": momentum.rank(axis=1, pct=True) >= 0.9,
               "dip_uptrend": buy & (close > close.rolling(200).mean())}
    last_row = np.array([np.where(close[s].notna())[0].max() for s in names])
    return {"days": days, "names": names, "open": open_.to_numpy(), "close": close.ffill().to_numpy(),
            "buy": buy.to_numpy(), "entries": {k: v.to_numpy() for k, v in entries.items()}, "momentum": momentum.to_numpy(), "strong": strong.to_numpy(), "new_high": new_high.to_numpy(),
            "last_row": last_row, "bench": {s: bars[s]["Close"].reindex(days) for s in ("SPY", "RSP")},
            "coverage": history.coverage(monthly, bars)}


def simulate(p: dict, sizing: str, exit: str, seed: int, costs: core.Costs, entry: str = ""):
    """Daily account values from START, and the number of buys/sells and average share invested."""
    rng = np.random.default_rng(seed)
    days, opens, closes = p["days"], p["open"], p["close"]
    first = int(np.searchsorted(days, pd.Timestamp(START)))
    cash, unsettled = CASH, 0.0
    held: Dict[int, list] = {}          # column -> [shares, best close, bought on row]
    values, invested, buys, sells = [], [], 0, 0
    for i in range(first, len(days)):
        cash, unsettled = cash + unsettled, 0.0
        y = i - 1
        for c, (shares, best, bought) in list(held.items()):
            gone = i > p["last_row"][c]   # delisted or acquired: out at the last price
            out = (gone or (exit == "new_high" and p["new_high"][y, c])
                   or (exit == "trail25" and closes[y, c] <= 0.75 * best)
                   or (exit == "year" and i - bought >= 252))
            if out and (gone or not np.isnan(opens[i, c])):
                unsettled += shares * costs.sell(closes[y, c] if gone else opens[i, c])
                del held[c]
                sells += 1
        value_y = cash + unsettled + sum(h[0] * closes[y, c] for c, h in held.items())
        budget = cash * 0.10 if sizing == "cash10" else min(cash, value_y * 0.05)
        cands = [c for c in np.flatnonzero(p["entries"][entry][y] if entry else p["buy"][y]) if c not in held and not np.isnan(opens[i, c])]
        best_tier = cands if entry else [c for c in cands if p["strong"][y, c]] or cands
        if best_tier and budget >= 250:
            c = int(rng.choice(best_tier))
            price = costs.buy(opens[i, c])
            shares = int(budget // price)
            if shares:
                cash -= shares * price
                held[c] = [shares, opens[i, c], i]
                buys += 1
        for c, h in held.items():
            h[1] = max(h[1], closes[i, c])
        stock = sum(h[0] * closes[i, c] for c, h in held.items())
        values.append(cash + unsettled + stock)
        invested.append(stock / values[-1])
    return pd.Series(values, index=days[first:]), buys, sells, float(np.mean(invested))


def weekly(values: pd.Series) -> List[float]:
    return values.resample("W-FRI").last().dropna().pct_change().dropna().tolist()


def cagr(v: pd.Series) -> float:
    return ((v.iloc[-1] / v.iloc[0]) ** (365.25 / (v.index[-1] - v.index[0]).days) - 1) * 100


def row(v: pd.Series) -> dict:
    return {"cagr": round(cagr(v), 2), "cagr_2017_21": round(cagr(v[:"2021-12-31"]), 2),
            "cagr_2022_26": round(cagr(v["2022-01-01":]), 2),
            "max_dd": round(float((v / v.cummax() - 1).min() * 100), 1),
            "sharpe": core.metrics(weekly(v))["sharpe"], "2022": round((v["2022"].iloc[-1] / v[:"2021"].iloc[-1] - 1) * 100, 1)}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from dotenv import load_dotenv
    load_dotenv()
    p, costs = panel(), core.Costs()
    results, trials, series = {}, [], {}
    for name, params in VARIANTS.items():
        runs = [simulate(p, seed=s, costs=costs, **params) for s in range(SEEDS)]
        order = sorted(range(SEEDS), key=lambda s: cagr(runs[s][0]))
        values, buys, sells, invested = runs[order[SEEDS // 2]]            # the median seed
        series[name] = values
        results[name] = {**row(values), "cagr_low": round(cagr(runs[order[1]][0]), 2),
                         "cagr_high": round(cagr(runs[order[-2]][0]), 2), "buys": buys, "sells": sells,
                         "invested_pct": round(invested * 100)}
        r = weekly(values)
        trials.append({"params": params, "window": "2017..2026", "sharpe": core.sharpe(r), "periods": len(r)})
    core.log_trials(STRATEGY, trials)
    variance = statistics.pvariance([t["sharpe"] for t in trials])
    for name in VARIANTS:
        results[name]["dsr"] = core.dsr(weekly(series[name]), core.distinct_trials(STRATEGY), variance)
    for sym, label in (("SPY", "hold SPY"), ("RSP", "hold equal-weight S&P (RSP)")):
        v = p["bench"][sym][str(START):].dropna()
        results[label] = row(v)
    report = {"strategy": STRATEGY, "title": "Trade Research holding rules", "created": core.stamp(),
              "period": {"start": str(START), "end": str(END)}, "seeds": SEEDS, "costs": core.asdict_costs(costs),
              "data": {"coverage": p["coverage"],
                       "limits": "S&P 500 instead of the Top 50; random choice instead of the Top 50 score."},
              "results": results}
    path = core.save_report(report)
    print(pd.DataFrame(results).T.to_string())
    print("report:", path, "| price coverage %:", p["coverage"]["pct"])


if __name__ == "__main__":
    main()
