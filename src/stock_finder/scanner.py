from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .config import ScanConfig, ScanMode
from .data_providers import MarketDataProvider, NewsProvider
from .model import (
    Bias,
    EntryTiming,
    Outcome,
    PositionRecommendation,
    ScalpSuggestion,
    ScanResult,
    SignalValues,
    TickerOutcome,
)
from .utils import normalize_ticker

_VWAP_SIGNAL_LABELS: Dict[str, str] = {
    "triple_bullish":           "triple bullish alignment (VWAP + 9 EMA + MACD)",
    "overextended_long":        "overextended above VWAP — RSI > 70 with decelerating volume",
    "triple_bearish":           "triple bearish alignment (VWAP + 9 EMA + MACD)",
    "vwap_rejection":           "VWAP rejection — bearish candle with high RVOL",
    "vwap_reclaim_buy":         "VWAP reclaim — rising OBV with catalyst",
    "institutional_distribution": "institutional distribution — gap down, below VWAP, high volume",
}


class Scanner:
    def __init__(self, market_provider: MarketDataProvider, news_provider: NewsProvider):
        self.market_provider = market_provider
        self.news_provider = news_provider

    def run(self, config: ScanConfig) -> ScanResult:
        if config.mode == ScanMode.BASKET_UPDATE:
            raise ValueError(
                "ScanMode.BASKET_UPDATE does not run a market scan. "
                "Update the basket configuration and re-run with PRE_MARKET, INTRADAY, "
                "SELL_SHORT, or EXIT_LONG mode."
            )

        result = ScanResult(config=config, timestamp=datetime.now(timezone.utc).isoformat())
        outcomes = []

        sell_mode = config.mode in (ScanMode.SELL_SHORT, ScanMode.EXIT_LONG)
        trend_mode = config.mode == ScanMode.TREND_BUY

        for raw_symbol in config.basket:
            ticker = normalize_ticker(raw_symbol)
            outcome = (
                self.evaluate_sell_ticker(ticker, config)
                if sell_mode
                else self.evaluate_trend_ticker(ticker, config)
                if trend_mode
                else self.evaluate_ticker(ticker, config)
            )
            outcomes.append(outcome)

        gated = [o for o in outcomes if o.gate_pass]
        no_setup = [o for o in outcomes if not o.gate_pass]

        gated.sort(key=lambda item: item.score, reverse=True)
        top_picks = gated[: config.max_top_picks]
        watchlist = gated[config.max_top_picks : config.output_limit]

        for o in watchlist:
            o.outcome = Outcome.WATCHLIST

        result.top_picks = top_picks
        result.watchlist = watchlist
        result.no_setup = no_setup

        return result

    def evaluate_ticker(self, ticker: str, config: ScanConfig) -> TickerOutcome:
        signals = SignalValues()
        gate_fail_reasons: List[str] = []

        historical = self.market_provider.fetch_historical_ohlcv(ticker, config.historical_days, "1d")
        premarket = self.market_provider.fetch_premarket_snapshot(ticker)

        # Intraday data is only relevant during the session; skip the fetch in pre-market mode.
        intraday = (
            self.market_provider.fetch_intraday_ohlcv(ticker, config.intraday_interval)
            if config.mode == ScanMode.INTRADAY
            else pd.DataFrame()
        )

        self.populate_signals(signals, historical, intraday, premarket)

        news_items = self.news_provider.fetch_news(ticker, hours=24) if config.include_news else []
        earnings = self.news_provider.fetch_earnings_event(ticker) if config.include_news else None
        filings = self.news_provider.fetch_sec_filings(ticker) if config.include_filings else []
        analysts = self.news_provider.fetch_analyst_actions(ticker) if config.include_analyst_actions else []

        signals.news_count = len(news_items)
        signals.earnings_flag = earnings is not None
        signals.sec_filing_flag = len(filings) > 0
        signals.analyst_action = analysts[0].get("action") if analysts else None

        signals.vwap_signal = self.detect_vwap_combined_signal(signals)

        score = self.score_ticker(signals, config)
        bias = self.derive_bias(signals)

        gate_pass = self.check_gates(signals, config, gate_fail_reasons)
        rationale = self.build_rationale(ticker, signals, gate_pass, gate_fail_reasons)
        position = self.recommend_position(signals, bias, score, gate_pass, config)
        scalp = self.recommend_scalp(signals, bias, config)

        return TickerOutcome(
            ticker=ticker,
            score=score,
            bias=bias,
            outcome=Outcome.TOP_PICK if gate_pass else Outcome.NO_SETUP,
            gate_pass=gate_pass,
            gate_fail_reasons=gate_fail_reasons,
            signals=signals,
            rationale=rationale,
            position=position,
            scalp=scalp,
        )

    def populate_signals(
        self,
        signals: SignalValues,
        historical: pd.DataFrame,
        intraday: pd.DataFrame,
        premarket: Dict,
    ) -> None:
        if premarket:
            signals.last_price = self._to_float(premarket.get("last_price"))
            signals.premarket_volume = self._to_int(premarket.get("pre_market_volume"))
            pre_market_price = self._to_float(premarket.get("pre_market_price"))
            if pre_market_price is not None:
                signals.extra["pre_market_price"] = pre_market_price

        if historical.empty:
            return

        history = historical.copy()
        history.index = pd.to_datetime(history.index)
        if "Volume" in history.columns:
            avg_vol = int(history["Volume"].tail(20).mean())
            signals.avg_daily_volume = avg_vol
            signals.extra["avg_daily_volume"] = avg_vol

        if "Close" in history.columns:
            signals.extra["prev_close"] = float(history["Close"].iloc[-1])

        signals.atr = self.compute_atr(history, 14)

        intraday_today = self._slice_intraday_today(intraday)
        if not intraday_today.empty:
            prior_close = signals.extra.get("prev_close")
            self.populate_intraday_signals(signals, intraday_today, prior_close=prior_close)
        elif signals.premarket_volume and signals.avg_daily_volume and signals.avg_daily_volume > 0:
            signals.rvol = min(signals.premarket_volume / (signals.avg_daily_volume * 0.15), 5.0)
        elif signals.last_price is None and "Close" in history.columns:
            signals.last_price = float(history["Close"].iloc[-1])
            signals.extra["last_price"] = signals.last_price

    def populate_intraday_signals(
        self,
        signals: SignalValues,
        intraday: pd.DataFrame,
        prior_close: Optional[float] = None,
    ) -> None:
        intraday = intraday.copy()
        intraday.index = pd.to_datetime(intraday.index)

        if "Close" in intraday.columns:
            current_price = float(intraday["Close"].iloc[-1])
            signals.last_price = current_price
            signals.extra["last_price"] = current_price

        if "Volume" in intraday.columns:
            total_volume = int(intraday["Volume"].sum())
            if signals.avg_daily_volume and signals.avg_daily_volume > 0:
                # Time-normalize: compare current pace to what's expected at this point in the session.
                # 78 five-minute bars = full 6.5-hour session (9:30–16:00).
                # Without this, early-session RVOL is always tiny (e.g. 0.05 at 10 AM)
                # even for very active stocks, causing false gate failures.
                bars_elapsed = max(len(intraday), 1)
                session_fraction = min(bars_elapsed / 78.0, 1.0)
                expected_volume = signals.avg_daily_volume * session_fraction
                signals.rvol = min(total_volume / expected_volume, 5.0)
            signals.intraday_volume_trend = self.compute_volume_trend(intraday["Volume"])

        if "High" in intraday.columns:
            signals.session_high = round(float(intraday["High"].max()), 2)
            if len(intraday) >= 2:
                signals.prev_candle_high = round(float(intraday["High"].iloc[-2]), 2)

        if "Low" in intraday.columns:
            signals.session_low = round(float(intraday["Low"].min()), 2)
            if len(intraday) >= 2:
                signals.prev_candle_low = round(float(intraday["Low"].iloc[-2]), 2)

        if all(field in intraday.columns for field in ["High", "Low"]) and len(intraday) >= 3:
            opening_range = intraday.head(3)
            signals.opening_range_high = round(float(opening_range["High"].max()), 2)
            signals.opening_range_low = round(float(opening_range["Low"].min()), 2)

        if all(field in intraday.columns for field in ["High", "Low", "Close", "Volume"]):
            vwap = self.compute_vwap(intraday)
            signals.price_vs_vwap = self.compare_price_to_level(
                signals.last_price, vwap
            )
            if signals.last_price and vwap:
                distance = abs(signals.last_price - vwap)
                signals.vwap_distance_pct = round(distance / vwap * 100, 2)
                if signals.atr and signals.atr > 0:
                    signals.vwap_distance_atr = round(distance / signals.atr, 2)
                    if signals.vwap_distance_atr > 2.0:
                        signals.scalp_extension_state = "too_extended"
                    elif signals.vwap_distance_atr > 1.25:
                        signals.scalp_extension_state = "extended"
                    else:
                        signals.scalp_extension_state = "healthy"

        if "Close" in intraday.columns:
            close_prices = intraday["Close"]
            if len(close_prices) >= 9:
                signals.price_vs_9ema = self.compare_price_to_level(
                    signals.last_price, self.compute_ema(close_prices, 9)
                )
            if len(close_prices) >= 20:
                signals.price_vs_20ema = self.compare_price_to_level(
                    signals.last_price, self.compute_ema(close_prices, 20)
                )
            if len(close_prices) >= 14:
                signals.rsi = self.compute_rsi(close_prices, 14)
            if len(close_prices) >= 35:
                macd = self.compute_macd(close_prices)
                if macd.get("bearish") is not None:
                    signals.macd_positive = not macd["bearish"]

        if all(c in intraday.columns for c in ["Close", "Volume"]):
            signals.obv_trend_intraday = self.compute_obv_trend(
                intraday, lookback=min(12, len(intraday))
            )

        if len(intraday) >= 3:
            signals.bearish_pattern = self.detect_bearish_candle_pattern(intraday)

        if prior_close is not None and "Open" in intraday.columns:
            signals.gap_pct = self.compute_gap_pct(intraday, prior_close=prior_close)

    def compute_vwap(self, intraday: pd.DataFrame) -> float:
        typical_price = (intraday["High"] + intraday["Low"] + intraday["Close"]) / 3
        volume = intraday["Volume"]
        total_vol = volume.sum()
        if total_vol == 0:
            return float(intraday["Close"].iloc[-1])
        return float((typical_price * volume).sum() / total_vol)

    def compute_ema(self, series: pd.Series, span: int) -> float:
        return float(series.ewm(span=span, adjust=False).mean().iloc[-1])

    def compute_rsi(self, series: pd.Series, period: int) -> float:
        delta = series.diff().dropna()
        gain = delta.clip(lower=0)
        loss = -delta.clip(upper=0)
        avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean()
        rs = avg_gain.iloc[-1] / avg_loss.iloc[-1] if avg_loss.iloc[-1] != 0 else np.inf
        rsi = 100 - 100 / (1 + rs)
        return float(rsi)

    def compute_atr(self, historical: pd.DataFrame, period: int) -> Optional[float]:
        if not all(field in historical.columns for field in ["High", "Low", "Close"]):
            return None

        high = historical["High"]
        low = historical["Low"]
        close = historical["Close"]
        prev_close = close.shift(1)
        tr = pd.concat(
            [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
        ).max(axis=1)
        tail = tr.tail(period)
        return float(tail.mean()) if not tail.dropna().empty else None

    def compute_gap_pct(self, intraday: pd.DataFrame, prior_close: Optional[float] = None) -> Optional[float]:
        if "Open" not in intraday.columns or prior_close is None or prior_close == 0:
            return None

        first_open = float(intraday["Open"].iloc[0])
        return ((first_open - prior_close) / prior_close) * 100

    def compute_volume_trend(self, volume: pd.Series) -> str:
        if len(volume) < 6:
            return "flat"

        recent = volume.tail(3).mean()
        prior = volume.iloc[-6:-3].mean()
        if recent > prior * 1.1:
            return "accelerating"
        if recent < prior * 0.9:
            return "decelerating"
        return "flat"

    def compare_price_to_level(self, price: float, level: float) -> str:
        if level == 0:
            return "near"
        distance = abs(price - level) / level
        if distance < 0.005:
            return "near"
        return "above" if price > level else "below"

    def detect_vwap_combined_signal(self, signals: "SignalValues") -> Optional[str]:
        """Evaluate the six VWAP-anchored combined signals and return the highest-priority match."""
        vwap     = signals.price_vs_vwap
        ema9     = signals.price_vs_9ema
        macd_pos = signals.macd_positive
        rsi      = signals.rsi
        rvol     = signals.rvol
        vol_trend = signals.intraday_volume_trend
        obv      = signals.obv_trend_intraday
        gap      = signals.gap_pct
        pattern  = signals.bearish_pattern
        has_catalyst = bool(
            signals.earnings_flag
            or (signals.news_count and signals.news_count > 0)
            or signals.analyst_action
        )

        # Warning / bearish signals checked first so they override bullish ones
        if vwap == "below" and gap is not None and gap < -1.0 and rvol is not None and rvol > 1.5:
            return "institutional_distribution"

        if vwap == "below" and ema9 == "below" and macd_pos is False:
            return "triple_bearish"

        if vwap == "near" and pattern in ("bearish_engulfing", "shooting_star") and rvol is not None and rvol > 1.5:
            return "vwap_rejection"

        if vwap == "above" and rsi is not None and rsi > 70 and vol_trend == "decelerating":
            return "overextended_long"

        if vwap == "above" and ema9 == "above" and macd_pos is True:
            return "triple_bullish"

        if vwap in ("above", "near") and obv == "rising" and has_catalyst:
            return "vwap_reclaim_buy"

        return None

    def _slice_intraday_today(self, intraday: pd.DataFrame) -> pd.DataFrame:
        if intraday.empty:
            return intraday

        intraday = intraday.copy()
        intraday.index = pd.to_datetime(intraday.index)
        if intraday.index.tz is not None:
            intraday.index = intraday.index.tz_convert(None)

        today = intraday.index[-1].date()
        return intraday[intraday.index.date == today]

    def _to_float(self, value: Optional[object]) -> Optional[float]:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _to_int(self, value: Optional[object]) -> Optional[int]:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def score_ticker(self, signals: SignalValues, config: ScanConfig) -> float:
        volume_score = self.score_volume(signals)
        technical_score = self.score_technical(signals)
        catalyst_score = self.score_catalyst(signals)
        score = (
            volume_score * config.weights.volume
            + technical_score * config.weights.technical
            + catalyst_score * config.weights.catalyst
        )
        return round(score * 100, 1)

    def score_volume(self, signals: SignalValues) -> float:
        if signals.rvol is None:
            return 0.0
        return min(signals.rvol / 3.0, 1.0)

    def score_technical(self, signals: SignalValues) -> float:
        score = 0.0
        items = 0
        for field_name in ["price_vs_vwap", "price_vs_9ema", "price_vs_20ema"]:
            value = getattr(signals, field_name)
            if value is not None:
                items += 1
                score += 1.0 if value.lower() == "above" else 0.5 if value.lower() == "near" else 0.0
        base = score / max(items, 1)
        if signals.vwap_signal in ("triple_bullish", "vwap_reclaim_buy"):
            base = min(base + 0.25, 1.0)
        return base

    def score_catalyst(self, signals: SignalValues) -> float:
        score = 0.0
        if signals.earnings_flag:
            score += 0.4
        if signals.sec_filing_flag:
            score += 0.2
        if signals.news_count and signals.news_count > 1:
            score += 0.2
        if signals.analyst_action:
            score += 0.2
        return min(score, 1.0)

    def check_gates(self, signals: SignalValues, config: ScanConfig, reasons: List[str]) -> bool:
        passed = True
        if signals.rvol is None or signals.rvol < config.gates.min_rvol:
            passed = False
            reasons.append("RVOL below threshold")
        if signals.atr is None or signals.atr < config.gates.min_atr:
            passed = False
            reasons.append("ATR below threshold")
        if signals.avg_daily_volume is None or signals.avg_daily_volume < config.gates.min_volume:
            passed = False
            reasons.append("Average daily volume below threshold")
        if signals.last_price is None or signals.last_price < config.gates.min_price:
            passed = False
            reasons.append("Price below threshold")
        return passed

    def derive_bias(self, signals: SignalValues) -> Bias:
        bullish = sum([
            signals.price_vs_vwap == "above",
            signals.price_vs_9ema == "above",
            signals.macd_positive is True,
        ])
        bearish = sum([
            signals.price_vs_vwap == "below",
            signals.price_vs_9ema == "below",
            signals.macd_positive is False,
        ])
        if bullish >= 2:
            return Bias.LONG
        if bearish >= 2:
            return Bias.SHORT
        return Bias.NEUTRAL

    def recommend_position(
        self,
        signals: SignalValues,
        bias: Bias,
        score: float,
        gate_pass: bool,
        config: ScanConfig,
    ) -> PositionRecommendation:
        def skip(reason: str) -> PositionRecommendation:
            return PositionRecommendation(take_position=False, skip_reason=reason)

        if not gate_pass:
            return skip("Ticker did not clear minimum gates")

        if bias == Bias.NEUTRAL:
            return skip("No clear directional bias — price is mixed relative to VWAP and 9 EMA")

        if signals.vwap_signal == "overextended_long":
            return skip(
                "Overextended above VWAP — RSI > 70 with decelerating volume; tighten stop or reduce size"
            )
        if bias == Bias.LONG and signals.vwap_signal in ("triple_bearish", "institutional_distribution"):
            return skip("Strong bearish VWAP alignment — avoid longs")
        if signals.vwap_signal == "vwap_rejection" and bias == Bias.LONG:
            return skip("VWAP rejection with bearish candle and high RVOL — avoid long entry")

        if score < config.min_score_for_position:
            return skip(
                f"Score {score:.0f}/100 is below the minimum threshold "
                f"({config.min_score_for_position:.0f}) for a position"
            )

        if signals.last_price is None:
            return skip("No price data available")

        if signals.rsi is not None:
            if bias == Bias.LONG and signals.rsi > 75:
                return skip(f"RSI {signals.rsi:.0f} — overextended long, reversal risk is elevated")
            if bias == Bias.SHORT and signals.rsi < 25:
                return skip(f"RSI {signals.rsi:.0f} — overextended short, reversal risk is elevated")

        entry = round(signals.last_price, 2)
        # Fall back to 1 % of price if ATR is unavailable (pre-market edge case)
        atr = signals.atr if signals.atr else entry * 0.01
        stop_distance = round(atr * config.stop_atr_multiplier, 2)

        if bias == Bias.LONG:
            stop_loss = round(entry - stop_distance, 2)
            target = round(entry + stop_distance * config.reward_ratio, 2)
        else:
            stop_loss = round(entry + stop_distance, 2)
            target = round(entry - stop_distance * config.reward_ratio, 2)

        risk_per_share = round(abs(entry - stop_loss), 2)
        reward_per_share = round(abs(target - entry), 2)

        return PositionRecommendation(
            take_position=True,
            direction=bias.value,
            entry=entry,
            stop_loss=stop_loss,
            target=target,
            risk_per_share=risk_per_share,
            reward_per_share=reward_per_share,
            risk_reward_ratio=config.reward_ratio,
        )

    def recommend_scalp(
        self,
        signals: SignalValues,
        bias: Bias,
        config: ScanConfig,
    ) -> ScalpSuggestion:
        reasons: List[str] = []
        invalidations: List[str] = []
        score = 0.0

        rvol = signals.rvol or 0.0
        if rvol >= 3.0:
            score += 30
            reasons.append(f"RVOL {rvol:.1f}x confirms heavy participation")
        # The middle tier must sit above 1.0x: a caller may set min_rvol=0.5, and using
        # it directly here gave below-average volume 20 points (and made the 1.0x
        # tier unreachable).
        elif rvol >= max(config.gates.min_rvol, 1.5):
            score += 20
            reasons.append(f"RVOL {rvol:.1f}x clears volume threshold")
        elif rvol >= 1.0:
            score += 8
            reasons.append(f"RVOL {rvol:.1f}x is only moderate")
        else:
            invalidations.append("Volume is not elevated enough for a clean scalp")

        if signals.intraday_volume_trend == "accelerating":
            score += 15
            reasons.append("intraday volume is accelerating")
        elif signals.intraday_volume_trend == "decelerating":
            score -= 10
            invalidations.append("volume is decelerating")

        if bias == Bias.LONG:
            if signals.price_vs_vwap == "above":
                score += 15
                reasons.append("price is above VWAP")
            elif signals.price_vs_vwap == "near":
                score += 8
                reasons.append("price is near VWAP")
            else:
                invalidations.append("long scalp loses quality below VWAP")

            if signals.price_vs_9ema == "above":
                score += 10
                reasons.append("price is above 9 EMA")
            elif signals.price_vs_9ema == "below":
                invalidations.append("price is below 9 EMA")

        elif bias == Bias.SHORT:
            if signals.price_vs_vwap == "below":
                score += 15
                reasons.append("price is below VWAP")
            elif signals.price_vs_vwap == "near":
                score += 8
                reasons.append("price is near VWAP")
            else:
                invalidations.append("short scalp loses quality above VWAP")

            if signals.price_vs_9ema == "below" or signals.price_vs_9ema_d == "below":
                score += 10
                reasons.append("price is below 9 EMA")
            elif signals.price_vs_9ema == "above":
                invalidations.append("price is above 9 EMA")

        else:
            invalidations.append("no clear directional bias")

        if signals.vwap_signal in ("triple_bullish", "vwap_reclaim_buy", "triple_bearish", "vwap_rejection"):
            score += 15
            reasons.append(_VWAP_SIGNAL_LABELS.get(signals.vwap_signal, signals.vwap_signal))
        elif signals.vwap_signal == "overextended_long":
            score -= 15
            invalidations.append("overextended above VWAP")
        elif signals.vwap_signal == "institutional_distribution":
            score += 12 if bias == Bias.SHORT else -15
            reasons.append(_VWAP_SIGNAL_LABELS.get(signals.vwap_signal, signals.vwap_signal))

        if signals.gap_pct is not None:
            gap = abs(signals.gap_pct)
            if 0.5 <= gap <= 5.0:
                score += 10
                reasons.append(f"gap {signals.gap_pct:+.1f}% creates price displacement")
            elif gap > 8.0:
                score -= 8
                invalidations.append("gap is extended and reversal risk is elevated")

        if signals.atr and signals.last_price:
            atr_pct = signals.atr / signals.last_price * 100
            if 0.5 <= atr_pct <= 8.0:
                score += 5
                reasons.append(f"ATR is {atr_pct:.1f}% of price")
            elif atr_pct > 12.0:
                score -= 8
                invalidations.append("ATR is too wide for tight scalp risk")

        if signals.scalp_extension_state == "healthy":
            score += 8
            if signals.vwap_distance_atr is not None:
                reasons.append(f"VWAP distance is healthy ({signals.vwap_distance_atr:.1f} ATR)")
        elif signals.scalp_extension_state == "extended":
            score -= 8
            invalidations.append("price is extended from VWAP")
        elif signals.scalp_extension_state == "too_extended":
            score -= 18
            invalidations.append("price is too extended from VWAP")

        score = round(max(0.0, min(score, 100.0)), 1)
        if score >= 70 and bias != Bias.NEUTRAL:
            action = "scalp_candidate"
            confidence = "high"
        elif score >= 50 and bias != Bias.NEUTRAL:
            action = "watch_for_trigger"
            confidence = "medium"
        else:
            action = "skip"
            confidence = "low"

        entry = round(signals.last_price, 2) if signals.last_price is not None else None
        atr = signals.atr if signals.atr else (entry * 0.01 if entry else None)
        stop = target = risk = reward = None
        entry_zone = None
        direction = bias.value if bias != Bias.NEUTRAL else None

        if entry is not None and atr is not None and direction is not None:
            stop_distance = max(round(atr * 0.35, 2), 0.01)
            target_distance = round(stop_distance * 1.5, 2)
            entry_zone = f"${entry:.2f} +/- ${max(round(stop_distance * 0.25, 2), 0.01):.2f}"
            if bias == Bias.LONG:
                stop = round(entry - stop_distance, 2)
                target = round(entry + target_distance, 2)
                invalidations.append("breaks below VWAP or scalp stop")
            else:
                stop = round(entry + stop_distance, 2)
                target = round(entry - target_distance, 2)
                invalidations.append("reclaims VWAP or scalp stop")
            risk = round(abs(entry - stop), 2)
            reward = round(abs(target - entry), 2)

        entry_timing = self.build_scalp_entry_timing(
            signals=signals,
            bias=bias,
            score=score,
            action=action,
            entry=entry,
            stop=stop,
            risk_per_share=risk,
            invalidations=invalidations,
        )

        return ScalpSuggestion(
            score=score,
            action=action,
            direction=direction,
            confidence=confidence,
            entry_zone=entry_zone,
            stop=stop,
            target=target,
            risk_per_share=risk,
            reward_per_share=reward,
            entry_timing=entry_timing,
            reasons=reasons[:5],
            invalidations=invalidations[:4],
        )

    def build_scalp_entry_timing(
        self,
        signals: SignalValues,
        bias: Bias,
        score: float,
        action: str,
        entry: Optional[float],
        stop: Optional[float],
        risk_per_share: Optional[float],
        invalidations: List[str],
    ) -> EntryTiming:
        if bias == Bias.NEUTRAL or entry is None:
            return EntryTiming(
                state="invalidated",
                trigger="No entry until a clear long or short bias forms.",
                avoid_reason="No directional bias",
            )

        rvol = signals.rvol or 0.0
        volume_ok = rvol >= 3.0 or signals.intraday_volume_trend == "accelerating"
        volume_fading = signals.intraday_volume_trend == "decelerating"
        overextended_long = bias == Bias.LONG and (
            signals.vwap_signal == "overextended_long" or (signals.rsi is not None and signals.rsi > 75)
        )
        overextended_short = bias == Bias.SHORT and signals.rsi is not None and signals.rsi < 25
        overextended = (
            overextended_long
            or overextended_short
            or signals.scalp_extension_state in ("extended", "too_extended")
        )
        side_ok = (
            bias == Bias.LONG
            and signals.price_vs_vwap in ("above", "near")
            and signals.price_vs_9ema in ("above", "near")
        ) or (
            bias == Bias.SHORT
            and signals.price_vs_vwap in ("below", "near")
            and (signals.price_vs_9ema in ("below", "near") or signals.price_vs_9ema_d == "below")
        )

        trigger_offset = max(round((risk_per_share or entry * 0.003) * 0.25, 2), 0.01)
        if bias == Bias.LONG:
            trigger_base = signals.prev_candle_high or signals.opening_range_high or entry
            trigger_price = round(max(trigger_base, entry + trigger_offset), 2)
            trigger_confirmed = entry >= trigger_price or (
                signals.session_high is not None and entry >= signals.session_high
            )
            trigger_phrase = f"break above ${trigger_price:.2f}"
        else:
            trigger_base = signals.prev_candle_low or signals.opening_range_low or entry
            trigger_price = round(min(trigger_base, entry - trigger_offset), 2)
            trigger_confirmed = entry <= trigger_price or (
                signals.session_low is not None and entry <= signals.session_low
            )
            trigger_phrase = f"break below ${trigger_price:.2f}"
        last_valid_price = stop

        if overextended:
            reason = "Move is overextended for a scalp entry"
            if signals.scalp_extension_state in ("extended", "too_extended"):
                reason = "Price is extended from VWAP"
            return EntryTiming(
                state="avoid_late",
                trigger="Do not chase; wait for a VWAP/9 EMA reset and fresh volume expansion.",
                expires_in_minutes=3,
                avoid_reason=reason,
                trigger_price=trigger_price,
                last_valid_price=last_valid_price,
            )

        if volume_fading:
            return EntryTiming(
                state="avoid_late",
                trigger="Wait for volume to re-accelerate before entering.",
                expires_in_minutes=3,
                avoid_reason="Volume is decelerating",
                trigger_price=trigger_price,
                last_valid_price=last_valid_price,
            )

        if action == "skip" or not side_ok:
            reason = invalidations[0] if invalidations else "Setup has not confirmed"
            return EntryTiming(
                state="invalidated" if action == "skip" else "wait_for_trigger",
                trigger="Wait for price to reclaim the correct VWAP/9 EMA side.",
                expires_in_minutes=5,
                avoid_reason=reason,
                trigger_price=trigger_price,
                last_valid_price=last_valid_price,
            )

        if score >= 70 and volume_ok:
            direction_word = "above" if bias == Bias.LONG else "below"
            if trigger_confirmed:
                return EntryTiming(
                    state="enter_now",
                    trigger=(
                        f"Enter only while price holds {direction_word} VWAP/9 EMA after a confirmed "
                        f"{trigger_phrase} with RVOL >= 3.0x or accelerating volume."
                    ),
                    expires_in_minutes=5,
                    trigger_price=trigger_price,
                    last_valid_price=last_valid_price,
                )
            return EntryTiming(
                state="wait_for_trigger",
                trigger=f"Wait for a clean {trigger_phrase} with volume expanding.",
                expires_in_minutes=5,
                trigger_price=trigger_price,
                last_valid_price=last_valid_price,
            )

        direction_word = "above" if bias == Bias.LONG else "below"
        return EntryTiming(
            state="wait_for_trigger",
            trigger=f"Wait for price to hold {direction_word} VWAP/9 EMA, then {trigger_phrase} with volume expanding.",
            expires_in_minutes=5,
            trigger_price=trigger_price,
            last_valid_price=last_valid_price,
        )

    # ── Sell / Short analysis ─────────────────────────────────────────────────

    def compute_macd(self, series: pd.Series, fast: int = 12, slow: int = 26, signal_span: int = 9) -> Dict:
        if len(series) < slow + signal_span:
            return {"bearish": None}
        ema_fast = series.ewm(span=fast, adjust=False).mean()
        ema_slow = series.ewm(span=slow, adjust=False).mean()
        macd_line = ema_fast - ema_slow
        signal_line = macd_line.ewm(span=signal_span, adjust=False).mean()
        return {
            "macd": float(macd_line.iloc[-1]),
            "signal": float(signal_line.iloc[-1]),
            "histogram": float((macd_line - signal_line).iloc[-1]),
            "bearish": bool(macd_line.iloc[-1] < signal_line.iloc[-1]),
        }

    def compute_sma(self, series: pd.Series, period: int) -> Optional[float]:
        if len(series) < period:
            return None
        return float(series.tail(period).mean())

    def compute_obv_trend(self, historical: pd.DataFrame, lookback: int = 20) -> str:
        if not all(c in historical.columns for c in ["Close", "Volume"]):
            return "unknown"
        close = historical["Close"]
        volume = historical["Volume"]
        direction = np.sign(close.diff().fillna(0))
        obv = (direction * volume).cumsum()
        tail = obv.tail(lookback)
        if len(tail) < 5:
            return "unknown"
        mid = len(tail) // 2
        first_half = float(tail.iloc[:mid].mean())
        second_half = float(tail.iloc[mid:].mean())
        if abs(first_half) < 1:
            return "flat"
        change = (second_half - first_half) / abs(first_half)
        if change < -0.05:
            return "declining"
        if change > 0.05:
            return "rising"
        return "flat"

    def compute_adx(self, historical: pd.DataFrame, period: int = 14) -> Dict:
        if not all(c in historical.columns for c in ["High", "Low", "Close"]) or len(historical) < period * 2:
            return {"adx": None, "bearish": None}
        high = historical["High"]
        low = historical["Low"]
        close = historical["Close"]
        prev_close = close.shift(1)
        tr = pd.concat(
            [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
        ).max(axis=1)
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = pd.Series(
            np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=high.index
        )
        minus_dm = pd.Series(
            np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=low.index
        )
        atr_s = tr.ewm(span=period, adjust=False).mean()
        plus_di = 100 * plus_dm.ewm(span=period, adjust=False).mean() / atr_s.replace(0, np.nan)
        minus_di = 100 * minus_dm.ewm(span=period, adjust=False).mean() / atr_s.replace(0, np.nan)
        di_sum = (plus_di + minus_di).replace(0, np.nan)
        dx = 100 * (plus_di - minus_di).abs() / di_sum
        adx = dx.ewm(span=period, adjust=False).mean()
        adx_val = float(adx.iloc[-1]) if not np.isnan(adx.iloc[-1]) else 0.0
        plus_val = float(plus_di.iloc[-1]) if not np.isnan(plus_di.iloc[-1]) else 0.0
        minus_val = float(minus_di.iloc[-1]) if not np.isnan(minus_di.iloc[-1]) else 0.0
        return {
            "adx": adx_val,
            "plus_di": plus_val,
            "minus_di": minus_val,
            "bearish": bool(adx_val > 25 and minus_val > plus_val),
        }

    def detect_lower_highs(self, historical: pd.DataFrame, lookback: int = 20) -> bool:
        if "High" not in historical.columns or len(historical) < lookback:
            return False
        highs = historical["High"].tail(lookback).values
        peaks = [
            highs[i]
            for i in range(1, len(highs) - 1)
            if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]
        ]
        return len(peaks) >= 2 and peaks[-1] < peaks[-2]

    def detect_volume_distribution(self, historical: pd.DataFrame, lookback: int = 20) -> bool:
        if not all(c in historical.columns for c in ["Close", "Volume"]):
            return False
        tail = historical.tail(lookback)
        returns = tail["Close"].pct_change()
        volume = tail["Volume"]
        down_vol = float(volume[returns < 0].mean()) if (returns < 0).any() else 0.0
        up_vol = float(volume[returns > 0].mean()) if (returns > 0).any() else 0.0
        return up_vol > 0 and down_vol > up_vol * 1.1

    def detect_bearish_candle_pattern(self, historical: pd.DataFrame) -> Optional[str]:
        if not all(c in historical.columns for c in ["Open", "High", "Low", "Close"]):
            return None
        if len(historical) < 3:
            return None
        last3 = historical.tail(3)
        o = last3["Open"].values
        h = last3["High"].values
        l = last3["Low"].values
        c = last3["Close"].values

        body = abs(c[-1] - o[-1])
        upper_wick = h[-1] - max(c[-1], o[-1])
        lower_wick = min(c[-1], o[-1]) - l[-1]
        if body > 0 and upper_wick >= 2 * body and lower_wick < body:
            return "shooting_star"

        if c[-2] > o[-2] and c[-1] < o[-1] and o[-1] >= c[-2] and c[-1] <= o[-2]:
            return "bearish_engulfing"

        if (
            c[-3] > o[-3]
            and abs(c[-2] - o[-2]) < abs(c[-3] - o[-3]) * 0.3
            and c[-1] < o[-1]
            and c[-1] < (o[-3] + c[-3]) / 2
        ):
            return "evening_star"

        price_range = h[-1] - l[-1]
        if price_range > 0 and body / price_range < 0.1 and upper_wick > 0 and lower_wick > 0:
            return "doji"

        return None

    def populate_sell_signals(
        self,
        signals: SignalValues,
        historical: pd.DataFrame,
        premarket: Dict,
        scenario: str,
    ) -> None:
        signals.sell_scenario = scenario

        if premarket:
            signals.last_price = self._to_float(premarket.get("last_price"))
            signals.premarket_volume = self._to_int(premarket.get("pre_market_volume"))

        if historical.empty or "Close" not in historical.columns:
            return

        history = historical.copy()
        history.index = pd.to_datetime(history.index)

        signals.atr = self.compute_atr(history, 14)

        if "Volume" in history.columns:
            avg_vol = int(history["Volume"].tail(20).mean())
            signals.avg_daily_volume = avg_vol

        if signals.last_price is None:
            signals.last_price = float(history["Close"].iloc[-1])

        # RVOL approximation: pre-market vol vs avg (pre-market ≈ 15% of daily)
        if signals.premarket_volume and signals.avg_daily_volume and signals.avg_daily_volume > 0:
            signals.rvol = min(signals.premarket_volume / (signals.avg_daily_volume * 0.15), 5.0)
        elif signals.rvol is None:
            signals.rvol = 1.0  # assume neutral so gate doesn't block on missing data

        close = history["Close"]

        # Daily EMAs
        if len(close) >= 9:
            signals.price_vs_9ema_d = self.compare_price_to_level(
                signals.last_price, self.compute_ema(close, 9)
            )
        if len(close) >= 20:
            signals.price_vs_20ema_d = self.compare_price_to_level(
                signals.last_price, self.compute_ema(close, 20)
            )

        # SMAs
        sma50 = self.compute_sma(close, 50)
        if sma50 and signals.last_price:
            signals.price_vs_50sma = self.compare_price_to_level(signals.last_price, sma50)
        sma200 = self.compute_sma(close, 200)
        if sma200 and signals.last_price:
            signals.price_vs_200sma = self.compare_price_to_level(signals.last_price, sma200)
        if sma50 and sma200:
            signals.death_cross = bool(sma50 < sma200)

        # MACD
        macd_data = self.compute_macd(close)
        signals.macd_bearish = macd_data.get("bearish")

        # RSI (daily 14-period)
        if len(close) >= 14:
            signals.rsi = self.compute_rsi(close, 14)
            signals.rsi_bearish = bool(signals.rsi < 50)

        # OBV trend
        signals.obv_trend = self.compute_obv_trend(history)

        # ADX
        adx_data = self.compute_adx(history)
        signals.adx_bearish = adx_data.get("bearish")

        # Structure
        signals.lower_highs = self.detect_lower_highs(history)
        signals.volume_distribution = self.detect_volume_distribution(history)
        signals.bearish_pattern = self.detect_bearish_candle_pattern(history)

    def score_sell_checklist(self, signals: SignalValues) -> tuple:
        """Return (count, conviction) where conviction is 'high'/'moderate'/'skip'."""
        count = 0

        # 1. Price below 9 EMA and 20 EMA on daily
        if signals.price_vs_9ema_d == "below" and signals.price_vs_20ema_d == "below":
            count += 1

        # 2. MACD negative / crossed bearish
        if signals.macd_bearish:
            count += 1

        # 3. RSI below 50
        if signals.rsi_bearish:
            count += 1

        # 4. Higher volume on down days (distribution)
        if signals.volume_distribution:
            count += 1

        # 5. OBV trending down
        if signals.obv_trend == "declining":
            count += 1

        # 6. Key support broken (50 SMA as proxy)
        if signals.price_vs_50sma == "below":
            count += 1

        # 7. Lower highs forming on daily
        if signals.lower_highs:
            count += 1

        # 8. Bearish catalyst (news, earnings, analyst downgrade)
        if signals.earnings_flag or (signals.news_count and signals.news_count > 0) or signals.analyst_action:
            count += 1

        # 9. Trend strength confirmed (ADX bearish with -DI > +DI)
        if signals.adx_bearish:
            count += 1

        # 10. Bearish candle pattern at top
        if signals.bearish_pattern:
            count += 1

        if count >= 6:
            conviction = "high"
        elif count >= 4:
            conviction = "moderate"
        else:
            conviction = "skip"

        return count, conviction

    def evaluate_sell_ticker(self, ticker: str, config: ScanConfig) -> "TickerOutcome":
        signals = SignalValues()
        gate_fail_reasons: List[str] = []

        # 200 SMA needs 200 trading days ≈ 290 calendar days
        sell_days = max(config.historical_days, 300)
        historical = self.market_provider.fetch_historical_ohlcv(ticker, sell_days, "1d")
        premarket = self.market_provider.fetch_premarket_snapshot(ticker)
        scenario = "short_sell" if config.mode == ScanMode.SELL_SHORT else "exit_long"

        self.populate_sell_signals(signals, historical, premarket, scenario)

        news_items = self.news_provider.fetch_news(ticker, hours=24) if config.include_news else []
        earnings = self.news_provider.fetch_earnings_event(ticker) if config.include_news else None
        analysts = self.news_provider.fetch_analyst_actions(ticker) if config.include_analyst_actions else []

        signals.news_count = len(news_items)
        signals.earnings_flag = earnings is not None
        signals.analyst_action = analysts[0].get("action") if analysts else None

        if signals.price_vs_9ema_d == "below" and signals.macd_bearish is True and signals.rsi_bearish is True:
            signals.vwap_signal = "triple_bearish"
        elif signals.volume_distribution and signals.obv_trend == "declining":
            signals.vwap_signal = "institutional_distribution"

        checklist_count, conviction = self.score_sell_checklist(signals)
        signals.sell_checklist_count = checklist_count
        signals.sell_conviction = conviction

        gate_pass = self.check_gates(signals, config, gate_fail_reasons)
        if gate_pass and conviction == "skip":
            gate_fail_reasons.append(f"Low sell conviction ({checklist_count}/10 signals — need 4+)")
            gate_pass = False

        score = round(checklist_count * 10.0, 1)
        bias = Bias.SHORT
        rationale = self.build_sell_rationale(ticker, signals, gate_pass, gate_fail_reasons)
        position = self.recommend_position(signals, bias, score, gate_pass, config)
        scalp = self.recommend_scalp(signals, bias, config)

        return TickerOutcome(
            ticker=ticker,
            score=score,
            bias=bias,
            outcome=Outcome.TOP_PICK if gate_pass else Outcome.NO_SETUP,
            gate_pass=gate_pass,
            gate_fail_reasons=gate_fail_reasons,
            signals=signals,
            rationale=rationale,
            position=position,
            scalp=scalp,
        )

    def build_sell_rationale(
        self,
        ticker: str,
        signals: SignalValues,
        gate_pass: bool,
        gate_fail_reasons: List[str],
    ) -> str:
        if not gate_pass:
            reasons_text = "; ".join(gate_fail_reasons).lower() if gate_fail_reasons else "unknown"
            return "Did not qualify: " + reasons_text + "."

        active: List[str] = []
        if signals.vwap_signal:
            active.append(_VWAP_SIGNAL_LABELS.get(signals.vwap_signal, signals.vwap_signal))
        if signals.price_vs_9ema_d == "below" and signals.price_vs_20ema_d == "below":
            active.append("below 9/20 EMA")
        if signals.macd_bearish:
            active.append("MACD bearish cross")
        if signals.rsi_bearish and signals.rsi is not None:
            active.append(f"RSI {signals.rsi:.0f} (<50)")
        if signals.volume_distribution:
            active.append("distribution volume")
        if signals.obv_trend == "declining":
            active.append("OBV declining")
        if signals.price_vs_50sma == "below":
            active.append("below 50 SMA")
        if signals.lower_highs:
            active.append("lower highs")
        if signals.adx_bearish:
            active.append("ADX bearish trend")
        if signals.bearish_pattern:
            active.append(f"{signals.bearish_pattern.replace('_', ' ')}")
        if signals.earnings_flag:
            active.append("earnings catalyst")
        if signals.analyst_action:
            active.append(f"analyst: {signals.analyst_action}")

        conviction_label = {"high": "HIGH conviction", "moderate": "MODERATE conviction"}.get(
            signals.sell_conviction or "", ""
        )
        prefix = f"{conviction_label} — " if conviction_label else ""
        return prefix + ("; ".join(active) + "." if active else "Sell signals present.")

    # ── End sell analysis ─────────────────────────────────────────────────────

    def build_rationale(
        self,
        ticker: str,
        signals: SignalValues,
        gate_pass: bool,
        gate_fail_reasons: List[str],
    ) -> str:
        if not gate_pass:
            reasons_text = "; ".join(gate_fail_reasons).lower() if gate_fail_reasons else "unknown"
            return "Ticker did not clear minimum gates: " + reasons_text + "."

        parts = []
        if signals.vwap_signal:
            parts.append(_VWAP_SIGNAL_LABELS.get(signals.vwap_signal, signals.vwap_signal))
        if signals.gap_pct is not None:
            parts.append(f"gap {signals.gap_pct:+.1f}%")
        if signals.rvol is not None:
            parts.append(f"RVOL {signals.rvol:.1f}x")
        if signals.price_vs_vwap:
            parts.append(f"{signals.price_vs_vwap} VWAP")
        if signals.price_vs_9ema:
            parts.append(f"{signals.price_vs_9ema} 9 EMA")
        if signals.price_vs_20ema:
            parts.append(f"{signals.price_vs_20ema} 20 EMA")
        if signals.news_count:
            parts.append(f"{signals.news_count} recent headlines")
        if signals.earnings_flag:
            parts.append("earnings catalyst")
        if signals.analyst_action:
            parts.append(f"analyst action: {signals.analyst_action}")

        if not parts:
            return "Opportunity score is based on volume, technicals, and catalysts."
        return "; ".join(parts) + "."

    # ── Trend identification ───────────────────────────────────────────────────

    def classify_ma_stack(
        self,
        price: float,
        ema9: Optional[float],
        ema20: Optional[float],
        sma50: Optional[float],
        sma200: Optional[float],
    ) -> str:
        if ema20 is None or sma50 is None:
            return "tangled"
        if price > ema20 and ema20 > sma50 and (sma200 is None or sma50 > sma200) and ema9 and price > ema9 and ema9 > ema20:
            return "full_stack"
        if price > ema20 and ema20 > sma50:
            return "partial"
        if price < ema20 and ema20 < sma50 and (sma200 is None or sma50 < sma200):
            return "bearish"
        return "tangled"

    def compute_sma_slope(self, series: pd.Series, period: int, lookback: int = 10) -> str:
        if len(series) < period + lookback:
            return "flat"
        current_sma = float(series.tail(period).mean())
        prior_sma = float(series.iloc[-(period + lookback):-lookback].mean())
        if prior_sma == 0:
            return "flat"
        change_pct = (current_sma - prior_sma) / abs(prior_sma) * 100
        if change_pct > 0.5:
            return "rising"
        if change_pct < -0.5:
            return "declining"
        return "flat"

    def compute_rs_momentum(self, close: pd.Series) -> float:
        lookback = min(252, len(close) - 1)
        if lookback < 60:
            return 0.0
        base_price = float(close.iloc[-lookback])
        current_price = float(close.iloc[-1])
        if base_price == 0:
            return 0.0
        return round((current_price - base_price) / base_price * 100, 1)

    def detect_flat_base(self, hist: pd.DataFrame) -> Dict:
        result: Dict = {"base_weeks": None, "volume_contraction": None, "base_high": None, "base_low": None}
        if "Close" not in hist.columns or len(hist) < 15:
            return result

        best_weeks = 0
        best_range = float("inf")
        for weeks in range(3, 9):
            bars = weeks * 5
            if len(hist) < bars:
                continue
            window = hist.tail(bars)["Close"]
            high_val = float(window.max())
            low_val = float(window.min())
            if low_val == 0:
                continue
            rng = (high_val - low_val) / low_val
            if rng < 0.15 and rng < best_range:
                best_range = rng
                best_weeks = weeks
                result["base_high"] = round(high_val, 2)
                result["base_low"] = round(low_val, 2)

        if best_weeks == 0:
            return result

        result["base_weeks"] = best_weeks
        bars = best_weeks * 5
        if "Volume" in hist.columns and bars >= 10:
            base_vol = hist["Volume"].tail(bars)
            mid = len(base_vol) // 2
            early_avg = float(base_vol.iloc[:mid].mean())
            recent_avg = float(base_vol.iloc[mid:].mean())
            result["volume_contraction"] = bool(recent_avg < early_avg * 0.85)
        return result

    def detect_trend_breakout(self, hist: pd.DataFrame, base_high: float) -> Dict:
        result: Dict = {"detected": False, "vol_ratio": None}
        if "Close" not in hist.columns or len(hist) < 21:
            return result
        last_close = float(hist["Close"].iloc[-1])
        if last_close <= base_high:
            return result
        if "Volume" not in hist.columns:
            result["detected"] = True
            return result
        avg_vol = float(hist["Volume"].tail(21).iloc[:-1].mean())
        today_vol = float(hist["Volume"].iloc[-1])
        if avg_vol > 0:
            vol_ratio = round(today_vol / avg_vol, 2)
            result["vol_ratio"] = vol_ratio
            result["detected"] = vol_ratio >= 1.5
        return result

    def classify_trend_phase(self, signals: "SignalValues") -> str:
        adx = signals.adx or 0.0
        di_plus = signals.di_plus or 0.0
        di_minus = signals.di_minus or 0.0

        if (adx > 25
                and di_plus > di_minus
                and signals.ma_stack in ("full_stack", "partial")
                and signals.price_vs_200sma != "below"):
            return "established"

        if (signals.breakout_detected is True
                or (signals.base_weeks and signals.base_weeks >= 3 and signals.fifty_sma_slope == "rising")
                or (15 <= adx <= 28 and di_plus > di_minus and signals.fifty_sma_slope == "rising")):
            return "early"

        return "none"

    def score_trend_checklist(self, signals: "SignalValues") -> int:
        count = 0

        # 1. MA structure: partial stack minimum
        if signals.ma_stack in ("full_stack", "partial"):
            count += 1

        # 2. Price above 200 SMA
        if signals.price_vs_200sma in ("above", "near"):
            count += 1

        # 3. ADX > 20 with +DI > -DI
        if (signals.adx or 0) > 20 and (signals.di_plus or 0) > (signals.di_minus or 0):
            count += 1

        # 4. MACD bullish
        if signals.macd_positive is True:
            count += 1

        # 5. RSI 40-70 (healthy momentum)
        if signals.rsi is not None and 40 <= signals.rsi <= 70:
            count += 1

        # 6. OBV rising (accumulation)
        if signals.obv_trend == "rising":
            count += 1

        # 7. 12-month RS momentum > 5%
        if (signals.rs_momentum or 0) > 5:
            count += 1

        # 8. Flat base with volume contraction
        if (signals.base_weeks or 0) >= 3 and signals.volume_contraction:
            count += 1

        # 9. 50 SMA slope rising
        if signals.fifty_sma_slope == "rising":
            count += 1

        # 10. Breakout on volume OR early developing trend
        if signals.breakout_detected:
            count += 1
        elif (signals.adx or 0) >= 15 and signals.fifty_sma_slope == "rising":
            count += 1

        return count

    def populate_trend_signals(
        self,
        signals: "SignalValues",
        historical: pd.DataFrame,
        premarket: Dict,
    ) -> None:
        if premarket:
            signals.last_price = self._to_float(premarket.get("last_price"))
            signals.premarket_volume = self._to_int(premarket.get("pre_market_volume"))

        if historical.empty or "Close" not in historical.columns:
            return

        hist = historical.copy()
        hist.index = pd.to_datetime(hist.index)
        close = hist["Close"]

        if signals.last_price is None:
            signals.last_price = float(close.iloc[-1])

        if "Volume" in hist.columns:
            signals.avg_daily_volume = int(hist["Volume"].tail(20).mean())

        signals.atr = self.compute_atr(hist, 14)

        last_price = signals.last_price
        ema9_val  = self.compute_ema(close, 9)  if len(close) >= 9  else None
        ema20_val = self.compute_ema(close, 20) if len(close) >= 20 else None
        sma50_val = self.compute_sma(close, 50)
        sma200_val = self.compute_sma(close, 200)

        if ema9_val:
            signals.price_vs_9ema = self.compare_price_to_level(last_price, ema9_val)
        if ema20_val:
            signals.price_vs_20ema = self.compare_price_to_level(last_price, ema20_val)
        if sma50_val:
            signals.price_vs_50sma = self.compare_price_to_level(last_price, sma50_val)
        if sma200_val:
            signals.price_vs_200sma = self.compare_price_to_level(last_price, sma200_val)

        signals.ma_stack = self.classify_ma_stack(last_price, ema9_val, ema20_val, sma50_val, sma200_val)

        if len(close) >= 60:
            signals.fifty_sma_slope = self.compute_sma_slope(close, 50, lookback=10)

        adx_data = self.compute_adx(hist)
        if adx_data.get("adx") is not None:
            signals.adx = adx_data["adx"]
            signals.di_plus = adx_data["plus_di"]
            signals.di_minus = adx_data["minus_di"]

        if len(close) >= 14:
            signals.rsi = self.compute_rsi(close, 14)

        macd_data = self.compute_macd(close)
        if macd_data.get("bearish") is not None:
            signals.macd_positive = not macd_data["bearish"]

        signals.obv_trend = self.compute_obv_trend(hist, lookback=20)

        if len(close) >= 60:
            signals.rs_momentum = self.compute_rs_momentum(close)

        base_info = self.detect_flat_base(hist)
        signals.base_weeks = base_info.get("base_weeks")
        signals.volume_contraction = base_info.get("volume_contraction")

        if base_info.get("base_high") is not None:
            bo = self.detect_trend_breakout(hist, base_info["base_high"])
            signals.breakout_detected = bo.get("detected")
            signals.breakout_vol_ratio = bo.get("vol_ratio")

        signals.trend_phase = self.classify_trend_phase(signals)

    def evaluate_trend_ticker(self, ticker: str, config: ScanConfig) -> "TickerOutcome":
        signals = SignalValues()
        gate_fail_reasons: List[str] = []

        hist_days = max(config.historical_days, 310)
        historical = self.market_provider.fetch_historical_ohlcv(ticker, hist_days, "1d")
        premarket = self.market_provider.fetch_premarket_snapshot(ticker)

        self.populate_trend_signals(signals, historical, premarket)

        news_items = self.news_provider.fetch_news(ticker, hours=24) if config.include_news else []
        earnings = self.news_provider.fetch_earnings_event(ticker) if config.include_news else None
        analysts = self.news_provider.fetch_analyst_actions(ticker) if config.include_analyst_actions else []
        signals.news_count = len(news_items)
        signals.earnings_flag = earnings is not None
        signals.analyst_action = analysts[0].get("action") if analysts else None

        checklist_count = self.score_trend_checklist(signals)
        signals.trend_checklist_score = checklist_count
        score = round(checklist_count * 10.0, 1)

        if signals.avg_daily_volume is None or signals.avg_daily_volume < config.gates.min_volume:
            gate_fail_reasons.append("Average daily volume below threshold")
        if signals.last_price is None or signals.last_price < config.gates.min_price:
            gate_fail_reasons.append("Price below threshold")
        if signals.trend_phase == "none":
            gate_fail_reasons.append("No trend — MA structure tangled or declining")
        if checklist_count < 3:
            gate_fail_reasons.append(f"Low trend conviction ({checklist_count}/10 — need 3+)")

        gate_pass = len(gate_fail_reasons) == 0
        rationale = self.build_trend_rationale(ticker, signals, gate_pass, gate_fail_reasons)
        position = self.recommend_trend_position(signals, score, gate_pass, config)
        scalp = self.recommend_scalp(signals, Bias.LONG, config)

        return TickerOutcome(
            ticker=ticker,
            score=score,
            bias=Bias.LONG,
            outcome=Outcome.TOP_PICK if gate_pass else Outcome.NO_SETUP,
            gate_pass=gate_pass,
            gate_fail_reasons=gate_fail_reasons,
            signals=signals,
            rationale=rationale,
            position=position,
            scalp=scalp,
        )

    def build_trend_rationale(
        self,
        ticker: str,
        signals: "SignalValues",
        gate_pass: bool,
        gate_fail_reasons: List[str],
    ) -> str:
        if not gate_pass:
            return "Did not qualify: " + "; ".join(gate_fail_reasons).lower() + "."

        phase = signals.trend_phase or "none"
        parts: List[str] = []

        if phase == "established":
            stack_label = (signals.ma_stack or "").replace("_", " ")
            parts.append(f"Established {stack_label} uptrend")
            if signals.adx:
                parts.append(f"ADX {signals.adx:.0f}")
        elif phase == "early":
            if signals.breakout_detected:
                bp = f"Breakout above {signals.base_weeks}w base"
                if signals.breakout_vol_ratio:
                    bp += f" ({signals.breakout_vol_ratio:.1f}× volume)"
                parts.append(bp)
            elif signals.base_weeks:
                parts.append(f"{signals.base_weeks}-week base with 50 SMA turning up")
            else:
                parts.append("Early trend developing — 50 SMA curling up")

        if signals.macd_positive:
            parts.append("MACD bullish")
        if signals.rsi is not None:
            parts.append(f"RSI {signals.rsi:.0f}")
        if signals.rs_momentum is not None and signals.rs_momentum > 0:
            parts.append(f"RS +{signals.rs_momentum:.0f}%")
        if signals.volume_contraction:
            parts.append("volume contraction in base")
        if signals.obv_trend == "rising":
            parts.append("OBV rising")
        if signals.earnings_flag:
            parts.append("earnings catalyst")
        if signals.analyst_action:
            parts.append(f"analyst: {signals.analyst_action}")

        score_label = f"{signals.trend_checklist_score}/10"
        prefix = f"{phase.title()} trend ({score_label}) — "
        return prefix + ("; ".join(parts) + "." if parts else "Trend signals present.")

    def recommend_trend_position(
        self,
        signals: "SignalValues",
        score: float,
        gate_pass: bool,
        config: ScanConfig,
    ) -> "PositionRecommendation":
        def skip(reason: str) -> "PositionRecommendation":
            return PositionRecommendation(take_position=False, skip_reason=reason)

        if not gate_pass:
            return skip("Ticker did not clear trend gates")
        if score < 40:
            return skip(f"Trend conviction too low ({score:.0f}/100) — wait for more signals to align")
        if signals.last_price is None:
            return skip("No price data available")

        entry = round(signals.last_price, 2)
        atr = signals.atr if signals.atr else entry * 0.02

        # Wider stop for swing / positional trades
        multiplier = 2.0 if signals.trend_phase == "early" else 1.5
        stop_distance = round(atr * multiplier, 2)
        stop_loss = round(entry - stop_distance, 2)
        target = round(entry + stop_distance * 2.0, 2)

        return PositionRecommendation(
            take_position=True,
            direction=Bias.LONG.value,
            entry=entry,
            stop_loss=stop_loss,
            target=target,
            risk_per_share=round(abs(entry - stop_loss), 2),
            reward_per_share=round(abs(target - entry), 2),
            risk_reward_ratio=2.0,
        )

    # ── End trend identification ───────────────────────────────────────────────
