"""
Top 50 companies, bought only after a big fall, sold after a big gain.

    python -m research.dip50_backtest

Universe: the 50 most valuable S&P 500 members at the time. Buy (5% of the account, deepest fall
first) when one is at least 20% below its 52-week high. Signals use the previous close, trades
fill at the open with costs. Variants written before the first run:
  sell       "gain": up 50% on the purchase | "gain_expensive": up 50% AND earnings yield in the
             lowest third of the 50 (stand-in for "no room left to grow") | "never"
  idle money in cash (earning nothing) or in SPY
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from research import backtest_core as core
from research import fundamentals, history
from research import holding_rules_backtest as hold
from research import largest_backtest as largest
from research import quality_value_backtest as qv

STRATEGY = "dip50"
DIP, GAIN, SLOT = 0.20, 0.50, 0.05
VARIANTS = {"sell at +50%, wait in cash": ("gain", False), "sell at +50%, wait in SPY": ("gain", True),
            "sell at +50% if expensive, wait in SPY": ("gain_expensive", True), "never sell, wait in SPY": ("never", True)}


def inputs(p):
    """top50 and expensive: days x names booleans, from the last month-end."""
    days, names = p["days"], p["names"]
    worth = pd.DataFrame(largest.company_values(p), index=days, columns=names)
    ends = worth.index[worth.notna().any(axis=1)]
    ciks = fundamentals.monthly_ciks()
    facts = fundamentals.companies(c for m, t in ciks.items() if m >= "2016-12" for c in t.values())
    top = pd.DataFrame(np.nan, index=ends, columns=names)
    rich = pd.DataFrame(np.nan, index=ends, columns=names)
    for d in ends:
        best = worth.loc[d].dropna().nlargest(50)
        top.loc[d] = 0.0
        rich.loc[d] = 0.0
        top.loc[d, best.index] = 1.0
        day = days[days.searchsorted(d) + 1].date().isoformat()
        yields = {}
        for sym in best.index:
            cik = ciks.get(f"{d:%Y-%m}", {}).get(sym)
            m = qv.company_metrics(facts[cik], day) if cik in facts else {}
            if "net_income" in m:
                yields[sym] = m["net_income"] / best[sym]
        y = pd.Series(yields)
        rich.loc[d, y[y <= y.quantile(1 / 3)].index] = 1.0
    fill = lambda f: f.reindex(days).ffill().fillna(0).to_numpy() > 0  # noqa: E731
    return fill(top), fill(rich)


def simulate(p, top, rich, sell, park, spy_open, spy_close, costs, max_positions=10_000, rebalance=False):
    days, opens, closes = p["days"], p["open"], p["close"]
    high = pd.DataFrame(closes).rolling(252, min_periods=200).max().to_numpy()
    first = int(np.searchsorted(days, pd.Timestamp(hold.START)))
    cash, held, values, invested, buys, sells = 1.0, {}, [], [], 0, 0
    units = 0.0                                   # SPY held with idle money
    if park:
        units, cash = cash / costs.buy(spy_open[first]), 0.0
    for i in range(first, len(days)):
        y = i - 1
        for c, (q, cost) in list(held.items()):
            gone = i > p["last_row"][c]
            up = closes[y, c] >= cost * (1 + GAIN)
            out = gone or (up and (sell == "gain" or (sell == "gain_expensive" and rich[y, c])))
            if out and (gone or not np.isnan(opens[i, c])):
                cash += q * costs.sell(closes[y, c] if gone else opens[i, c])
                del held[c]
                sells += 1
        value = cash + units * spy_close[y] + sum(q * closes[y, c] for c, (q, _) in held.items())
        if rebalance and days[i].month != days[y].month and days[i].month in (1, 4, 7, 10):
            for c, (q, cost) in list(held.items()):           # back to one slot each; SPY takes the difference
                if np.isnan(opens[i, c]):
                    continue
                diff = value * SLOT - q * opens[i, c]
                if diff < 0:
                    qty = -diff / opens[i, c]
                    held[c] = (q - qty, cost)
                    cash += qty * costs.sell(opens[i, c])
                else:
                    diff = min(diff, cash + units * costs.sell(spy_open[i]))
                    if cash < diff and units:
                        need = min(units, (diff - cash) / costs.sell(spy_open[i]))
                        units -= need
                        cash += need * costs.sell(spy_open[i])
                    price = costs.buy(opens[i, c])
                    qty = min(diff, cash) / price
                    held[c] = (q + qty, (q * cost + qty * price) / (q + qty))
                    cash -= qty * price
        fallen = [c for c in np.flatnonzero(top[y] & (closes[y] <= (1 - DIP) * high[y]))
                  if c not in held and not np.isnan(opens[i, c])]
        for c in sorted(fallen, key=lambda c: closes[y, c] / high[y, c]):
            if len(held) >= max_positions:
                break
            amount = min(value * SLOT, cash + units * spy_open[i])
            if amount < value * SLOT / 2:
                break
            if cash < amount and units:
                need = min(units, (amount - cash) / costs.sell(spy_open[i]))
                units -= need
                cash += need * costs.sell(spy_open[i])
            amount = min(amount, cash)
            price = costs.buy(opens[i, c])
            held[c] = (amount / price, price)
            cash -= amount
            buys += 1
        if park and cash > 0.001 * value:
            units += cash / costs.buy(spy_open[i])
            cash = 0.0
        stocks = sum(q * closes[i, c] for c, (q, _) in held.items())
        values.append(cash + units * spy_close[i] + stocks)
        invested.append(stocks / values[-1])
    return pd.Series(values, index=days[first:]), buys, sells, float(np.mean(invested)), len(held)


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv()
    p, costs = hold.panel(), core.Costs()
    top, rich = inputs(p)
    bar = history.daily_bars(["SPY"], hold.DATA_START, hold.END)["SPY"].reindex(p["days"])
    spy = bar["Close"][str(hold.START):].dropna()
    results, trials = {}, []
    for name, (sell, park) in VARIANTS.items():
        values, buys, sells, share, open_ = simulate(p, top, rich, sell, park, bar["Open"].to_numpy(),
                                                     bar["Close"].to_numpy(), costs)
        results[name] = {**hold.row(values), "in_dip_stocks_pct": round(share * 100), "buys": buys, "sells": sells}
        r = hold.weekly(values)
        trials.append({"params": {"sell": sell, "park_in_spy": park}, "window": "2017..2026",
                       "sharpe": core.sharpe(r), "periods": len(r)})
    core.log_trials(STRATEGY, trials)
    results["hold SPY"] = hold.row(spy)
    core.save_report({"strategy": STRATEGY, "title": "Buy the dip in the top 50", "created": core.stamp(),
                      "period": {"start": str(hold.START), "end": str(hold.END)},
                      "costs": core.asdict_costs(costs), "results": results})
    print(pd.DataFrame(results).T.to_string())


if __name__ == "__main__":
    main()
