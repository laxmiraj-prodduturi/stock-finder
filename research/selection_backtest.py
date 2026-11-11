"""
Selection backtest: do Daily Picks' choices trade better than the alternatives?

Selection happens at 10:00 ET each day using only data available then
(5-minute bars that closed by 9:55 and daily bars before today) — about when
the 15-minute-delayed Alpaca screener first reflects the open.

Selection methods (5 picks/day each):
  old_fixed      fixed watchlist, old score: tier×10 + RVOL(today/full-day)×2 + H-L range %
  fixed_new      fixed watchlist through the new eligibility + same-time-RVOL ranking
  movers         rebuilt movers list (top 100 by volume, top 100 by $ volume, top 50
                 gainers/losers from S&P 1500 + watchlist) → pre-filter → new pipeline
  movers_news    movers, but only names with a catalyst-tagged Benzinga headline
                 since the prior close (Alpaca historical news)
  random         5 random liquid stocks (price $5–150, avg $ volume ≥ $20M)

Trade rules — identical for every method; stop 0.25×ATR, target 2R, flat 15:55,
$0.01/share slippage each side:
  plan      Daily Picks plan: limit at the VWAP zone, valid until 12:00
  setup     enter at the next bar's open once setup_state() reports setup_detected
            (checked each bar 10:00–12:00)
  market    enter at 10:00 in the direction of price vs. VWAP

Usage:  python -m research.selection_backtest [--no-news]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
from datetime import datetime, time, timezone

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from dotenv import load_dotenv  # noqa: E402

from api import daily_picks as dp  # noqa: E402
from api import universe  # noqa: E402
from api.alpaca import tag_catalysts  # noqa: E402
from research.data import CACHE, ET, load_bars, sp1500, trading_days  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

SELECT_AT = time(10, 0)
ENTRY_DEADLINE = time(12, 0)
EXIT_AT = time(15, 55)
PICKS = 5
SLIP = 0.01


def watchlist():
    from api.main import _WATCHLIST_TIERS
    return _WATCHLIST_TIERS


# ── Per-day snapshot at 10:00 ─────────────────────────────────────────────────

def snapshot(sym, five, daily, day):
    """Data as of 10:00 on `day`, or None if the symbol didn't trade."""
    x = five.get(sym)
    d = daily.get(sym)
    if x is None or d is None:
        return None
    sel = datetime.combine(day, SELECT_AT)
    idx = x.index
    end = idx.searchsorted(pd.Timestamp(sel))          # bars strictly before 10:00
    start = idx.searchsorted(pd.Timestamp(datetime.combine(day, time(9, 30))))
    today = x.iloc[start:end]
    if len(today) < 4:
        return None
    hist = d.iloc[:d.index.searchsorted(pd.Timestamp(day))]   # sessions before today
    if len(hist) < 20:
        return None
    last = float(today.Close.iloc[-1])
    return {
        "sym": sym, "last": last, "prev_close": float(hist.Close.iloc[-1]),
        "cumvol": float(today.Volume.sum()), "intraday_upto": x.iloc[:end],
        "today": today, "hist": hist,
    }


def quote_from(s, now_epoch):
    return {"last": s["last"], "bid": s["last"] - 0.005, "ask": s["last"] + 0.005,
            "volume": s["cumvol"], "prevclose": s["prev_close"], "type": "stock",
            "description": "", "trade_date": now_epoch * 1000}


def evaluate(s, now, tier=None, weight=0, min_rvol=dp.MIN_RVOL_OPEN):
    r = dp.evaluate_symbol(
        symbol=s["sym"], tier=tier, tier_weight=weight, quote=quote_from(s, now.timestamp()),
        daily=s["hist"], intraday=s["intraday_upto"], now=now, max_price=150.0,
        min_price=universe.MIN_PRICE, min_rvol=min_rvol,
    )
    return r if r["eligible"] else None


