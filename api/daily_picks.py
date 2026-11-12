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
# Safeguards: names whose moves a 0.25×ATR stop can't contain
MAX_GAP_PCT = 30.0                  # |gap| above this: frequent halts, stops gap through
MAX_ATR_PCT = 10.0                  # daily range above 10% of price: same problem
# A buyout target trades heavily but barely moves: the price is tied to the deal
PINNED_MIN_GAP_PCT = 10.0
PINNED_MAX_RANGE_ATR = 0.3          # today's range under 0.3×ATR after a 10%+ gap
PINNED_MIN_BARS = 6                 # judge only after 30 minutes of trading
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
    """premarket | open | closed, from the exchange calendar (holidays and early
    closes included; falls back to weekdays 09:30–16:00 if no calendar)."""
    from api import market_calendar
    now = now.astimezone(ET)
    hours = market_calendar.session_hours(now.date())
    if hours is None:
        return "closed"
    t = now.time()
    if t < hours[0]:
        return "premarket"
    if t < hours[1]:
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

    # Completed bars only: a bar is complete once its start + bar length <= now.
    # (Including today's still-forming bar but complete bars on prior days
    # would bias RVOL down.)
    now_naive = now.astimezone(ET).replace(tzinfo=None)
    idx = pd.to_datetime(df.index)
    step = (idx[1:] - idx[:-1]).min() if len(idx) > 1 else pd.Timedelta(minutes=5)
    step = step if step > pd.Timedelta(0) else pd.Timedelta(minutes=5)
    today_bars = df[(df.d == today) & (idx + step <= now_naive)]
    if today_bars.empty:
        return None
    cutoff = today_bars.t.max()  # last completed bar today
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

    if abs(gap_pct) > MAX_GAP_PCT:
        return reject(f"gap {gap_pct:+.1f}% beyond ±{MAX_GAP_PCT:.0f}% (halt risk; stops can gap through)")
    if atr / last * 100 > MAX_ATR_PCT:
        return reject(f"ATR {atr / last * 100:.1f}% of price above {MAX_ATR_PCT:.0f}% (too volatile for the stop)")

    if phase == "open":
        rvol = same_time_rvol(intraday, now)
        if rvol is None:
            return reject("no intraday volume yet")
        if rvol < min_rvol:
            return reject(f"RVOL {rvol:.2f}x below {min_rvol:.1f}x (not in play)")
        # A one-cent spread is the minimum possible, so never reject that
        if spread is not None and spread > max(0.011, MAX_SPREAD_ATR_FRACTION * atr):
            return reject(f"spread ${spread:.2f} too wide for ATR ${atr:.2f}")
        bars = todays_bars(intraday, now)
        if (abs(gap_pct) >= PINNED_MIN_GAP_PCT and len(bars) >= PINNED_MIN_BARS
                and float(bars["High"].max() - bars["Low"].min()) < PINNED_MAX_RANGE_ATR * atr):
            return reject(f"gap {gap_pct:+.1f}% but range only "
                          f"{float(bars['High'].max() - bars['Low'].min()):.2f} vs ATR {atr:.2f} "
                          "(moves like a pinned deal target)")
        rank_value = rvol
        rank_basis = "same-time RVOL"
        setup = setup_state(bars, atr)
    elif phase == "closed":
        rvol = full_day_rvol(hist)
        rank_value = rvol or 0.0
        rank_basis = "full-day RVOL"
        setup = {"state": "closed", "setup": None, "direction": None, "reason": "market closed",
                 "vwap": None}
    else:  # premarket: a watchlist ranked by overnight displacement
        rvol = None
        rank_value = abs(last - prev_close) / atr
        rank_basis = "gap / ATR"
        setup = {"state": "premarket", "setup": None,
                 "direction": "long" if last >= prev_close else "short",
                 "reason": "pre-market — nothing confirms until the open", "vwap": None}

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
        "status": setup["state"],   # setup_detected | forming | extended | no_setup | premarket | closed
        "setup": setup,
        "prev_date": pd.to_datetime(hist.index[-2 if last_is_today else -1]).date().isoformat(),
        "prev_high": round(float(hist["High"].iloc[-2 if last_is_today else -1]), 2),
        "prev_low": round(float(hist["Low"].iloc[-2 if last_is_today else -1]), 2),
        "snapshot_at": now.astimezone(ET).isoformat(timespec="seconds"),
    }


def rank(eligible: List[dict]) -> List[dict]:
    """Primary: today's opportunity (rank_value). Tie-breaker: ticker tier."""
    return sorted(eligible, key=lambda r: (r["rank_value"], r["tier_weight"]), reverse=True)


