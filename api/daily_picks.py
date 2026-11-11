"""
Daily picks — data checks, eligibility, and ranking for the tiered watchlist.

Pipeline:
  1. Eligibility: fresh price, enough completed daily history, real (true-range)
     ATR, minimum dollar volume, and — while the market is open — a same-time
     RVOL and an acceptable bid/ask spread. Anything that fails is excluded with
     a reason. Zero picks is a valid result.
  2. Ranking: today's unusual participation comes first; the hand-made ticker
     tier is only a tie-breaker.
       • open    → same-time RVOL (today's volume so far vs. the average volume
                   at the same time of day over prior sessions)
       • closed  → full-day RVOL of the completed session
       • premarket → overnight gap size relative to ATR (a watchlist; nothing is
                   actionable until the session confirms it)

Pure functions here take plain data so they can be unit-tested without network.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

ET = ZoneInfo("America/New_York")
OPEN, CLOSE = time(9, 30), time(16, 0)

# Eligibility defaults
MIN_HISTORY_DAYS = 15
MIN_DOLLAR_VOLUME = 20_000_000      # 20-day average $ volume
MAX_SPREAD_ATR_FRACTION = 0.025     # spread must be < 10% of a 0.25×ATR stop
MIN_RVOL_OPEN = 1.0                 # below-normal activity is not "in play"
RVOL_LOOKBACK_DAYS = 14

# Trade-plan defaults (used by /picks/plan)
STOP_ATR_FRACTION = 0.25
TARGET_R_MULTIPLE = 2.0
DEFAULT_RISK_DOLLARS = 50.0         # same $ risk as the old 200 sh × $0.25 default


# ── Quotes and session ────────────────────────────────────────────────────────

def normalize_quote(q: Optional[dict]) -> dict:
    """Map Tradier- and Yahoo-style quote dicts onto one shape."""
    q = q or {}

    def num(*keys):
        for k in keys:
            v = q.get(k)
            try:
                if v is not None and float(v) > 0:
                    return float(v)
            except (TypeError, ValueError):
                continue
        return None

    return {
        "last": num("last", "last_price", "close", "pre_market_price"),
        "bid": num("bid"),
        "ask": num("ask"),
        "volume": num("volume", "pre_market_volume") or 0.0,
        "prevclose": num("prevclose", "previous_close"),
    }


def session_phase(now: datetime) -> str:
    """premarket | open | closed (weekends count as closed)."""
    now = now.astimezone(ET)
    if now.weekday() >= 5:
        return "closed"
    t = now.time()
    if t < OPEN:
        return "premarket"
    if t < CLOSE:
        return "open"
    return "closed"


# ── Daily history ─────────────────────────────────────────────────────────────

def completed_sessions(daily: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Daily bars for sessions that have finished.

    Today's bar is dropped unless the market has closed for the day, so
    'yesterday' and averages never include an unfinished session.
    """
    if daily is None or daily.empty:
        return pd.DataFrame()
    today = now.astimezone(ET).date()
    idx_dates = pd.to_datetime(daily.index).date
    if session_phase(now) == "closed" and now.astimezone(ET).weekday() < 5:
        return daily[idx_dates <= today]
    return daily[idx_dates < today]


def true_atr(daily: pd.DataFrame, period: int = 14) -> Optional[float]:
    """Average true range: includes gaps from the previous close."""
    if daily is None or len(daily) < period + 1:
        return None
    h, l, prev_c = daily["High"], daily["Low"], daily["Close"].shift()
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    val = float(tr.iloc[1:].tail(period).mean())
    return val if math.isfinite(val) and val > 0 else None


# ── Relative volume ───────────────────────────────────────────────────────────

def same_time_rvol(intraday: pd.DataFrame, now: datetime,
                   lookback: int = RVOL_LOOKBACK_DAYS) -> Optional[float]:
    """Today's cumulative regular-session volume vs. the average cumulative
    volume at the same time of day over prior sessions.

    `intraday` is regular-session bars (any bar size) indexed by naive ET time.
    Returns None if today has no bars yet or there isn't enough history.
    """
    if intraday is None or intraday.empty:
        return None
    today = now.astimezone(ET).date()
    df = intraday[["Volume"]].copy()
    df["d"] = pd.to_datetime(df.index).date
    df["t"] = pd.to_datetime(df.index).time
    df = df[(df.t >= OPEN) & (df.t < CLOSE)]

    today_bars = df[df.d == today]
    if today_bars.empty:
        return None
    cutoff = today_bars.t.max()  # last bar we have for today
    today_cum = float(today_bars.Volume.sum())

    prior = df[(df.d < today) & (df.t <= cutoff)]
    per_day = prior.groupby("d").Volume.sum().tail(lookback)
    if len(per_day) < 5 or per_day.mean() <= 0:
        return None
    return today_cum / float(per_day.mean())


def full_day_rvol(daily_completed: pd.DataFrame, lookback: int = 20) -> Optional[float]:
    """Last completed session's volume vs. the average of the sessions before it."""
    if daily_completed is None or len(daily_completed) < 6:
        return None
    last = float(daily_completed["Volume"].iloc[-1])
    prior = daily_completed["Volume"].iloc[:-1].tail(lookback)
    avg = float(prior.mean())
    return last / avg if avg > 0 else None


# ── Selection ─────────────────────────────────────────────────────────────────