# ── Selection methods ─────────────────────────────────────────────────────────

def select_old_fixed(snaps, wl):
    rows = []
    for w in wl:
        s = snaps.get(w["symbol"])
        if not s or not (2.0 <= s["last"] <= 150.0):
            continue
        h = s["hist"]
        avg_vol = float(h.Volume.tail(20).mean())
        rvol = s["cumvol"] / avg_vol if avg_vol else 0
        hl = float((h.High - h.Low).tail(14).mean())
        score = w["tier_weight"] * 10 + min(rvol, 5) * 2 + min(hl / s["last"] * 100, 3)
        rows.append((score, w["symbol"]))
    return [sym for _, sym in sorted(rows, reverse=True)[:PICKS]]


def select_new(snaps, symbols, now, tiers=None):
    tiers = tiers or {}
    ok = []
    for sym in symbols:
        s = snaps.get(sym)
        if not s:
            continue
        t = tiers.get(sym, {})
        r = evaluate(s, now, t.get("tier"), t.get("tier_weight", 0))
        if r:
            ok.append(r)
    return [r["symbol"] for r in dp.rank(ok)]


def movers_candidates(snaps, now):
    rows = list(snaps.values())
    d = universe.Discovery(source="rebuilt")
    by_vol = sorted(rows, key=lambda s: s["cumvol"], reverse=True)[:100]
    by_dollar = sorted(rows, key=lambda s: s["cumvol"] * s["last"], reverse=True)[:100]
    chg = sorted(rows, key=lambda s: s["last"] / s["prev_close"] - 1)
    for s in by_vol:
        d.add(s["sym"], "most active (volume)")
    for s in by_dollar:
        d.add(s["sym"], "most active ($)")
    for s in chg[-50:]:
        d.add(s["sym"], "top gainer")
    for s in chg[:50]:
        d.add(s["sym"], "top loser")
    quotes = {sym: quote_from(snaps[sym], now.timestamp()) for sym in d.symbols}
    keep, _ = universe.prefilter(d, quotes, phase="open", max_price=150.0, now_epoch=now.timestamp())
    return keep


def select_random(snaps, now, rng):
    pool = [s for s in snaps.values()
            if universe.MIN_PRICE <= s["last"] <= 150
            and float(s["hist"].Volume.tail(20).mean()) * s["last"] >= dp.MIN_DOLLAR_VOLUME]
    rng.shuffle(pool)
    picks = []
    for s in pool:
        if evaluate(s, now, min_rvol=0.0):
            picks.append(s["sym"])
        if len(picks) == PICKS:
            break
    return picks


# ── Benzinga catalysts (Alpaca historical news) ──────────────────────────────

def catalyst_symbols(symbols, day, prev_day):
    """Symbols with a catalyst-tagged headline between prev close and 10:00."""
    if not symbols:
        return set()
    key, secret = os.environ.get("ALPACA_API_KEY"), os.environ.get("ALPACA_API_SECRET")
    if not key or not secret:
        return None
    cache = CACHE / f"news_{day}.json"
    cached = json.loads(cache.read_text()) if cache.exists() else {}
    need = [s for s in symbols if s not in cached]
    if need:
        utc = "%Y-%m-%dT%H:%M:%SZ"
        start = datetime.combine(prev_day, time(16, 0), tzinfo=ET).astimezone(timezone.utc)
        end = datetime.combine(day, SELECT_AT, tzinfo=ET).astimezone(timezone.utc)
        found = {s: [] for s in need}
        params = {"symbols": ",".join(need), "start": start.strftime(utc), "end": end.strftime(utc),
                  "limit": 50, "sort": "desc"}
        headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        while True:
            r = requests.get("https://data.alpaca.markets/v1beta1/news", params=params,
                             headers=headers, timeout=20)
            r.raise_for_status()
            data = r.json()
            for a in data.get("news", []):
                for s in a.get("symbols", []):
                    if s in found:
                        found[s].append(a.get("headline", ""))
            token = data.get("next_page_token")
            if not token:
                break
            params["page_token"] = token
        cached.update(found)
        cache.write_text(json.dumps(cached))
    return {s for s in symbols if any(tag_catalysts(h) for h in cached.get(s, []))}