# ── Setup detection ───────────────────────────────────────────────────────────
# Describes what today's 5-minute chart is doing. These states are chart
# descriptions, NOT trade signals: the research backtest found no edge for
# trading them (research/README.md). Rules are fixed in advance, not tuned.
#
# States:
#   setup_detected  a setup just formed (below)
#   forming         opening range still forming, or a trend waiting for its pullback,
#                   or a breakout without volume confirmation
#   extended        price ran too far from the level/VWAP — wait for a pullback
#   no_setup        no trend; price chopping around VWAP, or a pullback that broke VWAP
#
# ORB breakout (long; short mirrors):
#   - last close above the opening range high (first 15 min) and above VWAP
#   - the MOST RECENT move from inside the range to above it was within 3 bars
#   - that breakout bar's volume >= average volume of earlier bars
#   - last close no more than 0.5×ATR above the range high
# VWAP pullback (long; short mirrors):
#   - >= 4 of the last 6 closes above VWAP
#   - before the pullback, price got 0.3–1.5×ATR above VWAP
#   - pullback bar's low inside VWAP ± 0.1×ATR (bounded on both sides)
#   - it closed >= 0.05×ATR above VWAP, in the upper half of its range
#   - lighter volume: last 2 bars' average <= the 6 bars before

OPENING_RANGE_BARS = 3          # 9:30–9:45 on 5-minute bars
BREAKOUT_FRESH_BARS = 3
BREAKOUT_MAX_EXTENSION_ATR = 0.5
PULLBACK_ZONE_ATR = 0.10
RECLAIM_MIN_ATR = 0.05
TREND_MIN_CLOSES = 4            # of the last 6
TREND_MIN_EXTENSION_ATR = 0.3
TREND_MAX_EXTENSION_ATR = 1.5

SETUP_DETECTED = "setup_detected"


def todays_bars(intraday: Optional[pd.DataFrame], now: datetime) -> pd.DataFrame:
    """Today's regular-session bars that have closed by `now`."""
    if intraday is None or intraday.empty:
        return pd.DataFrame()
    today = now.astimezone(ET).date()
    idx = pd.to_datetime(intraday.index)
    b = intraday[(idx.date == today) & (idx.time >= OPEN) & (idx.time < CLOSE)]
    cutoff = (now.astimezone(ET).replace(tzinfo=None) - pd.Timedelta(minutes=5))
    return b[pd.to_datetime(b.index) <= cutoff]


def _state(state, reason, direction=None, setup=None, **levels) -> dict:
    out = {"state": state, "setup": setup, "direction": direction, "reason": reason}
    out.update({k: (round(v, 2) if isinstance(v, float) else v) for k, v in levels.items()})
    return out


def _orb(bars, closes, vwap, atr, sgn):
    """ORB check for one direction: returns a state dict or None."""
    level = float(bars["High"].iloc[:OPENING_RANGE_BARS].max() if sgn == 1
                  else bars["Low"].iloc[:OPENING_RANGE_BARS].min())
    side = "high" if sgn == 1 else "low"
    direction = "long" if sgn == 1 else "short"
    beyond = (closes > level) if sgn == 1 else (closes < level)
    beyond.iloc[:OPENING_RANGE_BARS] = False
    last_close, last_vwap = float(closes.iloc[-1]), float(vwap.iloc[-1])
    if not beyond.iloc[-1] or not (sgn * (last_close - last_vwap) > 0):
        return None
    # Most recent transition from inside the range to beyond it
    transitions = [k for k in range(OPENING_RANGE_BARS, len(beyond)) if beyond.iloc[k] and not beyond.iloc[k - 1]]
    k = transitions[-1]
    bars_since = len(beyond) - 1 - k
    extension = sgn * (last_close - level) / atr
    prior_vol = float(bars["Volume"].iloc[:k].mean()) if k > 0 else 0.0
    vol_ok = float(bars["Volume"].iloc[k]) >= prior_vol
    ago = f"{bars_since * 5 + 5} min ago"
    if bars_since >= BREAKOUT_FRESH_BARS or extension > BREAKOUT_MAX_EXTENSION_ATR:
        return _state("extended", f"broke the opening-range {side} ${level:.2f} {ago}; now {extension:.1f}×ATR "
                      f"beyond it — wait for a pullback", direction, "orb_breakout",
                      trigger=level, invalidation=level, vwap=last_vwap)
    if not vol_ok:
        return _state("forming", f"broke the opening-range {side} ${level:.2f} {ago} on below-average volume "
                      f"— not confirmed", direction, "orb_breakout", trigger=level, invalidation=level, vwap=last_vwap)
    return _state(SETUP_DETECTED, f"broke the opening-range {side} ${level:.2f} {ago} on above-average volume",
                  direction, "orb_breakout", trigger=level, invalidation=level, vwap=last_vwap)


