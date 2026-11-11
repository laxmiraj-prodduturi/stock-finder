"""Replay AutoPilot's entry rules on historical 5-min bars and compare exit rules.

Usage:  python -m research.autopilot_replay [SYMBOL ...]

Result (2026-11-11, 1,399 trades, 18 symbols): every exit rule ~breakeven
(avg -0.03R to +0.005R) — the entry signal itself has no edge.

Entries: the real Scanner signal code (bias, gates, scalp score >= 70) evaluated at
each 5-min bar close from 10:00 to 15:45 ET, entering at the next bar's open plus
$0.01 slippage. One position per symbol; 10-min cooldown after a loss.
Not modelled: market-regime filter, earnings/sector/short-interest filters.
"""
import warnings

import numpy as np
import pandas as pd
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from research.data import CACHE, load_bars, sp1500, trading_days  # noqa: E402

warnings.filterwarnings("ignore")

from stock_finder import Scanner, ScanConfig, ScanMode  # noqa: E402
from stock_finder.config import GateConfig, WeightConfig  # noqa: E402
from stock_finder.model import Bias, SignalValues  # noqa: E402

SYMBOLS = sys.argv[1:] or [
    "NVDA", "PLTR", "TSLA", "IREN", "SHOP", "RKLB", "AFRM", "NOW", "HOOD",
    "AMD", "META", "AAPL", "AMZN", "COIN", "SMCI", "MU", "AVGO", "MSFT",
]
CFG = ScanConfig(
    basket=["X"], mode=ScanMode.INTRADAY, include_news=False,
    gates=GateConfig(min_rvol=0.5, min_atr=1.0, min_volume=2_000_000, min_price=10.0),
    weights=WeightConfig(volume=0.35, technical=0.45, catalyst=0.20),
)
SLIP = 0.01
sc = Scanner(market_provider=None, news_provider=None)


def atr5(df, i, n=14):
    h, l, c = df.High.values, df.Low.values, df.Close.values
    lo = max(1, i - n + 1)
    tr = [max(h[j] - l[j], abs(h[j] - c[j - 1]), abs(l[j] - c[j - 1])) for j in range(lo, i + 1)]
    return float(np.mean(tr)) if tr else None


def simulate(bars, start, side, entry, stop_d, trail_d, target_d=None):
    """Walk bars from `start`; return (exit_price, bars_held). Long=+1 / short=-1."""
    sgn = 1 if side == "buy" else -1
    wm = entry
    stop = entry - sgn * stop_d
    for k in range(start, len(bars)):
        o, h, l, c = bars.Open.iat[k], bars.High.iat[k], bars.Low.iat[k], bars.Close.iat[k]
        t = bars.index[k].time()
        if sgn == 1 and l <= stop:
            return min(stop, o) - SLIP, k - start
        if sgn == -1 and h >= stop:
            return max(stop, o) + SLIP, k - start
        if target_d is not None:
            tgt = entry + sgn * target_d
            if (sgn == 1 and h >= tgt) or (sgn == -1 and l <= tgt):
                return tgt, k - start
        if trail_d is not None:
            wm = max(wm, h) if sgn == 1 else min(wm, l)
            new = wm - sgn * trail_d
            stop = max(stop, new) if sgn == 1 else min(stop, new)
        if t >= pd.Timestamp("15:50").time():
            return c - sgn * SLIP, k - start
    return bars.Close.iat[-1], len(bars) - start


VARIANTS = {
    # name: f(entry, daily_atr, atr5) -> (stop_dist, trail_dist, target_dist)
    "current ($0.50 stop / $0.40 trail)": lambda e, d, a: (0.50, 0.40, None),
    "1.0x ATR5 stop+trail": lambda e, d, a: (1.0 * a, 1.0 * a, None),
    "1.5x ATR5 stop+trail": lambda e, d, a: (1.5 * a, 1.5 * a, None),
    "2.0x ATR5 stop+trail": lambda e, d, a: (2.0 * a, 2.0 * a, None),
    "scanner plan (0.35 dATR stop, 1.5R target)": lambda e, d, a: (0.35 * d, None, 0.525 * d),
    "1.5x ATR5 stop, 2R target, no trail": lambda e, d, a: (1.5 * a, None, 3.0 * a),
    "1.5x ATR5 stop, trail 1.5x after 1R": "special",
}


