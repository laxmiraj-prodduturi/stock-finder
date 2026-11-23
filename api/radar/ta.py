"""
Technical snapshot of one stock, computed in code from real bars (the model only reads it).

  daily     trend (20/50/200-day averages), RSI, MACD with recent crosses, ADX, Bollinger %B,
            ATR, 20-day and 52-week range, volume trend, support / resistance from swing points
  intraday  (today's 5-minute bars and the live quote) price vs VWAP, day change and gap,
            opening-range status, 5-minute trend and RSI, relative volume so far

events() turns the snapshot into named facts ("macd_cross_up", "below_vwap", "rvol_2x"...);
a new event since the last snapshot is what puts a stock on the research queue.
"""
from __future__ import annotations

import math
from datetime import datetime, time
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

ET = ZoneInfo("America/New_York")
OPEN, CLOSE = time(9, 30), time(16, 0)


def _r(v, n=2):
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else round(v, n)


def ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()


def rsi(s: pd.Series, period: int = 14) -> Optional[float]:
    if len(s) < period + 1:
        return None
    d = s.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean().iloc[-1]
    loss = (-d.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean().iloc[-1]
    return 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)


def macd(s: pd.Series) -> dict:
    line = ema(s, 12) - ema(s, 26)
    sig = ema(line, 9)
    hist = line - sig
    cross = None
    for i in range(1, min(4, len(hist))):   # a cross within the last 3 bars
        a, b = hist.iloc[-i - 1], hist.iloc[-i]
        if a <= 0 < b:
            cross = "up"
            break
        if a >= 0 > b:
            cross = "down"
            break
    return {"line": _r(line.iloc[-1], 3), "signal": _r(sig.iloc[-1], 3), "hist": _r(hist.iloc[-1], 3), "cross": cross}


def adx(df: pd.DataFrame, period: int = 14) -> Optional[float]:
    if len(df) < period * 2 + 1:
        return None
    h, l, c = df["High"], df["Low"], df["Close"]
    up, down = h.diff(), -l.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr_ = tr.ewm(alpha=1 / period, adjust=False).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr_
    minus_di = 100 * minus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr_
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di)).fillna(0)
    return _r(dx.ewm(alpha=1 / period, adjust=False).mean().iloc[-1], 1)


def swing_levels(df: pd.DataFrame, price: float, lookback: int = 120, k: int = 3) -> dict:
    """Nearest swing lows below and swing highs above the price (up to 2 each)."""
    d = df.tail(lookback)
    lows, highs = d["Low"].values, d["High"].values
    sup, res = [], []
    for i in range(k, len(d) - k):
        if lows[i] == min(lows[i - k:i + k + 1]):
            sup.append(float(lows[i]))
        if highs[i] == max(highs[i - k:i + k + 1]):
            res.append(float(highs[i]))
    below = sorted({_r(x) for x in sup if x < price}, reverse=True)[:2]
    above = sorted({_r(x) for x in res if x > price})[:2]
    return {"support": below, "resistance": above}


def daily_part(daily: pd.DataFrame) -> Optional[dict]:
    from api.weekly import dossier
    base = dossier.technicals(daily)
    if base is None:
        return None
    c = daily["Close"]
    mid = c.tail(20).mean()
    sd = c.tail(20).std()
    pct_b = (c.iloc[-1] - (mid - 2 * sd)) / (4 * sd) if sd else None
    prev = daily.iloc[-2] if len(daily) > 1 else None
    out = {**base, "ema21": _r(ema(c, 21).iloc[-1]), "macd": macd(c), "adx14": adx(daily),
           "bollinger_pct_b": _r(pct_b), "prev_high": _r(prev["High"]) if prev is not None else None,
           "prev_low": _r(prev["Low"]) if prev is not None else None,
           "levels": swing_levels(daily, float(c.iloc[-1]))}
    if len(c) > 51:   # was the close above the 50-day average yesterday?
        out["above_sma50_prev"] = bool(c.iloc[-2] > c.iloc[-51:-1].mean())
    out["new_20d_high"] = bool(daily["High"].iloc[-1] >= daily["High"].tail(20).max())
    out["new_20d_low"] = bool(daily["Low"].iloc[-1] <= daily["Low"].tail(20).min())
    return out


