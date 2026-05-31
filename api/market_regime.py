"""
MarketRegime — four-layer market direction filter for intraday equity scalping.

Layer 1: SPY vs 200-day SMA      — master long-term trend gate
Layer 2: VIX level               — volatility / chaos gate (stand-down > 30)
Layer 3: 30-minute ORB           — intraday directional bias from opening range
Layer 4: SPY intraday EMA slope  — session momentum (NYSE TICK proxy)

Scoring (weighted):
  SPY above/below 200 SMA : ±2
  ORB long/short          : ±2
  EMA slope rising/falling: ±1
  VIX in warning zone     : +1 bear

Overall bias:
  bull > bear  → LONG  (only allow long entries)
  bear > bull  → SHORT (only allow short entries)
  equal / tied → NEUTRAL (allow both directions)
  VIX ≥ 30    → FLAT   (stand-down, no new positions)

Usage:
    regime = MarketRegime()
    snap = regime.get_regime()          # cached for 60 s
    if snap.stand_down:
        return                          # skip all trading
    if snap.bias == "LONG":
        # allow only long entries
    elif snap.bias == "SHORT":
        # allow only short entries
    # NEUTRAL → allow both (normal operation)
"""
from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, time as dt_time, timezone
from typing import Optional

from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")

# VIX thresholds (research consensus)
VIX_CALM       = 20.0   # below: clean trends, full size
VIX_CAUTION    = 28.0   # below: elevated but tradeable
VIX_STAND_DOWN = 30.0   # at or above: stand down, limit orders skip, spreads blow out

# SPY 5-minute EMA span for momentum proxy (~150 minutes of history)
_MOMENTUM_EMA_SPAN = 30


@dataclass
class RegimeSnapshot:
    # Layer 1 — SPY trend
    spy_price:        Optional[float] = None
    spy_sma200:       Optional[float] = None
    spy_above_200sma: Optional[bool]  = None

    # Layer 2 — VIX
    vix:        Optional[float] = None
    vix_regime: str = "unknown"      # calm | elevated | warning | stand_down

    # Layer 3 — Opening Range Breakout
    orb_high: Optional[float] = None
    orb_low:  Optional[float] = None
    orb_bias: str = "unknown"        # long | short | inside | not_ready | unknown

    # Layer 4 — SPY intraday EMA slope
    spy_ema_slope: Optional[str] = None   # rising | falling | flat

    # Overall verdict
    bias:       str  = "NEUTRAL"     # LONG | SHORT | NEUTRAL | FLAT
    stand_down: bool = False
    reasons:    list = field(default_factory=list)
    timestamp:  str  = ""

    def to_dict(self) -> dict:
        return asdict(self)


