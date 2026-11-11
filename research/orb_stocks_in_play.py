"""
Usage:  python -m research.orb_stocks_in_play

Result (2026-11-11, S&P 1500, 45 days 5-min + 21 days 1-min): negative —
paper rules -0.32R..-0.90R/trade before slippage; wider stops ~-0.05R.
Independent test of ORB-5 'Stocks in Play' (Zarattini, Barbon & Aziz 2024).

Paper rules: price > $5, 14-day avg volume >= 1M, 14-day ATR > $0.50; opening
relative volume (first 5-min bar vs its 14-day average) >= 100%; trade the top 20
by RVOL each day. Direction = first 5-min candle (doji skipped). Buy-stop at its
high / sell-stop at its low. Stop loss 10% of ATR. Exit at the close.

Execution uses 1-minute bars where available (last ~30 days), else 5-minute bars
with both worst- and best-case intrabar ordering. Costs: commission $0.0035/share
each way plus slippage scenarios each way.
"""
import pickle
import warnings
from datetime import time, timedelta

import numpy as np
import pandas as pd
import yfinance as yf

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from research.data import CACHE, load_bars, sp1500, trading_days  # noqa: E402

warnings.filterwarnings("ignore")
five, daily = load_bars(sp1500())
_DAYS = trading_days(five)
TODAY = _DAYS[-1] + timedelta(days=1)  # everything after the last complete session is excluded
COMM = 0.0035
TOP_N = 20


def atr14(hist):
    h, l, c = hist.High, hist.Low, hist.Close.shift()
    tr = pd.concat([h - l, (h - c).abs(), (l - c).abs()], axis=1).max(axis=1)
    return float(tr.tail(14).mean())


# ── 1. Daily candidate list ────────────────────────────────────────────────────
first = {}
for s, x in five.items():
    fb = x[x.index.time == time(9, 30)]
    if not fb.empty:
        first[s] = fb
all_days = sorted({d for x in first.values() for d in x.index.date if d < TODAY})

cands = []
for s, fb in first.items():
    dly = daily.get(s)
    if dly is None or len(dly) < 30:
        continue
    vols = fb.Volume.values
    dates = fb.index.date
    for i in range(14, len(fb)):
        d = dates[i]
        if d >= TODAY:
            continue
        prior = vols[i - 14:i]
        if prior.mean() <= 0:
            continue
        hist = dly[dly.index.date < d]
        if len(hist) < 15:
            continue
        o = fb.iloc[i]
        avgvol, atr = hist.Volume.tail(14).mean(), atr14(hist)
        if o.Open <= 5 or avgvol < 1_000_000 or atr <= 0.5 or o.Close == o.Open:
            continue
        cands.append({"sym": s, "day": d, "rvol": o.Volume / prior.mean(), "atr": atr,
                      "hi": o.High, "lo": o.Low, "dir": 1 if o.Close > o.Open else -1,
                      "price": o.Open})
cands = pd.DataFrame(cands)
cands = cands[cands.rvol >= 1.0]
cands["rank"] = cands.groupby("day").rvol.rank(ascending=False, method="first")
print(f"days {cands.day.nunique()}  candidates(RVOL>=1) {len(cands)}  "
      f"top-{TOP_N}/day {int((cands['rank'] <= TOP_N).sum())}")


# ── 2. Trade simulation ───────────────────────────────────────────────────────
def simulate(bars, trig, sgn, stop_d, worst=True):
    """Return (entry, exit) prices or None if never triggered. Bars from 9:35 on."""
    entry = stop = None
    for k in range(len(bars)):
        o, h, l = bars.Open.iat[k], bars.High.iat[k], bars.Low.iat[k]
        if entry is None:
            if not (h >= trig if sgn == 1 else l <= trig):
                continue
            entry = max(trig, o) if sgn == 1 else min(trig, o)
            stop = entry - sgn * stop_d
            if not worst:
                continue  # best case: entry bar can't stop us out
        if (sgn == 1 and l <= stop) or (sgn == -1 and h >= stop):
            return entry, (min(stop, o) if sgn == 1 else max(stop, o))
    if entry is None:
        return None
    return entry, bars.Close.iat[-1]


def run(sel, bars_for, stop_rule="atr10", worst=True, direction="candle"):
    rows = []
    for r in sel.itertuples():
        bars = bars_for(r.sym, r.day)
        if bars is None or bars.empty:
            continue
        dirs = [r.dir] if direction == "candle" else [1, -1]
        for sgn in dirs:
            trig = r.hi if sgn == 1 else r.lo
            if stop_rule == "atr10":
                stop_d = 0.10 * r.atr
            elif stop_rule == "atr50":
                stop_d = 0.50 * r.atr
            else:  # other side of the opening candle
                stop_d = r.hi - r.lo
            if stop_d <= 0:
                continue
            res = simulate(bars, trig, sgn, stop_d, worst)
            if res is None:
                continue
            entry, exit_ = res
            rows.append({"sym": r.sym, "day": r.day, "rvol": r.rvol, "price": entry,
                         "stop_d": stop_d, "gross": sgn * (exit_ - entry), "dir": sgn})
    return pd.DataFrame(rows)


