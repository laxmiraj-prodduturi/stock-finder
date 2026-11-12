"""Daily picks: data checks, eligibility, ranking, and trade-plan helpers."""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from api import daily_picks as dp

ET = dp.ET
# A Wednesday, mid-session
NOW_OPEN = datetime(2026, 11, 11, 11, 0, tzinfo=ET)
NOW_PRE = datetime(2026, 11, 11, 8, 0, tzinfo=ET)
NOW_CLOSED = datetime(2026, 11, 11, 17, 0, tzinfo=ET)


def make_daily(end: datetime, days: int = 30, price: float = 50.0, vol: float = 5e6,
               include_today: bool = False) -> pd.DataFrame:
    end_day = end.date() if include_today else (end - timedelta(days=1)).date()
    idx = pd.bdate_range(end=end_day, periods=days)
    return pd.DataFrame({
        "Open": price, "High": price * 1.02, "Low": price * 0.98,
        "Close": price, "Volume": vol,
    }, index=idx)


def make_intraday(now: datetime, prior_days: int = 14, bar_vol: float = 10_000,
                  today_mult: float = 1.0) -> pd.DataFrame:
    """5-min regular-session bars: `prior_days` full sessions plus today up to `now`."""
    frames = []
    days = pd.bdate_range(end=(now - timedelta(days=1)).date(), periods=prior_days)
    for d in days:
        idx = pd.date_range(f"{d.date()} 09:30", f"{d.date()} 15:55", freq="5min")
        frames.append(pd.DataFrame({"Volume": bar_vol, "High": 1.0, "Low": 1.0, "Close": 1.0}, index=idx))
    today_end = now.astimezone(ET).replace(tzinfo=None) - timedelta(minutes=5)
    idx = pd.date_range(f"{now.date()} 09:30", today_end, freq="5min")
    frames.append(pd.DataFrame({"Volume": bar_vol * today_mult, "High": 1.0, "Low": 1.0, "Close": 1.0}, index=idx))
    return pd.concat(frames)


def evaluate(symbol="X", tier="B", weight=2, quote=None, daily=None, intraday=None, now=NOW_OPEN, **kw):
    return dp.evaluate_symbol(
        symbol=symbol, tier=tier, tier_weight=weight,
        quote=quote if quote is not None else {"last": 50.0, "bid": 49.99, "ask": 50.01, "volume": 1e6},
        daily=daily if daily is not None else make_daily(now),
        intraday=intraday, now=now, max_price=150.0, **kw,
    )


# ── Finding 1: missing data must not produce picks ────────────────────────────

def test_missing_history_is_excluded_not_ranked():
    r = evaluate(tier="S", weight=4, daily=pd.DataFrame(), intraday=make_intraday(NOW_OPEN))
    assert r["eligible"] is False
    assert "insufficient history" in r["reason"]


def test_no_intraday_volume_is_excluded_while_open():
    r = evaluate(tier="S", weight=4, intraday=None)
    assert r["eligible"] is False and r["reason"] == "no intraday volume yet"


def test_thin_dollar_volume_is_excluded():
    r = evaluate(daily=make_daily(NOW_OPEN, vol=100_000), intraday=make_intraday(NOW_OPEN))
    assert r["eligible"] is False and "$ volume" in r["reason"]


def test_wide_spread_is_excluded_while_open():
    r = evaluate(quote={"last": 50, "bid": 49.0, "ask": 51.0}, intraday=make_intraday(NOW_OPEN, today_mult=2))
    assert r["eligible"] is False and "spread" in r["reason"]


# ── Finding 2: Yahoo fallback quotes ──────────────────────────────────────────

def test_yahoo_style_quote_has_a_price():
    q = dp.normalize_quote({"last_price": 42.5, "pre_market_price": None, "pre_market_volume": 1000})
    assert q["last"] == 42.5 and q["volume"] == 1000
    r = evaluate(quote={"last_price": 50.0}, intraday=make_intraday(NOW_OPEN, today_mult=2))
    assert r["eligible"] is True


