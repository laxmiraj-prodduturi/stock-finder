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
    assert r["eligible"] is True and r["status"] == "watch"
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
    assert dp.setup_state(bars_from([10, 10.1, 10.2]), atr=1.0)["reason"] == "opening range still forming"


def test_fresh_orb_breakout_is_actionable():
    s = dp.setup_state(bars_from([10.0, 10.1, 10.0, 10.05, 10.5]), atr=1.0)
    assert s["state"] == "actionable" and s["setup"] == "orb_breakout" and s["direction"] == "long"
    assert s["trigger"] == pytest.approx(10.2)  # opening-range high


def test_short_orb_breakout_is_actionable():
    s = dp.setup_state(bars_from([10.0, 9.9, 10.0, 9.95, 9.5]), atr=1.0)
    assert s["state"] == "actionable" and s["direction"] == "short"


def test_extended_breakout_waits_for_pullback():
    # Broke out 6 bars ago and kept running far above VWAP → not fresh, no pullback yet
    closes = [10.0, 10.1, 10.0, 10.5, 10.8, 11.1, 11.4, 11.7, 12.0]
    s = dp.setup_state(bars_from(closes), atr=1.0)
    assert s["state"] == "watch" and s["direction"] == "long"
    assert "pullback" in s["reason"]


def test_vwap_pullback_in_uptrend_is_actionable():
    closes = [10.0, 10.1, 10.0, 10.5, 10.8, 11.0, 11.1, 11.0, 10.9]
    lows = [c - 0.1 for c in closes]
    lows[-1] = 10.55  # dips to ~VWAP (≈10.6) and closes back above
    s = dp.setup_state(bars_from(closes, lows=lows), atr=1.0)
    assert s["state"] == "actionable" and s["setup"] == "vwap_pullback" and s["direction"] == "long"


def test_chop_around_vwap_is_watch():
    closes = [10.0, 10.1, 9.9, 10.05, 9.95, 10.05, 9.95, 10.05, 9.97]
    s = dp.setup_state(bars_from(closes), atr=1.0)
    assert s["state"] == "watch" and "chopping" in s["reason"]


def test_todays_bars_excludes_unclosed_bar():
    intr = make_intraday(NOW_OPEN)
    b = dp.todays_bars(intr, NOW_OPEN)
    assert pd.to_datetime(b.index).max() == pd.Timestamp("2026-11-11 10:55")