class MarketRegime:
    """
    Computes and caches the four-layer market regime snapshot.
    Thread-safe — safe to call from asyncio thread-pool workers.
    """

    def __init__(self, cache_ttl: int = 60) -> None:
        self._cache_ttl = cache_ttl
        self._lock      = threading.Lock()
        self._cached:    Optional[RegimeSnapshot] = None
        self._cached_at: Optional[datetime]       = None

    # ── Public ────────────────────────────────────────────────────────────────

    def get_regime(self) -> RegimeSnapshot:
        """Return current snapshot, using in-memory cache if still fresh."""
        now = datetime.now(timezone.utc)
        with self._lock:
            if (
                self._cached is not None
                and self._cached_at is not None
                and (now - self._cached_at).total_seconds() < self._cache_ttl
            ):
                return self._cached

        snap = self._compute()

        with self._lock:
            self._cached    = snap
            self._cached_at = now

        return snap

    # ── Internal ──────────────────────────────────────────────────────────────

    def _compute(self) -> RegimeSnapshot:
        snap = RegimeSnapshot(timestamp=datetime.now(timezone.utc).isoformat())
        try:
            import yfinance as yf

            spy_intra_df = None  # shared between Layer 3 and Layer 4

            # ── Layer 1: SPY vs 200-day SMA ───────────────────────────────────
            try:
                hist = yf.Ticker("SPY").history(period="1y", interval="1d", auto_adjust=True)
                if not hist.empty and len(hist) >= 50:
                    close   = hist["Close"]
                    periods = min(200, len(close))
                    snap.spy_price   = round(float(close.iloc[-1]), 2)
                    snap.spy_sma200  = round(float(close.tail(periods).mean()), 2)
                    snap.spy_above_200sma = snap.spy_price > snap.spy_sma200
                    if not snap.spy_above_200sma:
                        snap.reasons.append(
                            f"SPY ${snap.spy_price:.2f} below 200-day SMA ${snap.spy_sma200:.2f}"
                        )
            except Exception:
                logger.debug("MarketRegime L1 (SPY SMA200) failed", exc_info=True)

            # ── Layer 2: VIX level ────────────────────────────────────────────
            try:
                vix_hist = yf.Ticker("^VIX").history(period="5d", interval="1d", auto_adjust=True)
                if not vix_hist.empty:
                    snap.vix = round(float(vix_hist["Close"].iloc[-1]), 2)
                    if snap.vix < VIX_CALM:
                        snap.vix_regime = "calm"
                    elif snap.vix < VIX_CAUTION:
                        snap.vix_regime = "elevated"
                    elif snap.vix < VIX_STAND_DOWN:
                        snap.vix_regime = "warning"
                    else:
                        snap.vix_regime = "stand_down"
                        snap.stand_down = True
                        snap.reasons.append(
                            f"VIX {snap.vix:.1f} ≥ {VIX_STAND_DOWN:.0f} — spreads blow out, stand down"
                        )
            except Exception:
                logger.debug("MarketRegime L2 (VIX) failed", exc_info=True)

            # Hard stand-down: skip ORB/momentum, return early
            if snap.stand_down:
                snap.bias = "FLAT"
                logger.info(
                    "MarketRegime: STAND-DOWN — VIX=%.1f, SPY=%s",
                    snap.vix or 0, snap.spy_price or "n/a",
                )
                return snap

            # ── Fetch SPY intraday (shared by Layer 3 & 4) ───────────────────
            try:
                df = yf.Ticker("SPY").history(period="1d", interval="5m", auto_adjust=True)
                if not df.empty:
                    idx = df.index
                    if idx.tz is None:
                        idx = idx.tz_localize("UTC").tz_convert(_ET)
                    else:
                        idx = idx.tz_convert(_ET)
                    df.index = idx
                    spy_intra_df = df
            except Exception:
                logger.debug("MarketRegime SPY intraday fetch failed", exc_info=True)

            # ── Layer 3: 30-minute Opening Range Breakout ─────────────────────
            if spy_intra_df is not None and not spy_intra_df.empty:
                try:
                    orb_bars = spy_intra_df.between_time("09:30", "09:59")
                    now_et   = datetime.now(_ET).time()

                    if not orb_bars.empty:
                        snap.orb_high = round(float(orb_bars["High"].max()), 2)
                        snap.orb_low  = round(float(orb_bars["Low"].min()), 2)
                        current       = float(spy_intra_df["Close"].iloc[-1])

                        if now_et < dt_time(10, 0):
                            snap.orb_bias = "not_ready"
                        elif current > snap.orb_high:
                            snap.orb_bias = "long"
                        elif current < snap.orb_low:
                            snap.orb_bias = "short"
                        else:
                            snap.orb_bias = "inside"
                            snap.reasons.append(
                                f"SPY ${current:.2f} inside ORB "
                                f"({snap.orb_low:.2f}–{snap.orb_high:.2f})"
                            )
                    else:
                        snap.orb_bias = "not_ready"
                except Exception:
                    logger.debug("MarketRegime L3 (ORB) failed", exc_info=True)

            # ── Layer 4: SPY EMA slope — TICK proxy ───────────────────────────
            if spy_intra_df is not None and not spy_intra_df.empty:
                try:
                    close = spy_intra_df["Close"]
                    if len(close) >= 5:
                        span  = min(_MOMENTUM_EMA_SPAN, len(close))
                        ema   = close.ewm(span=span, adjust=False).mean()
                        slope = float(ema.iloc[-1]) - float(ema.iloc[-2]) if len(ema) >= 2 else 0.0
                        if slope > 0.02:
                            snap.spy_ema_slope = "rising"
                        elif slope < -0.02:
                            snap.spy_ema_slope = "falling"
                        else:
                            snap.spy_ema_slope = "flat"
                except Exception:
                    logger.debug("MarketRegime L4 (EMA slope) failed", exc_info=True)

            # ── Overall bias ──────────────────────────────────────────────────
            snap.bias = _compute_bias(snap)
            logger.info(
                "MarketRegime: bias=%s | SPY=%s/SMA200=%s | VIX=%.1f(%s) | ORB=%s | EMA=%s",
                snap.bias,
                snap.spy_price or "n/a",
                snap.spy_sma200 or "n/a",
                snap.vix or 0,
                snap.vix_regime,
                snap.orb_bias,
                snap.spy_ema_slope or "n/a",
            )

        except ImportError:
            logger.warning("MarketRegime: yfinance not available — filtering disabled")
        except Exception:
            logger.exception("MarketRegime: unexpected error — defaulting to NEUTRAL")

        return snap


def _compute_bias(s: RegimeSnapshot) -> str:
    """Weighted scoring across all four layers."""
    if s.stand_down:
        return "FLAT"

    bull = 0
    bear = 0

    # Layer 1 — SPY trend (double weight: most reliable long-term signal)
    if s.spy_above_200sma is True:
        bull += 2
    elif s.spy_above_200sma is False:
        bear += 2

    # Layer 2 — VIX warning adds bearish pressure (not directional, but reduces conviction)
    if s.vix_regime == "warning":
        bear += 1

    # Layer 3 — ORB direction (strong intraday signal, double weight)
    if s.orb_bias == "long":
        bull += 2
    elif s.orb_bias == "short":
        bear += 2
    # inside / not_ready / unknown: contributes nothing

    # Layer 4 — EMA slope momentum confirmation
    if s.spy_ema_slope == "rising":
        bull += 1
    elif s.spy_ema_slope == "falling":
        bear += 1

    if bull > bear:
        return "LONG"
    if bear > bull:
        return "SHORT"
    return "NEUTRAL"