def simulate_breakeven_trail(bars, start, side, entry, a):
    """Fixed 1.5xATR5 stop; once +1R, trail at 1.5xATR5 from the high."""
    sgn = 1 if side == "buy" else -1
    r = 1.5 * a
    stop = entry - sgn * r
    wm = entry
    armed = False
    for k in range(start, len(bars)):
        o, h, l, c = bars.Open.iat[k], bars.High.iat[k], bars.Low.iat[k], bars.Close.iat[k]
        if sgn == 1 and l <= stop:
            return min(stop, o) - SLIP, k - start
        if sgn == -1 and h >= stop:
            return max(stop, o) + SLIP, k - start
        wm = max(wm, h) if sgn == 1 else min(wm, l)
        if not armed and sgn * (wm - entry) >= r:
            armed = True
        if armed:
            new = wm - sgn * r
            stop = max(stop, new) if sgn == 1 else min(stop, new)
        if bars.index[k].time() >= pd.Timestamp("15:50").time():
            return c - sgn * SLIP, k - start
    return bars.Close.iat[-1], len(bars) - start


rows = []
FIVE, DAILY = load_bars(SYMBOLS)
COMPLETE = set(trading_days(FIVE))
for sym in SYMBOLS:
    if sym not in FIVE or sym not in DAILY:
        print("no data", sym)
        continue
    intr, daily = FIVE[sym], DAILY[sym]
    n_sig = 0
    for day, bars in intr.groupby(intr.index.date):
        if day not in COMPLETE:
            continue
        bars = bars.between_time("09:30", "15:55")
        hist = daily[daily.index.date < day].tail(90)
        if len(bars) < 20 or len(hist) < 30:
            continue
        busy_until = None
        cooldown_until = None
        for i in range(len(bars) - 1):
            t = bars.index[i]
            if t.time() < pd.Timestamp("09:55").time() or t.time() > pd.Timestamp("15:45").time():
                continue
            if busy_until is not None and i < busy_until:
                continue
            if cooldown_until is not None and i < cooldown_until:
                continue
            s = SignalValues()
            sc.populate_signals(s, hist, bars.iloc[: i + 1], {})
            s.vwap_signal = sc.detect_vwap_combined_signal(s)
            bias = sc.derive_bias(s)
            if bias not in (Bias.LONG, Bias.SHORT) or not sc.check_gates(s, CFG, []):
                continue
            scalp = sc.recommend_scalp(s, bias, CFG)
            if scalp.action != "scalp_candidate" or scalp.score < 70:
                continue
            a = atr5(bars, i)
            if not a or not s.atr:
                continue
            side = "buy" if bias == Bias.LONG else "sell_short"
            sgn = 1 if side == "buy" else -1
            entry = float(bars.Open.iat[i + 1]) + sgn * SLIP
            rec = {"sym": sym, "day": day, "time": t, "side": side, "entry": entry,
                   "score": scalp.score, "atr5": a, "datr": s.atr}
            for name, fn in VARIANTS.items():
                if fn == "special":
                    px, held = simulate_breakeven_trail(bars, i + 1, side, entry, a)
                    stop_d = 1.5 * a
                else:
                    stop_d, trail_d, tgt_d = fn(entry, s.atr, a)
                    px, held = simulate(bars, i + 1, side, entry, stop_d, trail_d, tgt_d)
                pps = sgn * (px - entry)
                rec[name] = pps                 # $ per share
                rec[name + "|R"] = pps / stop_d  # R multiple
                rec[name + "|held"] = held
            rows.append(rec)
            n_sig += 1
            # Hold-out uses the current rule's exit, matching what AutoPilot does today
            busy_until = i + 1 + max(rec["current ($0.50 stop / $0.40 trail)|held"], 1)
            if rec["current ($0.50 stop / $0.40 trail)"] < 0:
                cooldown_until = busy_until + 2
    print(f"{sym}: {n_sig} signals", flush=True)

df = pd.DataFrame(rows)
df.to_pickle(CACHE / "autopilot_replay.pkl")
print(f"\n{len(df)} trades, {df.day.nunique()} days, {df.sym.nunique()} symbols, "
      f"{(df.side == 'buy').mean():.0%} long")
RISK = 50.0  # $ risk per trade for risk-based sizing
out = []
for name in VARIANTS:
    pps, R = df[name], df[name + "|R"]
    win = (pps > 0).mean()
    out.append({
        "exit rule": name,
        "win%": round(win * 100, 1),
        "avg R": round(R.mean(), 3),
        "$/trade 100sh": round(pps.mean() * 100, 2),
        "total 100sh": round(pps.sum() * 100),
        "total $50-risk": round((R * RISK).sum()),
        "PF": round(pps[pps > 0].sum() / -pps[pps < 0].sum(), 2),
        "med bars": int(df[name + "|held"].median()),
    })
print(pd.DataFrame(out).to_string(index=False))