# ── Finding 3: tier is only a tie-breaker ─────────────────────────────────────

def test_active_lower_tier_beats_inactive_s_tier():
    s_tier = evaluate("SSS", "S", 4, intraday=make_intraday(NOW_OPEN, today_mult=1.1))
    b_tier = evaluate("BBB", "B", 2, intraday=make_intraday(NOW_OPEN, today_mult=5.0))
    ranked = dp.rank([s_tier, b_tier])
    assert [r["symbol"] for r in ranked] == ["BBB", "SSS"]


def test_tier_breaks_ties():
    a = evaluate("AAA", "A", 3, intraday=make_intraday(NOW_OPEN, today_mult=2.0))
    c = evaluate("CCC", "C", 1, intraday=make_intraday(NOW_OPEN, today_mult=2.0))
    assert [r["symbol"] for r in dp.rank([c, a])] == ["AAA", "CCC"]


def test_below_normal_activity_is_not_a_pick_while_open():
    r = evaluate("SSS", "S", 4, intraday=make_intraday(NOW_OPEN, today_mult=0.6))
    assert r["eligible"] is False and "not in play" in r["reason"]


# ── Finding 4: RVOL compares the same time of day ─────────────────────────────

def test_same_time_rvol_matches_time_of_day():
    # Today traded exactly the usual amount per bar → RVOL 1.0 at any time,
    # where the old today/full-day ratio would have said ~0.25 at 11:00.
    rvol = dp.same_time_rvol(make_intraday(NOW_OPEN, today_mult=1.0), NOW_OPEN)
    assert rvol == pytest.approx(1.0)
    rvol2 = dp.same_time_rvol(make_intraday(NOW_OPEN, today_mult=3.0), NOW_OPEN)
    assert rvol2 == pytest.approx(3.0)


def test_completed_sessions_drop_todays_unfinished_bar():
    daily = make_daily(NOW_OPEN, include_today=True)
    assert dp.completed_sessions(daily, NOW_OPEN).index[-1].date() < NOW_OPEN.date()
    assert dp.completed_sessions(daily, NOW_PRE).index[-1].date() < NOW_PRE.date()
    assert dp.completed_sessions(daily, NOW_CLOSED).index[-1].date() == NOW_CLOSED.date()


# ── Finding 5: true-range ATR includes gaps ───────────────────────────────────

def test_true_atr_includes_overnight_gaps():
    idx = pd.bdate_range("2026-10-01", periods=16)
    close = np.where(np.arange(16) % 2 == 0, 100.0, 110.0)  # alternating $10 gaps
    df = pd.DataFrame({"High": close + 0.5, "Low": close - 0.5, "Close": close, "Volume": 1e6}, index=idx)
    hl_range = float((df.High - df.Low).tail(14).mean())
    assert hl_range == pytest.approx(1.0)
    assert dp.true_atr(df) == pytest.approx(10.5)


# ── Pre-market is a watchlist ─────────────────────────────────────────────────

def test_premarket_ranks_by_gap_and_is_watch_only():
    r = evaluate(quote={"last": 53.0}, now=NOW_PRE)
    assert r["eligible"] is True and r["status"] == "premarket"
    assert r["rvol"] is None and r["rank_basis"] == "gap / ATR"
    assert r["gap_pct"] == pytest.approx(6.0)


# ── Trade-plan helpers ────────────────────────────────────────────────────────

def test_stop_and_target_scale_with_atr():
    assert dp.atr_stop_target(4.0, None, None) == (1.0, 2.0)
    assert dp.atr_stop_target(0.8, None, None) == (0.2, 0.4)
    assert dp.atr_stop_target(4.0, 0.3, 0.9) == (0.3, 0.9)  # explicit values win


def test_quantity_is_sized_by_dollar_risk():
    assert dp.risk_sized_quantity(0.25, 50) == 200   # same as the old fixed plan
    assert dp.risk_sized_quantity(1.00, 50) == 50
    assert dp.risk_sized_quantity(2.00, 50) == 25


