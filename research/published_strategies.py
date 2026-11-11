"""
Usage:  python -m research.published_strategies   (run research.autopilot_replay first)

Result (2026-11-11): no edge after costs for VWAP trend (QQQ/SPY), first-hour →
last-half-hour momentum (2024–26), or an SPY-direction filter on AutoPilot's
entry; SPY/QQQ noise-area momentum positive but inconclusive (45 days).
Test published intraday strategies on the same data as the AutoPilot replay.

All trades are flat by the close. Costs: stocks $0.01/share each way (spread+slip),
ETFs $0.005/share each way. Results in R (multiples of initial risk) where a stop
exists, otherwise in basis points of the price traded.
"""
import pickle
import warnings
from datetime import time

import numpy as np
import pandas as pd
import yfinance as yf

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from research.data import CACHE, load_bars, sp1500, trading_days  # noqa: E402

warnings.filterwarnings("ignore")
_SYMS = ["NVDA", "PLTR", "TSLA", "IREN", "SHOP", "RKLB", "AFRM", "NOW", "HOOD", "AMD", "META",
         "AAPL", "AMZN", "COIN", "SMCI", "MU", "AVGO", "MSFT", "SPY", "QQQ"]
_five, _daily = load_bars(_SYMS)
data = {s: (_five[s], _daily[s]) for s in _SYMS if s in _five and s in _daily}
_hourly_path = CACHE / "hourly_spy_qqq.pkl"
if _hourly_path.exists():
    hourly = pickle.loads(_hourly_path.read_bytes())
else:
    hourly = {}
    for _s in ("SPY", "QQQ"):
        _x = yf.download(_s, period="730d", interval="60m", progress=False, auto_adjust=False)
        if isinstance(_x.columns, pd.MultiIndex):
            _x.columns = _x.columns.get_level_values(0)
        _x.index = _x.index.tz_convert("America/New_York").tz_localize(None)
        hourly[_s] = _x
    _hourly_path.write_bytes(pickle.dumps(hourly))
STOCKS = [s for s in data if s not in ("SPY", "QQQ")]
TODAY = trading_days(_five)[-1] + pd.Timedelta(days=1).to_pytimedelta()  # exclude partial sessions


def stats(x, label, unit="R"):
    x = pd.Series(x, dtype=float).dropna()
    if len(x) < 2:
        print(f"{label:<58} n={len(x)}")
        return
    m, se = x.mean(), x.std() / np.sqrt(len(x))
    print(f"{label:<58} n={len(x):>5}  win={(x > 0).mean():>5.1%}  avg={m:+.3f}{unit}  "
          f"t={m / se:+.2f}  95%CI[{m - 1.96 * se:+.3f}, {m + 1.96 * se:+.3f}]")
    return x


def vwap(b):
    tp = (b.High + b.Low + b.Close) / 3
    return (tp * b.Volume).cumsum() / b.Volume.cumsum()


def days(sym):
    intr, daily = data[sym]
    for d, b in intr.groupby(intr.index.date):
        if d >= TODAY or len(b) < 70:
            continue
        yield d, b, daily[daily.index.date < d]


def daily_atr(hist, n=14):
    h, l, c = hist.High, hist.Low, hist.Close.shift()
    tr = pd.concat([h - l, (h - c).abs(), (l - c).abs()], axis=1).max(axis=1)
    return float(tr.tail(n).mean())


# ── 1. Baseline + market-direction filter on the existing replay ───────────────
print("\n=== 1. Current AutoPilot entry (replay from earlier), with/without SPY filter ===")
rep = pd.read_pickle(CACHE / "autopilot_replay.pkl")  # run research.autopilot_replay first
R = "1.5x ATR5 stop+trail|R"
spy5 = data["SPY"][0]
spy_v = spy5.groupby(spy5.index.date, group_keys=False).apply(vwap)
spy_open = spy5.groupby(spy5.index.date).Open.transform("first")
agree = []
for _, r in rep.iterrows():
    t = r["time"]
    if t not in spy5.index:
        agree.append(np.nan)
        continue
    px = spy5.Close.at[t]
    up = px > spy_v.at[t] and px > spy_open.at[t]
    dn = px < spy_v.at[t] and px < spy_open.at[t]
    agree.append(1 if (r.side == "buy" and up) or (r.side == "sell_short" and dn)
                 else -1 if (r.side == "buy" and dn) or (r.side == "sell_short" and up) else 0)
rep["spy_agree"] = agree
stats(rep[R], "all signals")
stats(rep.loc[rep.spy_agree == 1, R], "only WITH SPY direction (above/below VWAP & open)")
stats(rep.loc[rep.spy_agree == -1, R], "only AGAINST SPY direction")
stats(rep.loc[rep.time.dt.hour < 12, R], "entries before noon only")

# ── 2. ORB-5 'Stocks in Play' (Zarattini, Barbon, Aziz 2024) ──────────────────
# First 5-min candle sets direction; buy-stop at its high (long) / sell-stop at its
# low (short); stop = 10% of 14-day ATR; hold to close. Rank by opening-bar RVOL.
print("\n=== 2. ORB-5 'Stocks in Play' (first 5-min candle breakout, held to close) ===")
orb = []
first_bars = {}
for s in STOCKS:
    intr, _ = data[s]
    first_bars[s] = intr[intr.index.time == time(9, 30)].Volume