def evaluate_symbol(
    *,
    symbol: str,
    tier: str,
    tier_weight: int,
    quote: dict,
    daily: pd.DataFrame,
    intraday: Optional[pd.DataFrame],
    now: datetime,
    max_price: float,
    min_price: float = 2.0,
    min_dollar_volume: float = MIN_DOLLAR_VOLUME,
    min_rvol: float = MIN_RVOL_OPEN,
) -> dict:
    """Return {"eligible": bool, "reason": str|None, ...metrics}."""
    phase = session_phase(now)
    q = normalize_quote(quote)
    out = {"symbol": symbol, "tier": tier, "tier_weight": tier_weight, "phase": phase}

    def reject(reason: str) -> dict:
        return {**out, "eligible": False, "reason": reason}

    last = q["last"]
    if not last:
        return reject("no_price")
    if last > max_price:
        return reject(f"price ${last:.2f} > ${max_price:.0f} limit")
    if last < min_price:
        return reject(f"price ${last:.2f} too low")

    hist = completed_sessions(daily, now)
    if len(hist) < MIN_HISTORY_DAYS:
        return reject(f"insufficient history ({len(hist)} days)")
    atr = true_atr(hist)
    if atr is None:
        return reject("no ATR")
    avg_vol = float(hist["Volume"].tail(20).mean())
    dollar_vol = avg_vol * last
    if dollar_vol < min_dollar_volume:
        return reject(f"avg $ volume ${dollar_vol / 1e6:.0f}M < ${min_dollar_volume / 1e6:.0f}M")

    # The close before the reference session: after today's close, today's own
    # bar is in `hist`, so step back one more to measure today's gap.
    last_is_today = pd.to_datetime(hist.index[-1]).date() == now.astimezone(ET).date()
    prev_close = float(hist["Close"].iloc[-2] if last_is_today else hist["Close"].iloc[-1])
    gap_pct = (last - prev_close) / prev_close * 100 if prev_close else 0.0
    spread = (q["ask"] - q["bid"]) if q["bid"] and q["ask"] else None

    if phase == "open":
        rvol = same_time_rvol(intraday, now)
        if rvol is None:
            return reject("no intraday volume yet")
        if rvol < min_rvol:
            return reject(f"RVOL {rvol:.2f}x below {min_rvol:.1f}x (not in play)")
        # A one-cent spread is the minimum possible, so never reject that
        if spread is not None and spread > max(0.011, MAX_SPREAD_ATR_FRACTION * atr):
            return reject(f"spread ${spread:.2f} too wide for ATR ${atr:.2f}")
        rank_value = rvol
        rank_basis = "same-time RVOL"
    elif phase == "closed":
        rvol = full_day_rvol(hist)
        rank_value = rvol or 0.0
        rank_basis = "full-day RVOL"
    else:  # premarket: a watchlist ranked by overnight displacement
        rvol = None
        rank_value = abs(last - prev_close) / atr
        rank_basis = "gap / ATR"

    return {
        **out,
        "eligible": True,
        "reason": None,
        "price": round(last, 2),
        "prev_close": round(prev_close, 2),
        "gap_pct": round(gap_pct, 2),
        "rvol": round(rvol, 2) if rvol is not None else None,
        "atr": round(atr, 2),
        "atr_pct": round(atr / last * 100, 2),
        "avg_volume": int(avg_vol),
        "dollar_volume_m": round(dollar_vol / 1e6, 1),
        "volume": int(q["volume"]),
        "spread": round(spread, 3) if spread is not None else None,
        "rank_value": round(rank_value, 3),
        "rank_basis": rank_basis,
        "status": "watch" if phase == "premarket" else "active",
    }


def rank(eligible: List[dict]) -> List[dict]:
    """Primary: today's opportunity (rank_value). Tie-breaker: ticker tier."""
    return sorted(eligible, key=lambda r: (r["rank_value"], r["tier_weight"]), reverse=True)


# ── Trade-plan helpers ────────────────────────────────────────────────────────

def session_vwap(intraday: Optional[pd.DataFrame], now: datetime) -> Optional[float]:
    """Today's regular-session VWAP from intraday bars, or None before the open."""
    if intraday is None or intraday.empty:
        return None
    today = now.astimezone(ET).date()
    idx = pd.to_datetime(intraday.index)
    b = intraday[(idx.date == today) & (idx.time >= OPEN) & (idx.time < CLOSE)]
    if b.empty or b["Volume"].sum() <= 0:
        return None
    tp = (b["High"] + b["Low"] + b["Close"]) / 3
    return float((tp * b["Volume"]).sum() / b["Volume"].sum())


def atr_stop_target(atr: float, stop_loss: Optional[float], target_gain: Optional[float]):
    """Default stop = 0.25×ATR and target = 2R, unless the caller set them."""
    stop = stop_loss if stop_loss else max(round(STOP_ATR_FRACTION * atr, 2), 0.05)
    target = target_gain if target_gain else round(stop * TARGET_R_MULTIPLE, 2)
    return stop, target


def risk_sized_quantity(stop: float, risk_dollars: float = DEFAULT_RISK_DOLLARS) -> int:
    """Shares such that hitting the stop loses about `risk_dollars`."""
    if stop <= 0:
        return 0
    return max(int(risk_dollars // stop), 1)


def split_by_symbol(df: pd.DataFrame, symbols: List[str]) -> Dict[str, pd.DataFrame]:
    """Split a yfinance multi-ticker download into per-symbol frames (naive ET index)."""
    out: Dict[str, pd.DataFrame] = {}
    if df is None or df.empty:
        return out
    for s in symbols:
        try:
            part = df[s] if isinstance(df.columns, pd.MultiIndex) else df
        except KeyError:
            continue
        part = part.dropna(how="all")
        if part.empty:
            continue
        idx = pd.to_datetime(part.index)
        if idx.tz is not None:
            idx = idx.tz_convert(ET).tz_localize(None)
        part = part.copy()
        part.index = idx
        out[s] = part
    return out


def today_et(now: Optional[datetime] = None) -> date:
    return (now or datetime.now(ET)).astimezone(ET).date()