# ── Trade simulation ──────────────────────────────────────────────────────────

def walk(bars, k0, sgn, entry, stop, target):
    """Bars from index k0 (the entry bar). Returns exit price; stop wins ties."""
    for k in range(k0, len(bars)):
        o, h, l = bars.Open.iat[k], bars.High.iat[k], bars.Low.iat[k]
        if bars.index[k].time() > EXIT_AT:
            break
        if (sgn == 1 and l <= stop) or (sgn == -1 and h >= stop):
            return min(stop, o) if sgn == 1 else max(stop, o)
        if (sgn == 1 and h >= target) or (sgn == -1 and l <= target):
            return target
        if bars.index[k].time() == EXIT_AT:
            return bars.Close.iat[k]
    return bars.Close.iat[min(len(bars) - 1, max(k0, 0))]


def trade(bars, k0, sgn, entry, atr):
    stop_d = dp.STOP_ATR_FRACTION * atr
    stop = entry - sgn * stop_d
    target = entry + sgn * stop_d * dp.TARGET_R_MULTIPLE
    exit_ = walk(bars, k0, sgn, entry, stop, target)
    gross = sgn * (exit_ - entry)
    return (gross - 2 * SLIP) / stop_d


def simulate(sym, day, five, atr, rule):
    x = five[sym]
    bars = x[pd.to_datetime(x.index).date == day]
    times = pd.to_datetime(bars.index).time
    k_sel = int(np.searchsorted(np.array([t >= SELECT_AT for t in times]), True))
    if k_sel >= len(bars):
        return None
    pre = bars.iloc[:k_sel]
    tp = (pre.High + pre.Low + pre.Close) / 3
    vwap = float((tp * pre.Volume).sum() / pre.Volume.sum()) if pre.Volume.sum() > 0 else float(pre.Close.iloc[-1])
    last = float(pre.Close.iloc[-1])

    if rule == "market":
        sgn = 1 if last >= vwap else -1
        entry = float(bars.Open.iat[k_sel]) + sgn * SLIP
        return trade(bars, k_sel, sgn, entry, atr)

    if rule == "plan":
        sgn = 1 if last >= vwap else -1
        buf = max(atr * 0.08, 0.02)
        raw = vwap - buf if sgn == 1 else vwap + buf
        limit = math.floor(raw / 0.05) * 0.05
        for k in range(k_sel, len(bars)):
            if times[k] >= ENTRY_DEADLINE:
                return None  # not filled
            o, h, l = bars.Open.iat[k], bars.High.iat[k], bars.Low.iat[k]
            if (sgn == 1 and l <= limit) or (sgn == -1 and h >= limit):
                entry = (min(limit, o) if sgn == 1 else max(limit, o)) + sgn * SLIP
                return trade(bars, k, sgn, entry, atr)
        return None

    if rule == "setup":
        for k in range(k_sel, len(bars) - 1):
            if times[k] >= ENTRY_DEADLINE:
                return None
            st = dp.setup_state(bars.iloc[:k], atr)  # bars closed before bar k
            if st["state"] == dp.SETUP_DETECTED:
                sgn = 1 if st["direction"] == "long" else -1
                entry = float(bars.Open.iat[k]) + sgn * SLIP
                return trade(bars, k, sgn, entry, atr)
        return None
    raise ValueError(rule)


# ── Main ──────────────────────────────────────────────────────────────────────