for s in STOCKS:
    for d, b, hist in days(s):
        fb = first_bars[s]
        prior = fb[fb.index.date < d].tail(14)
        if len(prior) < 10 or len(hist) < 20:
            continue
        o = b.iloc[0]
        rvol = o.Volume / prior.mean()
        atr = daily_atr(hist)
        if o.Close == o.Open or o.Open < 5 or atr < 0.5:
            continue
        sgn = 1 if o.Close > o.Open else -1
        trig = o.High if sgn == 1 else o.Low
        stop_d = 0.10 * atr
        entry = None
        for k in range(1, len(b)):
            bar = b.iloc[k]
            if entry is None:
                hit = bar.High >= trig if sgn == 1 else bar.Low <= trig
                if not hit:
                    continue
                entry = max(trig, bar.Open) if sgn == 1 else min(trig, bar.Open)
                entry += sgn * 0.01
                stop = entry - sgn * stop_d
            if (sgn == 1 and bar.Low <= stop) or (sgn == -1 and bar.High >= stop):
                px = (min(stop, bar.Open) if sgn == 1 else max(stop, bar.Open)) - sgn * 0.01
                break
        else:
            px = b.Close.iat[-1] - sgn * 0.01 if entry is not None else None
        if entry is None:
            continue
        orb.append({"sym": s, "day": d, "rvol": rvol, "R": sgn * (px - entry) / stop_d,
                    "side": sgn})
orb = pd.DataFrame(orb)
stats(orb.R, "all stocks, every day")
stats(orb[orb.rvol >= 1.0].R, "opening RVOL >= 1.0")
stats(orb[orb.rvol >= 2.0].R, "opening RVOL >= 2.0 ('in play')")
top = orb.sort_values("rvol", ascending=False).groupby("day").head(3)
stats(top[top.rvol >= 1.0].R, "top 3 by opening RVOL each day (RVOL >= 1)")

# ── 3. VWAP trend (Zarattini & Aziz 2023) on QQQ / SPY ────────────────────────
# Long while 5-min close > VWAP, short while below, switch on cross, flat at close.
print("\n=== 3. VWAP trend on QQQ/SPY (always in market, flip at VWAP) — daily bps ===")
for sym in ("QQQ", "SPY"):
    res = []
    for d, b, _ in days(sym):
        v = vwap(b)
        pos = np.sign(b.Close - v).shift().fillna(0)  # decided at prior bar close
        ret = pos * b.Close.pct_change().fillna(0)
        trades = (pos.diff().abs() > 0).sum()
        cost = trades * 0.005 / b.Close.mean()
        res.append((ret.sum() - cost) * 1e4)
    stats(res, f"{sym} VWAP trend, per day", "bps")
    stats(np.array(res) * 0 + np.array(res), f"{sym} (same, for reference)", "bps") if False else None

# ── 4. Noise-area momentum on SPY (Zarattini, Aziz, Barbon 2024) ──────────────
print("\n=== 4. Noise-area breakout on SPY/QQQ (checked HH:00/HH:30, VWAP trailing stop) ===")
for sym in ("SPY", "QQQ"):
    intr, daily = data[sym]
    mv = {}
    for d, b in intr.groupby(intr.index.date):
        o = b.Open.iat[0]
        mv[d] = (b.Close / o - 1).abs().set_axis(b.index.time)
    mv = pd.DataFrame(mv).T.sort_index()
    res = []
    dlist = list(mv.index)
    for i, d in enumerate(dlist):
        if i < 14 or d >= TODAY:
            continue
        b = intr[intr.index.date == d]
        sigma = mv.iloc[i - 14:i].mean()
        prev_close = daily[daily.index.date < d].Close.iat[-1]
        o = b.Open.iat[0]
        upper = max(o, prev_close) * (1 + sigma)
        lower = min(o, prev_close) * (1 - sigma)
        v = vwap(b)
        pos, pnl, trades = 0, 0.0, 0
        for k in range(1, len(b)):
            t = b.index[k].time()
            prev_px, px = b.Close.iat[k - 1], b.Close.iat[k]
            pnl += pos * (px / prev_px - 1)
            if t.minute in (0, 30) and t >= time(10, 0):
                up, lo = upper.get(t, np.nan), lower.get(t, np.nan)
                new = 1 if px > max(up, v.iat[k]) else -1 if px < min(lo, v.iat[k]) else 0
                if pos == 1 and px < max(up, v.iat[k]):
                    new = 0 if new != -1 else -1
                if pos == -1 and px > min(lo, v.iat[k]):
                    new = 0 if new != 1 else 1
                if new != pos:
                    trades += abs(new - pos)
                    pos = new
        pnl -= trades * 0.005 / o
        res.append(pnl * 1e4)
    stats(res, f"{sym} noise-area momentum, per day", "bps")

# ── 5. First-half-hour → last-half-hour momentum (Gao et al. 2018), hourly ────
# Hourly bars: signal = prior close → 10:30 (first hour); trade the 15:30–16:00 bar.
print("\n=== 5. Market intraday momentum: first hour predicts last half-hour (~3 yrs hourly) ===")
for sym in ("SPY", "QQQ"):
    x = hourly[sym]
    rows = []
    prev_close = None
    for d, b in x.groupby(x.index.date):
        times = set(b.index.time)
        if time(9, 30) not in times or time(15, 30) not in times or d >= TODAY:
            prev_close = b.Close.iat[-1]
            continue
        if prev_close is not None:
            first = b.Close[b.index.time == time(9, 30)].iat[0] / prev_close - 1
            last_bar = b[b.index.time == time(15, 30)].iloc[0]
            last = last_bar.Close / last_bar.Open - 1
            rows.append((first, last, abs(first)))
        prev_close = b.Close.iat[-1]
    df = pd.DataFrame(rows, columns=["first", "last", "absfirst"])
    trade = np.sign(df["first"]) * df["last"] * 1e4 - 2 * 0.005 / 500 * 1e4
    stats(trade, f"{sym} all days (trade last 30m in first-hour direction)", "bps")
    big = df.absfirst >= df.absfirst.quantile(0.67)
    stats(trade[big], f"{sym} only days with big first-hour moves (top third)", "bps")