def test_session_vwap_only_uses_todays_regular_session():
    intr = make_intraday(NOW_OPEN)
    intr.loc[intr.index.date == NOW_OPEN.date(), ["High", "Low", "Close"]] = 20.0
    assert dp.session_vwap(intr, NOW_OPEN) == pytest.approx(20.0)
    assert dp.session_vwap(intr, NOW_PRE.replace(day=12)) is None  # no bars yet that day


def test_one_cent_spread_is_never_too_wide():
    # Low-priced stock with a small ATR: a 1-cent spread is the minimum tick
    daily = make_daily(NOW_OPEN, price=10.0, vol=20e6)
    daily["High"], daily["Low"] = 10.15, 9.85  # ATR ≈ $0.30
    r = evaluate(quote={"last": 10.0, "bid": 9.99, "ask": 10.00}, daily=daily,
                 intraday=make_intraday(NOW_OPEN, today_mult=2))
    assert r["eligible"] is True


# ── Setup confirmation ────────────────────────────────────────────────────────

def bars_from(closes, highs=None, lows=None, vol=1000.0, start="2026-11-11 09:30"):
    idx = pd.date_range(start, periods=len(closes), freq="5min")
    closes = np.asarray(closes, dtype=float)
    highs = np.asarray(highs if highs is not None else closes + 0.1, dtype=float)
    lows = np.asarray(lows if lows is not None else closes - 0.1, dtype=float)
    return pd.DataFrame({"Open": closes, "High": highs, "Low": lows, "Close": closes, "Volume": vol}, index=idx)


def test_setup_waits_for_opening_range():
    s = dp.setup_state(bars_from([10, 10.1, 10.2]), atr=1.0)
    assert s["state"] == "forming" and s["reason"] == "opening range still forming"


def vols(n, last=None, at=None):
    v = [1000.0] * n
    if at is not None:
        v[at] = last
    return v


def test_fresh_orb_breakout_with_volume_is_detected():
    s = dp.setup_state(bars_from([10.0, 10.1, 10.0, 10.05, 10.4], vol=vols(5, 3000, 4)), atr=1.0)
    assert s["state"] == "setup_detected" and s["setup"] == "orb_breakout" and s["direction"] == "long"
    assert s["trigger"] == pytest.approx(10.2) and s["invalidation"] == pytest.approx(10.2)


def test_short_orb_breakout_is_detected():
    s = dp.setup_state(bars_from([10.0, 9.9, 10.0, 9.95, 9.6], vol=vols(5, 3000, 4)), atr=1.0)
    assert s["state"] == "setup_detected" and s["direction"] == "short"


def test_orb_breakout_on_light_volume_is_only_forming():
    s = dp.setup_state(bars_from([10.0, 10.1, 10.0, 10.05, 10.4], vol=vols(5, 200, 4)), atr=1.0)
    assert s["state"] == "forming" and "below-average volume" in s["reason"]


def test_orb_freshness_counts_from_the_latest_rebreak():
    # Broke out at bar 3, fell back inside at bar 5, re-broke at bar 7 → fresh again
    closes = [10.0, 10.1, 10.0, 10.3, 10.35, 10.1, 10.15, 10.4]
    s = dp.setup_state(bars_from(closes, vol=vols(8, 3000, 7)), atr=1.0)
    assert s["state"] == "setup_detected" and "5 min ago" in s["reason"]


def test_far_extended_breakout_is_extended():
    closes = [10.0, 10.1, 10.0, 10.5, 10.8, 11.1, 11.4, 11.7, 12.0]
    s = dp.setup_state(bars_from(closes, vol=vols(9, 3000, 3)), atr=1.0)
    # Not a setup: both rules say wait (ORB: extended; VWAP: trend waiting for a pullback)
    assert s["state"] in ("extended", "forming") and s["direction"] == "long"
    assert "pullback" in s["reason"]