def max_drawdown(r):
    eq = np.cumsum(r)
    return float((np.maximum.accumulate(np.concatenate([[0], eq])) - np.concatenate([[0], eq])).max())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-news", action="store_true")
    args = ap.parse_args()

    wl = watchlist()
    tiers = {w["symbol"]: w for w in wl}
    symbols = sorted(set(sp1500()) | set(tiers))
    five, daily = load_bars(symbols)
    days = trading_days(five)
    usable = days[15:]  # same-time RVOL needs prior intraday sessions
    print(f"{len(usable)} trading days ({usable[0]} → {usable[-1]}), {len(five)} symbols")

    rng = random.Random(42)
    picks_log = []
    for i, day in enumerate(usable):
        now = datetime.combine(day, SELECT_AT, tzinfo=ET)
        snaps = {s: sn for s in five if (sn := snapshot(s, five, daily, day))}
        movers = movers_candidates(snaps, now)
        ranked_movers = select_new(snaps, movers, now, tiers)
        sel = {
            "old_fixed": select_old_fixed(snaps, wl),
            "fixed_new": select_new(snaps, list(tiers), now, tiers)[:PICKS],
            "movers": ranked_movers[:PICKS],
            "random": select_random(snaps, now, rng),
        }
        if not args.no_news:
            prev_day = days[days.index(day) - 1]
            cats = catalyst_symbols(ranked_movers[:20], day, prev_day)
            if cats is not None:
                sel["movers_news"] = [s for s in ranked_movers if s in cats][:PICKS]
        for method, syms in sel.items():
            for sym in syms:
                s = snaps[sym]
                atr = dp.true_atr(s["hist"])
                x = five[sym]
                b = x[pd.to_datetime(x.index).date == day]
                after = b[pd.to_datetime(b.index).time >= SELECT_AT]
                row = {"day": day, "method": method, "sym": sym, "atr": atr,
                       "range_after_atr": float(after.High.max() - after.Low.min()) / atr,
                       "continuation_atr": float(np.sign(s["last"] - s["prev_close"])
                                                 * (after.Close.iloc[-1] - s["last"])) / atr}
                for rule in ("plan", "setup", "market"):
                    row[rule] = simulate(sym, day, five, atr, rule)
                picks_log.append(row)
        print(f"  {day}: " + "  ".join(f"{m}={len(v)}" for m, v in sel.items()), flush=True)

    df = pd.DataFrame(picks_log)
    df.to_pickle(CACHE / "selection_backtest.pkl")
    half = usable[len(usable) // 2]

    print("\n=== What each method picked (before any trade rule) ===")
    opp = df.groupby("method").agg(picks=("sym", "size"), days=("day", "nunique"),
                                   unique_syms=("sym", "nunique"),
                                   range_after_10am_ATR=("range_after_atr", "mean"),
                                   continuation_ATR=("continuation_atr", "mean"))
    print(opp.round(3).to_string())

    print("\n=== Net R per trade (stop 0.25×ATR, target 2R, $0.01/sh slippage each side) ===")
    out = []
    for (method, rule), g in df.melt(id_vars=["day", "method", "sym"], value_vars=["plan", "setup", "market"],
                                     var_name="rule", value_name="R").groupby(["method", "rule"]):
        r = g.dropna(subset=["R"])
        x = r.R.values
        if len(x) < 2:
            continue
        se = x.std(ddof=1) / np.sqrt(len(x))
        first, second = r[r.day < half].R, r[r.day >= half].R
        out.append({"method": method, "rule": rule, "trades": len(x),
                    "fill%": round(100 * len(x) / len(g), 0), "win%": round(100 * (x > 0).mean(), 1),
                    "avg R": round(x.mean(), 3), "t": round(x.mean() / se, 2) if se else None,
                    "total R": round(x.sum(), 1), "max DD R": round(max_drawdown(x), 1),
                    "1st half": round(first.mean(), 3), "2nd half": round(second.mean(), 3)})
    print(pd.DataFrame(out).sort_values(["rule", "avg R"], ascending=[True, False]).to_string(index=False))


if __name__ == "__main__":
    main()
