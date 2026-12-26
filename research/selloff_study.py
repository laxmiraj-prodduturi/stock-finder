"""
What happened after unusual one-day sell-offs, 2017 to 2026?

    python -m research.selloff_study

A sell-off day (the alert's rule, api/selloff.py): the stock fell at least 4%, and its move
relative to SPY was at least 3 times its usual daily size (previous 60 days). Returns after it
are measured from the NEXT day's open, minus SPY over the same days. Only a stock's first such
day in 10 sessions counts. "Largest 30" = among the 30 most valuable members at the time.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from api import selloff
from research import holding_rules_backtest as hold
from research import largest_backtest as largest


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv()
    p = hold.panel()
    days, names = p["days"], p["names"]
    spy = p["bench"]["SPY"]
    close = pd.DataFrame(p["close"], index=days, columns=names)
    opens = pd.DataFrame(p["open"], index=days, columns=names)
    spy_open = hold.history.daily_bars(["SPY"], hold.DATA_START, hold.END)["SPY"]["Open"].reindex(days)
    move = close.pct_change(fill_method=None)
    excess = move.sub(spy.pct_change(), axis=0)
    usual = excess.rolling(60, min_periods=40).std().shift(1)
    hit = (move <= -selloff.MIN_DROP) & (excess <= -selloff.MIN_UNUSUAL * usual) & p["entries"]["any"]
    worth = pd.DataFrame(largest.company_values(p), index=days, columns=names)
    month_end = worth.notna().any(axis=1)
    big = (worth[month_end].rank(axis=1, ascending=False) <= 30).reindex(days).shift(1).ffill().fillna(False).astype(bool)
    events = []
    first = int(days.searchsorted(pd.Timestamp(hold.START)))
    for c, sym in enumerate(names):
        last = -100
        for i in np.flatnonzero(hit[sym].to_numpy()):
            if i < first or i - last <= 10:
                continue
            last = i
            row = {"symbol": sym, "date": days[i], "big": bool(big.iat[i, c])}
            for h in (5, 20, 60):
                if i + h < len(days) and i + h <= p["last_row"][c]:
                    row[h] = ((close.iat[i + h, c] / opens.iat[i + 1, c]) - (spy.iat[i + h] / spy_open.iat[i + 1])) * 100
            events.append(row)
    ev = pd.DataFrame(events)
    for label, part in (("all members", ev), ("largest 30", ev[ev.big]), ("largest 30, 2022 on", ev[ev.big & (ev.date >= "2022-01-01")])):
        print(f"\n{label}: {len(part)} events")
        for h in (5, 20, 60):
            x = part[h].dropna()
            print(f"  after {h:>2} days vs SPY: average {x.mean():+.2f}%  median {x.median():+.2f}%  beat SPY {100 * (x > 0).mean():.0f}%  worst tenth {x.quantile(0.1):+.1f}%")
    print(ev[ev.symbol.isin(["AVGO", "NVDA"])].round(1).tail(8).to_string(index=False))


if __name__ == "__main__":
    main()