def uptrend_then(last_close, last_low, last_high=None, last_vol=500.0):
    """Opening range ~10.0–10.2, trend to ~10.6–10.7 (≈0.4–0.5 ATR above VWAP), then a final bar."""
    closes = [10.0, 10.1, 10.0, 10.15, 10.4, 10.55, 10.65, 10.7, 10.6, last_close]
    highs = [c + 0.05 for c in closes]
    lows = [c - 0.05 for c in closes]
    lows[-1] = last_low
    highs[-1] = last_high if last_high is not None else max(last_close + 0.02, last_low + 0.05)
    v = [1000.0] * 10
    v[-1] = v[-2] = last_vol
    return bars_from(closes, highs=highs, lows=lows, vol=v)


def _vwap(b):
    tp = (b.High + b.Low + b.Close) / 3
    return float((tp * b.Volume).sum() / b.Volume.sum())


def test_vwap_pullback_reclaim_on_light_volume_is_detected():
    b = uptrend_then(10.5, 10.3)
    vw = _vwap(b)
    b.iloc[-1, b.columns.get_loc("Low")] = vw - 0.02            # dips just under VWAP (inside the zone)
    b.iloc[-1, b.columns.get_loc("Close")] = vw + 0.08          # reclaims by > 0.05 ATR
    b.iloc[-1, b.columns.get_loc("High")] = vw + 0.10           # closes in the upper half
    s = dp.setup_state(b, atr=1.0)
    assert s["state"] == "setup_detected" and s["setup"] == "vwap_pullback" and s["direction"] == "long"


def test_pullback_that_pierces_vwap_is_not_a_setup():
    b = uptrend_then(10.5, 10.3)
    vw = _vwap(b)
    b.iloc[-1, b.columns.get_loc("Low")] = vw - 0.3             # far below the zone
    b.iloc[-1, b.columns.get_loc("Close")] = vw + 0.08
    b.iloc[-1, b.columns.get_loc("High")] = vw + 0.10
    s = dp.setup_state(b, atr=1.0)
    assert s["state"] != "setup_detected"


def test_pullback_on_heavier_volume_is_not_confirmed():
    b = uptrend_then(10.5, 10.3, last_vol=5000.0)
    vw = _vwap(b)
    b.iloc[-1, b.columns.get_loc("Low")] = vw - 0.02
    b.iloc[-1, b.columns.get_loc("Close")] = vw + 0.08
    b.iloc[-1, b.columns.get_loc("High")] = vw + 0.10
    s = dp.setup_state(b, atr=1.0)
    assert s["state"] == "forming" and "heavier volume" in s["reason"]


def test_chop_around_vwap_is_no_setup():
    closes = [10.0, 10.1, 9.9, 10.05, 9.95, 10.05, 9.95, 10.05, 9.97]
    s = dp.setup_state(bars_from(closes), atr=1.0)
    assert s["state"] == "no_setup"


def test_plan_follows_the_pick_setup_direction():
    pick = {"symbol": "X", "price": 10.4, "atr": 1.0, "phase": "open", "gap_pct": 0.5,
            "prev_high": 10.2, "prev_low": 9.8, "prev_close": 10.0, "avg_volume": 1e6,
            "setup": {"state": "setup_detected", "setup": "orb_breakout", "direction": "short",
                      "vwap": 10.6, "trigger": 10.5, "invalidation": 10.5, "reason": "r"}}
    plan = dp.build_plan(pick)
    # Price is below VWAP AND the setup is short: plan must be short (it used to re-derive direction)
    assert plan["direction"] == "short" and plan["setup_state"] == "setup_detected"
    assert plan["entry_price"] == 10.4 and plan["stop_price"] == pytest.approx(10.65)
    assert plan["max_entry"] == pytest.approx(10.3)       # no chasing more than 0.1 ATR
    assert plan["quantity"] == 200