def _vwap_pullback(bars, closes, vwap, atr, sgn):
    """VWAP-pullback check for one direction: returns a state dict or None."""
    dist = sgn * (closes - vwap)                  # >0 on the trend side
    last6 = dist.iloc[-6:]
    if (last6 > 0).sum() < TREND_MIN_CLOSES:
        return None
    direction = "long" if sgn == 1 else "short"
    last_vwap = float(vwap.iloc[-1])
    zone = PULLBACK_ZONE_ATR * atr
    # How far price got from VWAP before this pullback (bars before the last one)
    extreme = bars["High"] if sgn == 1 else bars["Low"]
    prior_ext = float((sgn * (extreme - vwap)).iloc[-7:-1].max()) / atr if len(bars) >= 7 else 0.0
    if prior_ext > TREND_MAX_EXTENSION_ATR:
        return _state("extended", f"{prior_ext:.1f}×ATR from VWAP ${last_vwap:.2f} — too stretched for a "
                      f"VWAP pullback", direction, "vwap_pullback", trigger=last_vwap, vwap=last_vwap)
    if prior_ext < TREND_MIN_EXTENSION_ATR:
        return _state("no_setup", f"hugging VWAP ${last_vwap:.2f} — no trend away from it yet", direction,
                      vwap=last_vwap)
    bar = bars.iloc[-1]
    probe = float(bar["Low"] if sgn == 1 else bar["High"])        # how close the bar came to VWAP
    probe_dist = sgn * (probe - last_vwap)
    reclaim = sgn * (float(bar["Close"]) - last_vwap)
    rng = float(bar["High"] - bar["Low"])
    close_loc = ((float(bar["Close"]) - float(bar["Low"])) / rng if sgn == 1
                 else (float(bar["High"]) - float(bar["Close"])) / rng) if rng > 0 else 0.5
    recent_vol = float(bars["Volume"].iloc[-2:].mean())
    base_vol = float(bars["Volume"].iloc[-8:-2].mean()) if len(bars) >= 8 else recent_vol
    toward = "pullback to" if sgn == 1 else "rally to"
    if probe_dist > zone:
        return _state("forming", f"{'uptrend' if sgn == 1 else 'downtrend'} — wait for a {toward} VWAP "
                      f"${last_vwap:.2f}", direction, "vwap_pullback", trigger=last_vwap, vwap=last_vwap)
    if probe_dist < -zone:
        return _state("no_setup", f"pushed through VWAP ${last_vwap:.2f} — trend in question", direction,
                      vwap=last_vwap)
    if reclaim < RECLAIM_MIN_ATR * atr or close_loc < 0.5:
        return _state("forming", f"testing VWAP ${last_vwap:.2f} — no {'reclaim' if sgn == 1 else 'rejection'} "
                      f"yet", direction, "vwap_pullback", trigger=last_vwap, vwap=last_vwap)
    if recent_vol > base_vol:
        return _state("forming", f"{toward} VWAP ${last_vwap:.2f} on heavier volume — not confirmed",
                      direction, "vwap_pullback", trigger=last_vwap, vwap=last_vwap)
    invalidation = last_vwap - sgn * zone
    return _state(SETUP_DETECTED, f"{'pulled back to' if sgn == 1 else 'rallied to'} VWAP ${last_vwap:.2f} "
                  f"on lighter volume and {'reclaimed' if sgn == 1 else 'rejected'} it", direction,
                  "vwap_pullback", trigger=last_vwap, invalidation=invalidation, vwap=last_vwap)


def setup_state(bars: pd.DataFrame, atr: float) -> dict:
    """Describe today's completed 5-min bars (see the rules above)."""
    if bars is None or len(bars) < OPENING_RANGE_BARS + 1 or not atr:
        return _state("forming", "opening range still forming")
    vol = bars["Volume"].cumsum()
    if float(vol.iloc[-1]) <= 0:
        return _state("no_setup", "no volume")
    tp = (bars["High"] + bars["Low"] + bars["Close"]) / 3
    vwap = (tp * bars["Volume"]).cumsum() / vol.where(vol > 0)
    vwap = vwap.ffill().fillna(bars["Close"])
    closes = bars["Close"]
    as_of = pd.to_datetime(bars.index[-1]).strftime("%H:%M")

    results = [r for r in (_orb(bars, closes, vwap, atr, 1), _orb(bars, closes, vwap, atr, -1),
                           _vwap_pullback(bars, closes, vwap, atr, 1),
                           _vwap_pullback(bars, closes, vwap, atr, -1)) if r]
    # The most current description wins: a VWAP test happening now says more
    # than a breakout from an hour ago
    priority = {SETUP_DETECTED: 0, "forming": 1, "extended": 2, "no_setup": 3}
    if results:
        best = min(results, key=lambda r: priority[r["state"]])
    else:
        best = _state("no_setup", f"no trend — price is chopping around VWAP ${float(vwap.iloc[-1]):.2f}",
                      vwap=float(vwap.iloc[-1]))
    best["bar"] = as_of
    return best