def intraday_part(bars: Optional[pd.DataFrame], quote: Optional[dict], d: Optional[dict], now: datetime) -> Optional[dict]:
    """Today's session from 5-minute bars and the live quote; None before any trade today."""
    price = (quote or {}).get("price")
    if bars is None or bars.empty:
        if price is None or d is None:
            return None
        prev_close = d["close"]
        return {"price": _r(price), "day_change_pct": _r((price / prev_close - 1) * 100) if prev_close else None}
    idx = pd.to_datetime(bars.index)
    b = bars[(idx.time >= OPEN) & (idx.time < CLOSE)]
    if b.empty:
        return None
    price = price or float(b["Close"].iloc[-1])
    prev_close = (d or {}).get("close")
    tp = (b["High"] + b["Low"] + b["Close"]) / 3
    vwap = float((tp * b["Volume"]).sum() / b["Volume"].sum()) if b["Volume"].sum() > 0 else None
    orb = b.iloc[:6]   # first 30 minutes
    orb_hi, orb_lo = float(orb["High"].max()), float(orb["Low"].min())
    out = {"price": _r(price), "vwap": _r(vwap), "vs_vwap_pct": _r((price / vwap - 1) * 100) if vwap else None,
           "day_change_pct": _r((price / prev_close - 1) * 100) if prev_close else None,
           "gap_pct": _r((float(b["Open"].iloc[0]) / prev_close - 1) * 100) if prev_close else None,
           "high": _r(b["High"].max()), "low": _r(b["Low"].min()),
           "orb_high": _r(orb_hi), "orb_low": _r(orb_lo), "rsi_5m": _r(rsi(b["Close"]), 1),
           "trend_5m": None, "rvol_so_far": None, "bars": len(b)}
    if len(b) >= 20:
        e9, e20 = ema(b["Close"], 9).iloc[-1], ema(b["Close"], 20).iloc[-1]
        out["trend_5m"] = "up" if e9 > e20 and price > e9 else "down" if e9 < e20 and price < e9 else "mixed"
    if len(b) > 6:
        out["orb"] = "above" if price > orb_hi else "below" if price < orb_lo else "inside"
    # Relative volume so far: today's volume vs the 20-day average day, scaled by the share of the
    # session elapsed (approximate: volume is heavier near the open and close).
    avg_dollar = (d or {}).get("avg_dollar_volume")
    if avg_dollar and prev_close:
        et = now.astimezone(ET)
        elapsed = max(5, (datetime.combine(et.date(), min(et.time(), CLOSE)) - datetime.combine(et.date(), OPEN)).seconds / 60)
        share = min(1.0, elapsed / 390)
        avg_shares = avg_dollar / prev_close
        out["rvol_so_far"] = _r(float(b["Volume"].sum()) / (avg_shares * share), 2) if avg_shares else None
    return out


def snapshot(daily: Optional[pd.DataFrame], intraday: Optional[pd.DataFrame], quote: Optional[dict],
             now: datetime) -> Optional[dict]:
    d = daily_part(daily) if daily is not None and len(daily) >= 60 else None
    if d is None:
        return None
    i = intraday_part(intraday, quote, d, now)
    snap = {"at": now.isoformat(timespec="seconds"), "daily": d, "intraday": i}
    snap["events"] = events(snap)
    return snap