def net_R(t, slip):
    """slip: $/share each way, or ('pct', x) for x% of price each way."""
    per_side = t.price * slip[1] / 100 if isinstance(slip, tuple) else slip
    return (t.gross - 2 * (COMM + per_side)) / t.stop_d


def report(t, label):
    if t.empty:
        print(f"{label}: no trades")
        return
    print(f"\n{label}  (n={len(t)}, win rate gross {(t.gross > 0).mean():.1%})")
    for name, slip in [("gross, no costs", None), ("commission only (paper)", 0.0),
                       ("+ $0.01/sh slippage", 0.01), ("+ $0.02/sh slippage", 0.02),
                       ("+ 0.05% of price slippage", ("pct", 0.05))]:
        x = t.gross / t.stop_d if slip is None else net_R(t, slip)
        se = x.std() / np.sqrt(len(x))
        print(f"   {name:<28} avg {x.mean():+.3f}R  t={x.mean() / se:+.2f}  "
              f"95%CI[{x.mean() - 1.96 * se:+.3f}, {x.mean() + 1.96 * se:+.3f}]")


def five_bars(sym, d):
    x = five[sym]
    b = x[x.index.date == d]
    return b[b.index.time >= time(9, 35)]


top = cands[cands["rank"] <= TOP_N]

# ── 3. Full period on 5-minute bars (bounds) ──────────────────────────────────


# ── 4. Last ~30 days on 1-minute bars ─────────────────────────────────────────
cutoff = TODAY - timedelta(days=29)
recent = top[top.day >= cutoff]
syms = sorted(recent.sym.unique())
print(f"\nfetching 1-min bars for {len(syms)} symbols, {recent.day.nunique()} days ...", flush=True)
one = {}
for i in range(0, len(syms), 50):
    chunk = syms[i:i + 50]
    parts = []
    start = cutoff
    while start < TODAY:
        end = min(start + timedelta(days=7), TODAY)
        df = yf.download(chunk, start=str(start), end=str(end), interval="1m",
                         group_by="ticker", progress=False, auto_adjust=False, threads=True)
        parts.append(df)
        start = end
    for s in chunk:
        frames = []
        for df in parts:
            try:
                f = df[s].dropna(how="all")
            except KeyError:
                continue
            if not f.empty:
                frames.append(f)
        if frames:
            f = pd.concat(frames)
            f.index = f.index.tz_convert("America/New_York").tz_localize(None)
            one[s] = f[~f.index.duplicated()].between_time("09:35", "15:59")
print(f"got 1-min data for {len(one)} symbols", flush=True)
pickle.dump(one, open(CACHE / "orb_one_min.pkl", "wb"))


def one_bars(sym, d):
    x = one.get(sym)
    if x is None:
        return None
    b = x[x.index.date == d]
    return b if len(b) > 300 else None  # skip days with missing minutes


recent_1m = recent[[one_bars(r.sym, r.day) is not None for r in recent.itertuples()]]
print(f"\n#### 1-MINUTE BARS, {recent_1m.day.nunique()} days — paper rules ####")
t1 = run(recent_1m, one_bars)
report(t1, "first-candle direction, 10% ATR stop (the paper), WORST case")
t1b = run(recent_1m, one_bars, worst=False)
report(t1b, "first-candle direction, 10% ATR stop (the paper), BEST case")
report(run(recent_1m, one_bars, direction="both", worst=False), "BENCHMARK both directions, BEST case")
R = t1.gross / t1.stop_d
print("\nsanity: median stop $%.2f (%.2f%% of price); losers' avg %.2fR; share of losses worse than -1.2R: %.0f%%"
      % (t1.stop_d.median(), (t1.stop_d / t1.price).median() * 100, R[R < 0].mean(), (R < -1.2).mean() * 100))
Rb = t1b.gross / t1b.stop_d
print("best case: winners avg %.2fR, top-5 winners %s, avg without top 5: %.3fR"
      % (Rb[Rb > 0].mean(), list(Rb.nlargest(5).round(1)), Rb.drop(Rb.nlargest(5).index).mean()))
report(run(recent_1m, one_bars, direction="both"),
       "BENCHMARK: same bracket both directions (no direction info)")
report(run(recent_1m, one_bars, stop_rule="range"), "variant: stop at other side of opening candle")
report(run(recent_1m, one_bars, stop_rule="atr50"), "variant: 50% ATR stop")