# ── Trade plan (one builder for the UI and AutoPilot) ────────────────────────

MAX_CHASE_ATR = 0.10    # don't enter more than this far past the planned entry


def build_plan(pick: dict, *, risk_dollars: float = DEFAULT_RISK_DOLLARS,
               stop_loss: Optional[float] = None, target_gain: Optional[float] = None) -> Optional[dict]:
    """Trade plan from an evaluated pick (evaluate_symbol output) — same snapshot,
    same direction as the pick's setup.

    setup_detected → enter now (limit at the snapshot price, no chasing past
    MAX_CHASE_ATR). Otherwise a conditional plan: limit at the VWAP zone in the
    setup's direction, valid only once the setup forms.
    """
    import math
    atr = pick.get("atr")
    last = pick.get("price")
    if not atr or not last:
        return None
    setup = pick.get("setup") or {}
    vwap = setup.get("vwap") or pick.get("vwap")
    vwap_source = "live" if vwap is not None and pick.get("phase") == "open" else "estimate"
    if vwap is None:  # pre-market / closed: estimate from the last session
        typical = (pick["prev_high"] + pick["prev_low"] + pick["prev_close"]) / 3
        vwap = typical + (last - pick["prev_close"]) * 0.3
    direction = setup.get("direction") or ("long" if last >= vwap else "short")
    sgn = 1 if direction == "long" else -1

    detected = setup.get("state") == SETUP_DETECTED
    buf = max(atr * 0.08, 0.02)
    if detected:
        entry = round(last, 2)
        entry_type = "limit at snapshot price"
        max_entry = round(entry + sgn * MAX_CHASE_ATR * atr, 2)
    else:
        raw = vwap - buf if sgn == 1 else vwap + buf
        entry = round(math.floor(raw / 0.05) * 0.05, 2)
        entry_type = "limit at VWAP zone, only once a setup forms"
        max_entry = None

    stop_d, target_d = atr_stop_target(atr, stop_loss, target_gain)
    qty = risk_sized_quantity(stop_d, risk_dollars)
    notes = []
    if vwap_source == "estimate":
        notes.append("VWAP is an ESTIMATE until the market opens — re-check against live VWAP after 9:30")
    if detected:
        notes.append(f"Setup: {setup.get('reason')}")
        notes.append(f"Don't chase: skip if price is beyond ${max_entry:.2f}")
        if setup.get("invalidation") is not None:
            notes.append(f"Setup invalid if price closes {'below' if sgn == 1 else 'above'} "
                         f"${setup['invalidation']:.2f}")
    else:
        notes.append(f"Not a setup yet: {setup.get('reason') or 'waiting'}")
    if abs(pick.get("gap_pct") or 0) > 2:
        notes.append(f"Gap {pick['gap_pct']:+.1f}% — expect a volatile open")
    notes.append(f"Max loss: ${stop_d * qty:.0f} ({qty} shares × ${stop_d:.2f} stop)")
    notes.append("Setup states describe the chart; the backtest found no proven edge in trading them")

    return {
        "symbol": pick["symbol"],
        "direction": direction,
        "setup_state": setup.get("state"),
        "setup": setup.get("setup"),
        "snapshot_at": pick.get("snapshot_at"),
        "entry_type": entry_type,
        "entry_price": entry,
        "max_entry": max_entry,
        "stop_price": round(entry - sgn * stop_d, 2),
        "target_price": round(entry + sgn * target_d, 2),
        "invalidation": setup.get("invalidation"),
        "stop_loss": stop_d,
        "target_gain": target_d,
        "rr_ratio": round(target_d / stop_d, 1),
        "quantity": qty,
        "risk_dollars": risk_dollars,
        "max_gain": round(target_d * qty, 2),
        "max_loss": round(stop_d * qty, 2),
        "vwap_estimate": round(vwap, 2),
        "vwap_source": vwap_source,
        "vwap_zone_low": round(vwap - buf, 2),
        "vwap_zone_high": round(vwap + buf, 2),
        "prev_date": pick.get("prev_date"),
        "prev_high": pick.get("prev_high"),
        "prev_low": pick.get("prev_low"),
        "prev_close": pick.get("prev_close"),
        "pm_price": last,
        "gap_pct": pick.get("gap_pct"),
        "atr": atr,
        "avg_volume_10d": pick.get("avg_volume"),
        "key_levels": sorted({x for x in (pick.get("prev_high"), pick.get("prev_low"), pick.get("prev_close"),
                                          round(vwap, 2), setup.get("trigger")) if x is not None}),
        "notes": notes,
    }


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