def events(snap: dict) -> List[str]:
    """Named facts, sorted. A key appearing that wasn't in the last snapshot is a change."""
    d, i = snap.get("daily") or {}, snap.get("intraday") or {}
    ev = []
    price = (i or {}).get("price") or d.get("close")
    if d.get("sma50") and price:
        above = price > d["sma50"]
        ev.append("above_sma50" if above else "below_sma50")
        if "above_sma50_prev" in d and above != d["above_sma50_prev"]:
            ev.append("sma50_cross_up" if above else "sma50_cross_down")
    if d.get("sma200") and price:
        ev.append("above_sma200" if price > d["sma200"] else "below_sma200")
    m = d.get("macd") or {}
    if m.get("cross"):
        ev.append(f"macd_cross_{m['cross']}")
    if d.get("rsi14") is not None:
        if d["rsi14"] >= 70:
            ev.append("rsi_overbought")
        elif d["rsi14"] <= 30:
            ev.append("rsi_oversold")
    if d.get("new_20d_high"):
        ev.append("new_20d_high")
    if d.get("new_20d_low"):
        ev.append("new_20d_low")
    res = (d.get("levels") or {}).get("resistance") or []
    sup = (d.get("levels") or {}).get("support") or []
    if price and d.get("prev_high") and price > d["prev_high"] and d.get("new_20d_high"):
        ev.append("breakout_20d")
    if price and sup and d.get("atr14") and price - sup[0] < 0.25 * d["atr14"]:
        ev.append("near_support")
    if price and res and d.get("atr14") and res[0] - price < 0.25 * d["atr14"]:
        ev.append("near_resistance")
    if i:
        if i.get("gap_pct") is not None and abs(i["gap_pct"]) >= 3:
            ev.append("gap_up_3pct" if i["gap_pct"] > 0 else "gap_down_3pct")
        if i.get("vs_vwap_pct") is not None:
            ev.append("above_vwap" if i["vs_vwap_pct"] > 0 else "below_vwap")
        if i.get("orb") in ("above", "below"):
            ev.append(f"orb_break_{'up' if i['orb'] == 'above' else 'down'}")
        if i.get("rvol_so_far") is not None and i["rvol_so_far"] >= 2:
            ev.append("rvol_2x")
        if d.get("atr_pct") and i.get("day_change_pct") is not None and abs(i["day_change_pct"]) >= 1.5 * d["atr_pct"]:
            ev.append("big_move_up" if i["day_change_pct"] > 0 else "big_move_down")
    return sorted(set(ev))


# A change in these is worth a new note; flip-flopping states (above/below VWAP) are not on their own.
TRIGGERS = {"sma50_cross_up", "sma50_cross_down", "macd_cross_up", "macd_cross_down", "new_20d_high", "new_20d_low",
            "breakout_20d", "gap_up_3pct", "gap_down_3pct", "orb_break_up", "orb_break_down", "rvol_2x",
            "big_move_up", "big_move_down", "rsi_overbought", "rsi_oversold", "near_support"}


def new_triggers(prev: Optional[List[str]], now: List[str]) -> List[str]:
    return sorted((set(now) - set(prev or [])) & TRIGGERS)


def text(snap: dict) -> str:
    """The technical part of the fact sheet the model reads."""
    d, i = snap["daily"], snap.get("intraday")
    m, lv = d.get("macd") or {}, d.get("levels") or {}
    lines = [
        f"DAILY (last close {d['close']} on {d['close_date']}): 20-day avg {d['sma20']}, 50-day {d['sma50']}, "
        f"200-day {d.get('sma200')}; RSI(14) {d['rsi14']}; MACD hist {m.get('hist')}"
        f"{' (crossed ' + m['cross'] + ' in the last 3 days)' if m.get('cross') else ''}; ADX {d.get('adx14')}; "
        f"Bollinger %B {d.get('bollinger_pct_b')}; ATR {d['atr14']} ({d['atr_pct']}% of price).",
        f"Returns: 1 week {d['ret_1w']}%, 1 month {d['ret_1m']}%, 3 months {d['ret_3m']}%. "
        f"52-week range {d['low_52w']}–{d['high_52w']} ({d['pct_from_high']}% from the high). "
        f"Volume last 5 days vs 50-day avg: {d.get('volume_ratio_5_50')}x.",
        f"Levels: support {', '.join(map(str, lv.get('support') or [])) or 'none nearby'}; "
        f"resistance {', '.join(map(str, lv.get('resistance') or [])) or 'none nearby'}; "
        f"previous day high {d.get('prev_high')}, low {d.get('prev_low')}.",
    ]
    if i and i.get("bars"):
        lines.append(
            f"TODAY (live): price {i['price']}, {i.get('day_change_pct')}% on the day, gap {i.get('gap_pct')}%; "
            f"VWAP {i.get('vwap')} (price {i.get('vs_vwap_pct')}% vs VWAP); opening range {i.get('orb_low')}–{i.get('orb_high')} "
            f"(price {i.get('orb', 'n/a')}); 5-minute trend {i.get('trend_5m')}, RSI {i.get('rsi_5m')}; "
            f"relative volume so far {i.get('rvol_so_far')}x.")
    elif i:
        lines.append(f"LIVE QUOTE: {i['price']} ({i.get('day_change_pct')}% vs last close).")
    lines.append("Technical events: " + (", ".join(snap.get("events") or []) or "none"))
    return "\n".join(lines)
