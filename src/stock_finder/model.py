from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from .config import ScanConfig


class Bias(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    NEUTRAL = "NEUTRAL"


class Outcome(str, Enum):
    TOP_PICK = "top_pick"
    WATCHLIST = "watchlist"
    NO_SETUP = "no_setup"


@dataclass
class SignalValues:
    rvol: Optional[float] = None
    premarket_volume: Optional[int] = None
    intraday_volume_trend: Optional[str] = None
    gap_pct: Optional[float] = None
    price_vs_vwap: Optional[str] = None
    price_vs_9ema: Optional[str] = None
    price_vs_20ema: Optional[str] = None
    atr: Optional[float] = None
    rsi: Optional[float] = None
    news_count: Optional[int] = None
    sentiment: Optional[str] = None
    earnings_flag: Optional[bool] = None
    sec_filing_flag: Optional[bool] = None
    analyst_action: Optional[str] = None
    avg_daily_volume: Optional[int] = None
    last_price: Optional[float] = None
    price_near_key_level: Optional[str] = None
    prev_candle_high: Optional[float] = None
    prev_candle_low: Optional[float] = None
    session_high: Optional[float] = None
    session_low: Optional[float] = None
    opening_range_high: Optional[float] = None
    opening_range_low: Optional[float] = None
    vwap_distance_pct: Optional[float] = None
    vwap_distance_atr: Optional[float] = None
    scalp_extension_state: Optional[str] = None  # "healthy"|"extended"|"too_extended"
    extra: Dict[str, Any] = field(default_factory=dict)

    # Sell / short-specific signals (populated by evaluate_sell_ticker)
    sell_scenario: Optional[str] = None          # "short_sell" or "exit_long"
    price_vs_9ema_d: Optional[str] = None        # daily 9 EMA: "above"/"below"/"near"
    price_vs_20ema_d: Optional[str] = None       # daily 20 EMA
    price_vs_50sma: Optional[str] = None         # daily 50 SMA (support proxy)
    price_vs_200sma: Optional[str] = None        # daily 200 SMA
    death_cross: Optional[bool] = None           # 50 SMA crossed below 200 SMA
    macd_bearish: Optional[bool] = None          # MACD line < signal line
    rsi_bearish: Optional[bool] = None           # RSI < 50
    obv_trend: Optional[str] = None             # "declining"/"rising"/"flat"
    lower_highs: Optional[bool] = None           # lower highs forming on daily
    volume_distribution: Optional[bool] = None   # more volume on down days
    bearish_pattern: Optional[str] = None        # "shooting_star", "bearish_engulfing", etc.
    adx_bearish: Optional[bool] = None           # ADX > 25 and -DI > +DI
    sell_checklist_count: Optional[int] = None   # items passed out of 10
    sell_conviction: Optional[str] = None        # "high" / "moderate" / "skip"

    # VWAP combined signals
    macd_positive: Optional[bool] = None         # True = MACD line above signal (intraday)
    obv_trend_intraday: Optional[str] = None     # "rising"/"declining"/"flat" from intraday bars
    vwap_signal: Optional[str] = None           # detected combined signal name

    # Trend identification signals (populated by evaluate_trend_ticker)
    adx: Optional[float] = None                  # ADX value — trend strength (>25 = strong)
    di_plus: Optional[float] = None              # +DI — bullish directional indicator
    di_minus: Optional[float] = None             # -DI — bearish directional indicator
    ma_stack: Optional[str] = None              # "full_stack"|"partial"|"bearish"|"tangled"
    fifty_sma_slope: Optional[str] = None       # "rising"|"flat"|"declining"
    rs_momentum: Optional[float] = None         # 12-month % price change (relative strength proxy)
    base_weeks: Optional[int] = None            # weeks in flat base consolidation (None = no base)
    volume_contraction: Optional[bool] = None   # volume contracting inside the base
    breakout_detected: Optional[bool] = None    # price broke base high on 1.5x+ volume
    breakout_vol_ratio: Optional[float] = None  # breakout volume / 20-day avg volume
    trend_phase: Optional[str] = None           # "established"|"early"|"none"
    trend_checklist_score: Optional[int] = None # 0-10 items passed on trend checklist


@dataclass
class PositionRecommendation:
    """Trade decision: whether to enter, and at what levels."""
    take_position: bool
    skip_reason: Optional[str] = None      # set when take_position is False
    direction: Optional[str] = None        # LONG or SHORT
    entry: Optional[float] = None
    stop_loss: Optional[float] = None
    target: Optional[float] = None
    risk_per_share: Optional[float] = None
    reward_per_share: Optional[float] = None
    risk_reward_ratio: Optional[float] = None


@dataclass
class EntryTiming:
    """Whether the scalp setup is actionable now, waiting, late, or invalidated."""
    state: str
    trigger: str
    expires_in_minutes: Optional[int] = None
    avoid_reason: Optional[str] = None
    trigger_price: Optional[float] = None
    last_valid_price: Optional[float] = None


@dataclass
class ScalpSuggestion:
    """Short-horizon scalp read based on volume, price location, and volatility."""
    score: float
    action: str
    direction: Optional[str] = None
    confidence: str = "low"
    entry_zone: Optional[str] = None
    stop: Optional[float] = None
    target: Optional[float] = None
    risk_per_share: Optional[float] = None
    reward_per_share: Optional[float] = None
    entry_timing: Optional[EntryTiming] = None
    reasons: List[str] = field(default_factory=list)
    invalidations: List[str] = field(default_factory=list)


@dataclass
class TickerOutcome:
    ticker: str
    score: float
    bias: Bias
    outcome: Outcome
    gate_pass: bool
    gate_fail_reasons: List[str] = field(default_factory=list)
    signals: SignalValues = field(default_factory=SignalValues)
    rationale: Optional[str] = None
    position: Optional[PositionRecommendation] = None
    scalp: Optional[ScalpSuggestion] = None


@dataclass
class ScanResult:
    config: ScanConfig
    top_picks: List[TickerOutcome] = field(default_factory=list)
    watchlist: List[TickerOutcome] = field(default_factory=list)
    no_setup: List[TickerOutcome] = field(default_factory=list)
    timestamp: Optional[str] = None