def test_plan_for_non_setup_is_conditional():
    pick = {"symbol": "X", "price": 10.4, "atr": 1.0, "phase": "open", "gap_pct": 0.0,
            "prev_high": 10.2, "prev_low": 9.8, "prev_close": 10.0, "avg_volume": 1e6,
            "setup": {"state": "forming", "direction": "long", "vwap": 10.1, "reason": "waiting"}}
    plan = dp.build_plan(pick)
    assert plan["direction"] == "long" and plan["max_entry"] is None
    assert "only once a setup forms" in plan["entry_type"]


def test_rvol_ignores_todays_unfinished_bar():
    now = datetime(2026, 11, 11, 10, 2, tzinfo=ET)       # 10:00 bar is still forming
    intr = make_intraday(datetime(2026, 11, 11, 10, 5, tzinfo=ET), today_mult=1.0)
    intr.loc[pd.Timestamp("2026-11-11 10:00"), "Volume"] = 1.0   # partial bar: tiny volume so far
    assert dp.same_time_rvol(intr, now) == pytest.approx(1.0)


def test_session_phase_uses_exchange_calendar(monkeypatch):
    from datetime import time as t
    from api import market_calendar as mc
    cal = {datetime(2026, 11, 26).date(): None,                       # Thanksgiving
           datetime(2026, 11, 27).date(): (t(9, 30), t(13, 0))}      # early close
    monkeypatch.setattr(mc, "session_hours", lambda d: cal.get(d, (t(9, 30), t(16, 0))))
    assert dp.session_phase(datetime(2026, 11, 26, 11, 0, tzinfo=ET)) == "closed"
    assert dp.session_phase(datetime(2026, 11, 27, 12, 0, tzinfo=ET)) == "open"
    assert dp.session_phase(datetime(2026, 11, 27, 14, 0, tzinfo=ET)) == "closed"


def test_todays_bars_excludes_unclosed_bar():
    intr = make_intraday(NOW_OPEN)
    b = dp.todays_bars(intr, NOW_OPEN)
    assert pd.to_datetime(b.index).max() == pd.Timestamp("2026-11-11 10:55")


# ── Safeguards: moves a 0.25×ATR stop can't contain ──────────────────────────

def test_extreme_gap_is_excluded():
    r = evaluate(quote={"last": 70.0, "bid": 69.99, "ask": 70.01, "volume": 1e6},
                 intraday=make_intraday(NOW_OPEN, today_mult=3))
    assert not r["eligible"] and "halt risk" in r["reason"]


def test_extreme_volatility_is_excluded():
    daily = make_daily(NOW_OPEN)
    daily["High"], daily["Low"] = 50 * 1.07, 50 * 0.93   # ATR 14% of price
    r = evaluate(daily=daily, intraday=make_intraday(NOW_OPEN, today_mult=3))
    assert not r["eligible"] and "too volatile" in r["reason"]


def _gapped_up(now, high, low):
    intraday = make_intraday(now, today_mult=3)
    today = pd.to_datetime(intraday.index).date == now.date()
    intraday.loc[today, "High"], intraday.loc[today, "Low"], intraday.loc[today, "Close"] = high, low, 56.0
    return evaluate(quote={"last": 56.0, "bid": 55.99, "ask": 56.01, "volume": 1e6},
                    intraday=intraday, now=now)


def test_gap_with_no_range_looks_like_a_pinned_deal_target():
    r = _gapped_up(NOW_OPEN, high=56.05, low=55.95)        # 12% gap, range 0.10 vs ATR 2
    assert not r["eligible"] and "pinned deal target" in r["reason"]


def test_gap_with_a_real_range_is_kept():
    assert _gapped_up(NOW_OPEN, high=58.0, low=54.0)["eligible"]


def test_pinned_check_waits_for_30_minutes():
    early = datetime(2026, 11, 11, 9, 50, tzinfo=ET)
    assert _gapped_up(early, high=56.05, low=55.95)["eligible"]
