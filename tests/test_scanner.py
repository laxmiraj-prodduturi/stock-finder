from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np
import pandas as pd
import pytest

from stock_finder.config import ScanConfig, ScanMode
from stock_finder.data_providers import MarketDataProvider, NewsProvider
from stock_finder.model import Bias, Outcome, SignalValues
from stock_finder.scanner import Scanner


def _passing_signals_for_position(price=50.0, atr=1.0, rvol=2.5, rsi=55.0) -> SignalValues:
    return SignalValues(
        last_price=price,
        atr=atr,
        rvol=rvol,
        rsi=rsi,
        avg_daily_volume=1_000_000,
        price_vs_vwap="above",
        price_vs_9ema="above",
    )


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class MockMarketProvider(MarketDataProvider):
    def __init__(
        self,
        historical: pd.DataFrame = None,
        intraday: pd.DataFrame = None,
        premarket: Dict = None,
    ):
        self._hist = historical if historical is not None else pd.DataFrame()
        self._intra = intraday if intraday is not None else pd.DataFrame()
        self._pre = premarket or {}

    def fetch_historical_ohlcv(self, ticker, days, interval):
        return self._hist

    def fetch_intraday_ohlcv(self, ticker, interval):
        return self._intra

    def fetch_premarket_snapshot(self, ticker):
        return self._pre


class MockNewsProvider(NewsProvider):
    def fetch_news(self, ticker, hours=24):
        return []

    def fetch_earnings_event(self, ticker):
        return None

    def fetch_sec_filings(self, ticker):
        return []

    def fetch_analyst_actions(self, ticker):
        return []


# ---------------------------------------------------------------------------
# DataFrame helpers
# ---------------------------------------------------------------------------


def make_intraday_df(n: int = 20, base_price: float = 50.0) -> pd.DataFrame:
    today = pd.Timestamp.today().normalize()
    idx = pd.date_range(start=today + pd.Timedelta(hours=9, minutes=30), periods=n, freq="5min")
    rng = np.random.default_rng(42)
    closes = base_price + rng.standard_normal(n).cumsum()
    opens = np.roll(closes, 1)
    opens[0] = base_price
    highs = np.maximum(opens, closes) + np.abs(rng.standard_normal(n)) * 0.3
    lows = np.minimum(opens, closes) - np.abs(rng.standard_normal(n)) * 0.3
    volumes = rng.integers(50_000, 200_000, n).astype(float)
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": volumes},
        index=idx,
    )


def make_historical_df(n: int = 90, base_price: float = 50.0) -> pd.DataFrame:
    idx = pd.date_range(end=pd.Timestamp.today(), periods=n, freq="B")
    rng = np.random.default_rng(42)
    closes = np.abs(base_price + rng.standard_normal(n).cumsum()) + 10
    opens = np.roll(closes, 1)
    opens[0] = closes[0]
    highs = np.maximum(opens, closes) + np.abs(rng.standard_normal(n))
    lows = np.minimum(opens, closes) - np.abs(rng.standard_normal(n))
    volumes = rng.integers(500_000, 2_000_000, n).astype(float)
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": volumes},
        index=idx,
    )


def make_scanner() -> Scanner:
    return Scanner(MockMarketProvider(), MockNewsProvider())


# ---------------------------------------------------------------------------
# score_volume
# ---------------------------------------------------------------------------


class TestScoreVolume:
    def test_no_rvol_returns_zero(self):
        assert make_scanner().score_volume(SignalValues()) == 0.0

    def test_scales_linearly_below_3(self):
        assert make_scanner().score_volume(SignalValues(rvol=1.5)) == pytest.approx(0.5)

    def test_rvol_at_3_returns_1(self):
        assert make_scanner().score_volume(SignalValues(rvol=3.0)) == pytest.approx(1.0)

    def test_rvol_above_3_capped(self):
        assert make_scanner().score_volume(SignalValues(rvol=10.0)) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# score_technical
# ---------------------------------------------------------------------------


class TestScoreTechnical:
    def test_all_above_returns_1(self):
        s = SignalValues(price_vs_vwap="above", price_vs_9ema="above", price_vs_20ema="above")
        assert make_scanner().score_technical(s) == pytest.approx(1.0)

    def test_all_below_returns_0(self):
        s = SignalValues(price_vs_vwap="below", price_vs_9ema="below", price_vs_20ema="below")
        assert make_scanner().score_technical(s) == pytest.approx(0.0)

    def test_all_near_returns_half(self):
        s = SignalValues(price_vs_vwap="near", price_vs_9ema="near", price_vs_20ema="near")
        assert make_scanner().score_technical(s) == pytest.approx(0.5)

    def test_no_signals_returns_0(self):
        assert make_scanner().score_technical(SignalValues()) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# score_catalyst
# ---------------------------------------------------------------------------


class TestScoreCatalyst:
    def test_no_catalysts_returns_0(self):
        assert make_scanner().score_catalyst(SignalValues()) == pytest.approx(0.0)

    def test_earnings_only(self):
        assert make_scanner().score_catalyst(SignalValues(earnings_flag=True)) == pytest.approx(0.4)

    def test_all_catalysts_capped_at_1(self):
        s = SignalValues(earnings_flag=True, sec_filing_flag=True, news_count=5, analyst_action="Upgrade")
        assert make_scanner().score_catalyst(s) == pytest.approx(1.0)

    def test_news_count_of_1_not_scored(self):
        assert make_scanner().score_catalyst(SignalValues(news_count=1)) == pytest.approx(0.0)

    def test_news_count_above_1_scored(self):
        assert make_scanner().score_catalyst(SignalValues(news_count=2)) == pytest.approx(0.2)


# ---------------------------------------------------------------------------
# check_gates
# ---------------------------------------------------------------------------


class TestCheckGates:
    def _passing_signals(self, config: ScanConfig) -> SignalValues:
        g = config.gates
        return SignalValues(
            rvol=g.min_rvol + 0.5,
            atr=g.min_atr + 0.5,
            avg_daily_volume=g.min_volume + 100_000,
            last_price=g.min_price + 5.0,
        )

    def test_all_gates_pass(self):
        config = ScanConfig(basket=["AAPL"])
        reasons: List[str] = []
        assert make_scanner().check_gates(self._passing_signals(config), config, reasons) is True
        assert reasons == []

    def test_rvol_gate_fails(self):
        config = ScanConfig(basket=["AAPL"])
        signals = self._passing_signals(config)
        signals.rvol = 0.1
        reasons: List[str] = []
        assert make_scanner().check_gates(signals, config, reasons) is False
        assert any("RVOL" in r for r in reasons)

    def test_atr_gate_fails(self):
        config = ScanConfig(basket=["AAPL"])
        signals = self._passing_signals(config)
        signals.atr = 0.01
        reasons: List[str] = []
        assert make_scanner().check_gates(signals, config, reasons) is False
        assert any("ATR" in r for r in reasons)

    def test_volume_gate_fails(self):
        config = ScanConfig(basket=["AAPL"])
        signals = self._passing_signals(config)
        signals.avg_daily_volume = 100
        reasons: List[str] = []
        assert make_scanner().check_gates(signals, config, reasons) is False
        assert any("volume" in r.lower() for r in reasons)

    def test_price_gate_fails(self):
        config = ScanConfig(basket=["AAPL"])
        signals = self._passing_signals(config)
        signals.last_price = 1.0
        reasons: List[str] = []
        assert make_scanner().check_gates(signals, config, reasons) is False
        assert any("price" in r.lower() or "Price" in r for r in reasons)

    def test_all_gates_fail_when_signals_empty(self):
        config = ScanConfig(basket=["AAPL"])
        reasons: List[str] = []
        assert make_scanner().check_gates(SignalValues(), config, reasons) is False
        assert len(reasons) == 4

    def test_gate_uses_config_threshold_not_hardcoded(self):
        """Gate check must use config.gates, not hardcoded values."""
        from stock_finder.config import GateConfig
        config = ScanConfig(basket=["X"], gates=GateConfig(min_rvol=3.0))
        signals = SignalValues(rvol=2.0, atr=1.0, avg_daily_volume=1_000_000, last_price=10.0)
        reasons: List[str] = []
        assert make_scanner().check_gates(signals, config, reasons) is False
        assert any("RVOL" in r for r in reasons)


# ---------------------------------------------------------------------------
# derive_bias
# ---------------------------------------------------------------------------


class TestDeriveBias:
    def test_long_bias(self):
        s = SignalValues(price_vs_vwap="above", price_vs_9ema="above")
        assert make_scanner().derive_bias(s) == Bias.LONG

    def test_short_bias(self):
        s = SignalValues(price_vs_vwap="below", price_vs_9ema="below")
        assert make_scanner().derive_bias(s) == Bias.SHORT

    def test_neutral_when_mixed(self):
        s = SignalValues(price_vs_vwap="above", price_vs_9ema="below")
        assert make_scanner().derive_bias(s) == Bias.NEUTRAL

    def test_neutral_when_no_signals(self):
        assert make_scanner().derive_bias(SignalValues()) == Bias.NEUTRAL


# ---------------------------------------------------------------------------
# compute_vwap
# ---------------------------------------------------------------------------


class TestComputeVwap:
    def test_basic_calculation(self):
        df = pd.DataFrame(
            {"High": [10.0, 12.0], "Low": [8.0, 10.0], "Close": [9.0, 11.0], "Volume": [100.0, 200.0]}
        )
        # typical: 9.0, 11.0; weighted sum: 900 + 2200 = 3100; total vol: 300
        assert make_scanner().compute_vwap(df) == pytest.approx(3100 / 300)

    def test_zero_volume_returns_last_close(self):
        df = pd.DataFrame({"High": [10.0], "Low": [8.0], "Close": [9.0], "Volume": [0.0]})
        assert make_scanner().compute_vwap(df) == pytest.approx(9.0)


# ---------------------------------------------------------------------------
# compute_rsi
# ---------------------------------------------------------------------------


class TestComputeRsi:
    def test_result_in_valid_range(self):
        series = pd.Series(range(20), dtype=float)
        rsi = make_scanner().compute_rsi(series, 14)
        assert 0.0 <= rsi <= 100.0

    def test_steady_uptrend_gives_high_rsi(self):
        series = pd.Series(range(20), dtype=float)
        assert make_scanner().compute_rsi(series, 14) > 50.0

    def test_steady_downtrend_gives_low_rsi(self):
        series = pd.Series(range(20, 0, -1), dtype=float)
        assert make_scanner().compute_rsi(series, 14) < 50.0


# ---------------------------------------------------------------------------
# compute_gap_pct
# ---------------------------------------------------------------------------


class TestComputeGapPct:
    def test_gap_up(self):
        df = pd.DataFrame({"Open": [105.0]}, index=[0])
        assert make_scanner().compute_gap_pct(df, prior_close=100.0) == pytest.approx(5.0)

    def test_gap_down(self):
        df = pd.DataFrame({"Open": [90.0]}, index=[0])
        assert make_scanner().compute_gap_pct(df, prior_close=100.0) == pytest.approx(-10.0)

    def test_no_open_column_returns_none(self):
        df = pd.DataFrame({"Close": [100.0]}, index=[0])
        assert make_scanner().compute_gap_pct(df, prior_close=100.0) is None

    def test_zero_prior_close_returns_none(self):
        df = pd.DataFrame({"Open": [100.0]}, index=[0])
        assert make_scanner().compute_gap_pct(df, prior_close=0.0) is None

    def test_none_prior_close_returns_none(self):
        df = pd.DataFrame({"Open": [100.0]}, index=[0])
        assert make_scanner().compute_gap_pct(df, prior_close=None) is None


# ---------------------------------------------------------------------------
# compute_volume_trend
# ---------------------------------------------------------------------------


class TestComputeVolumeTrend:
    def test_accelerating(self):
        series = pd.Series([500.0, 500.0, 500.0, 1500.0, 1500.0, 1500.0])
        assert make_scanner().compute_volume_trend(series) == "accelerating"

    def test_decelerating(self):
        series = pd.Series([1500.0, 1500.0, 1500.0, 500.0, 500.0, 500.0])
        assert make_scanner().compute_volume_trend(series) == "decelerating"

    def test_flat(self):
        series = pd.Series([1000.0] * 6)
        assert make_scanner().compute_volume_trend(series) == "flat"

    def test_fewer_than_6_periods_returns_flat(self):
        series = pd.Series([1000.0, 5000.0])
        assert make_scanner().compute_volume_trend(series) == "flat"


# ---------------------------------------------------------------------------
# populate_intraday_signals scalp levels
# ---------------------------------------------------------------------------


class TestPopulateIntradayScalpSignals:
    def test_populates_candle_levels_and_vwap_extension(self):
        signals = SignalValues(avg_daily_volume=1_000_000, atr=1.0)
        intraday = pd.DataFrame(
            {
                "Open": [50.0, 50.4, 50.8, 51.0, 51.3, 51.5],
                "High": [50.5, 50.9, 51.1, 51.4, 51.6, 51.8],
                "Low": [49.9, 50.1, 50.5, 50.8, 51.0, 51.2],
                "Close": [50.4, 50.8, 51.0, 51.3, 51.5, 51.7],
                "Volume": [100_000, 110_000, 120_000, 200_000, 250_000, 300_000],
            },
            index=pd.date_range(start=pd.Timestamp.today().normalize(), periods=6, freq="5min"),
        )

        make_scanner().populate_intraday_signals(signals, intraday, prior_close=50.0)

        assert signals.prev_candle_high == pytest.approx(51.6)
        assert signals.prev_candle_low == pytest.approx(51.0)
        assert signals.session_high == pytest.approx(51.8)
        assert signals.session_low == pytest.approx(49.9)
        assert signals.opening_range_high == pytest.approx(51.1)
        assert signals.opening_range_low == pytest.approx(49.9)
        assert signals.vwap_distance_atr is not None
        assert signals.scalp_extension_state in {"healthy", "extended", "too_extended"}


# ---------------------------------------------------------------------------
# build_rationale
# ---------------------------------------------------------------------------


class TestBuildRationale:
    def test_failure_uses_gate_fail_reasons(self):
        reasons = ["RVOL below threshold", "ATR below threshold"]
        rationale = make_scanner().build_rationale("AAPL", SignalValues(), gate_pass=False, gate_fail_reasons=reasons)
        assert "rvol below threshold" in rationale.lower()
        assert "atr below threshold" in rationale.lower()

    def test_failure_with_no_reasons(self):
        rationale = make_scanner().build_rationale("AAPL", SignalValues(), gate_pass=False, gate_fail_reasons=[])
        assert "did not clear" in rationale.lower()

    def test_success_includes_rvol(self):
        s = SignalValues(rvol=2.5)
        rationale = make_scanner().build_rationale("AAPL", s, gate_pass=True, gate_fail_reasons=[])
        assert "2.5x" in rationale

    def test_success_includes_gap(self):
        s = SignalValues(gap_pct=4.2)
        rationale = make_scanner().build_rationale("AAPL", s, gate_pass=True, gate_fail_reasons=[])
        assert "+4.2%" in rationale

    def test_success_no_signals_returns_fallback(self):
        rationale = make_scanner().build_rationale("AAPL", SignalValues(), gate_pass=True, gate_fail_reasons=[])
        assert rationale  # non-empty fallback

    def test_vwap_near_included_correctly(self):
        s = SignalValues(price_vs_vwap="near")
        rationale = make_scanner().build_rationale("AAPL", s, gate_pass=True, gate_fail_reasons=[])
        assert "near VWAP" in rationale


# ---------------------------------------------------------------------------
# Scanner.run integration
# ---------------------------------------------------------------------------


class TestScannerRun:
    def _providers(self):
        hist = make_historical_df()
        intra = make_intraday_df()
        pre = {"last_price": 55.0, "pre_market_price": 56.0, "pre_market_volume": 200_000}
        return MockMarketProvider(historical=hist, intraday=intra, premarket=pre), MockNewsProvider()

    def test_total_outcomes_equals_basket_size(self):
        market, news = self._providers()
        config = ScanConfig(basket=["AAPL", "TSLA"], mode=ScanMode.INTRADAY)
        result = Scanner(market, news).run(config)
        total = len(result.top_picks) + len(result.watchlist) + len(result.no_setup)
        assert total == 2

    def test_outcome_field_reflects_placement(self):
        market, news = self._providers()
        config = ScanConfig(basket=["A", "B", "C", "D"], mode=ScanMode.INTRADAY, max_top_picks=1)
        result = Scanner(market, news).run(config)
        for o in result.top_picks:
            assert o.outcome == Outcome.TOP_PICK
        for o in result.watchlist:
            assert o.outcome == Outcome.WATCHLIST
        for o in result.no_setup:
            assert o.outcome == Outcome.NO_SETUP

    def test_basket_update_mode_raises(self):
        market, news = self._providers()
        config = ScanConfig(basket=["AAPL"], mode=ScanMode.BASKET_UPDATE)
        with pytest.raises(ValueError, match="BASKET_UPDATE"):
            Scanner(market, news).run(config)

    def test_tickers_are_normalized(self):
        market, news = self._providers()
        config = ScanConfig(basket=["aapl", " tsla "], mode=ScanMode.INTRADAY)
        result = Scanner(market, news).run(config)
        all_tickers = [o.ticker for o in result.top_picks + result.watchlist + result.no_setup]
        assert "AAPL" in all_tickers
        assert "TSLA" in all_tickers

    def test_top_picks_capped_at_max_top_picks(self):
        market, news = self._providers()
        config = ScanConfig(basket=["A", "B", "C", "D", "E"], mode=ScanMode.INTRADAY, max_top_picks=2)
        result = Scanner(market, news).run(config)
        assert len(result.top_picks) <= 2

    def test_pre_market_mode_skips_intraday_fetch(self):
        """In PRE_MARKET mode, fetch_intraday_ohlcv should never be called."""
        calls = []

        class TrackingMarket(MockMarketProvider):
            def fetch_intraday_ohlcv(self, ticker, interval):
                calls.append(ticker)
                return pd.DataFrame()

        market = TrackingMarket(historical=make_historical_df())
        config = ScanConfig(basket=["AAPL"], mode=ScanMode.PRE_MARKET)
        Scanner(market, MockNewsProvider()).run(config)
        assert calls == [], "fetch_intraday_ohlcv should not be called in PRE_MARKET mode"

    def test_pre_market_volume_sets_rvol(self):
        market = MockMarketProvider(
            historical=make_historical_df(),
            premarket={"last_price": 55.0, "pre_market_volume": 300_000},
        )
        config = ScanConfig(basket=["AAPL"], mode=ScanMode.PRE_MARKET)
        result = Scanner(market, MockNewsProvider()).run(config)
        outcomes = result.top_picks + result.watchlist + result.no_setup
        assert outcomes[0].signals.rvol is not None
        assert "RVOL below threshold" not in outcomes[0].gate_fail_reasons

    def test_timestamp_present(self):
        market, news = self._providers()
        config = ScanConfig(basket=["AAPL"], mode=ScanMode.INTRADAY)
        result = Scanner(market, news).run(config)
        assert result.timestamp is not None

    def test_position_attached_to_every_outcome(self):
        market, news = self._providers()
        config = ScanConfig(basket=["AAPL", "TSLA"], mode=ScanMode.INTRADAY)
        result = Scanner(market, news).run(config)
        for o in result.top_picks + result.watchlist + result.no_setup:
            assert o.position is not None
            assert o.scalp is not None


# ---------------------------------------------------------------------------
# recommend_position
# ---------------------------------------------------------------------------


class TestRecommendPosition:
    def _scanner(self):
        return make_scanner()

    def _config(self, **kwargs):
        return ScanConfig(basket=[], **kwargs)

    def test_long_position_taken(self):
        s = make_scanner()
        config = self._config()
        signals = _passing_signals_for_position()
        pos = s.recommend_position(signals, Bias.LONG, score=75.0, gate_pass=True, config=config)
        assert pos.take_position is True
        assert pos.direction == "LONG"

    def test_short_position_taken(self):
        s = make_scanner()
        config = self._config()
        signals = _passing_signals_for_position(rsi=45.0)
        pos = s.recommend_position(signals, Bias.SHORT, score=75.0, gate_pass=True, config=config)
        assert pos.take_position is True
        assert pos.direction == "SHORT"

    def test_bearish_vwap_signal_allows_short_position(self):
        signals = _passing_signals_for_position(rsi=45.0)
        signals.vwap_signal = "triple_bearish"
        pos = make_scanner().recommend_position(
            signals, Bias.SHORT, score=80.0, gate_pass=True, config=self._config()
        )
        assert pos.take_position is True
        assert pos.direction == "SHORT"

    def test_neutral_bias_skips(self):
        pos = make_scanner().recommend_position(
            _passing_signals_for_position(), Bias.NEUTRAL, score=80.0,
            gate_pass=True, config=self._config()
        )
        assert pos.take_position is False
        assert "bias" in pos.skip_reason.lower()

    def test_gate_fail_skips(self):
        pos = make_scanner().recommend_position(
            _passing_signals_for_position(), Bias.LONG, score=80.0,
            gate_pass=False, config=self._config()
        )
        assert pos.take_position is False

    def test_low_score_skips(self):
        pos = make_scanner().recommend_position(
            _passing_signals_for_position(), Bias.LONG, score=40.0,
            gate_pass=True, config=self._config()
        )
        assert pos.take_position is False
        assert "threshold" in pos.skip_reason.lower()

    def test_rsi_overextended_long_skips(self):
        signals = _passing_signals_for_position(rsi=78.0)
        pos = make_scanner().recommend_position(
            signals, Bias.LONG, score=80.0, gate_pass=True, config=self._config()
        )
        assert pos.take_position is False
        assert "overextended" in pos.skip_reason.lower()

    def test_rsi_overextended_short_skips(self):
        signals = _passing_signals_for_position(rsi=22.0)
        pos = make_scanner().recommend_position(
            signals, Bias.SHORT, score=80.0, gate_pass=True, config=self._config()
        )
        assert pos.take_position is False
        assert "overextended" in pos.skip_reason.lower()

    def test_no_price_data_skips(self):
        signals = SignalValues(atr=1.0, rvol=2.0, avg_daily_volume=1_000_000)
        pos = make_scanner().recommend_position(
            signals, Bias.LONG, score=80.0, gate_pass=True, config=self._config()
        )
        assert pos.take_position is False

    def test_long_levels_correct(self):
        config = ScanConfig(basket=[], stop_atr_multiplier=0.75, reward_ratio=2.0)
        signals = _passing_signals_for_position(price=100.0, atr=2.0)
        pos = make_scanner().recommend_position(signals, Bias.LONG, 80.0, True, config)
        # stop_distance = 2.0 * 0.75 = 1.50
        assert pos.entry == pytest.approx(100.0)
        assert pos.stop_loss == pytest.approx(98.5)
        assert pos.target == pytest.approx(103.0)
        assert pos.risk_per_share == pytest.approx(1.5)
        assert pos.reward_per_share == pytest.approx(3.0)
        assert pos.risk_reward_ratio == pytest.approx(2.0)

    def test_short_levels_correct(self):
        config = ScanConfig(basket=[], stop_atr_multiplier=0.75, reward_ratio=2.0)
        signals = _passing_signals_for_position(price=100.0, atr=2.0, rsi=45.0)
        pos = make_scanner().recommend_position(signals, Bias.SHORT, 80.0, True, config)
        assert pos.entry == pytest.approx(100.0)
        assert pos.stop_loss == pytest.approx(101.5)
        assert pos.target == pytest.approx(97.0)
        assert pos.risk_per_share == pytest.approx(1.5)
        assert pos.reward_per_share == pytest.approx(3.0)

    def test_stop_always_worse_than_entry_for_long(self):
        signals = _passing_signals_for_position(price=50.0)
        pos = make_scanner().recommend_position(signals, Bias.LONG, 80.0, True, self._config())
        assert pos.stop_loss < pos.entry

    def test_stop_always_worse_than_entry_for_short(self):
        signals = _passing_signals_for_position(price=50.0, rsi=45.0)
        pos = make_scanner().recommend_position(signals, Bias.SHORT, 80.0, True, self._config())
        assert pos.stop_loss > pos.entry

    def test_target_always_better_than_entry_for_long(self):
        signals = _passing_signals_for_position(price=50.0)
        pos = make_scanner().recommend_position(signals, Bias.LONG, 80.0, True, self._config())
        assert pos.target > pos.entry

    def test_target_always_better_than_entry_for_short(self):
        signals = _passing_signals_for_position(price=50.0, rsi=45.0)
        pos = make_scanner().recommend_position(signals, Bias.SHORT, 80.0, True, self._config())
        assert pos.target < pos.entry

    def test_reward_is_ratio_times_risk(self):
        config = ScanConfig(basket=[], reward_ratio=3.0)
        signals = _passing_signals_for_position(price=100.0, atr=1.0)
        pos = make_scanner().recommend_position(signals, Bias.LONG, 80.0, True, config)
        assert pos.reward_per_share == pytest.approx(pos.risk_per_share * 3.0, rel=1e-3)

    def test_atr_fallback_when_none(self):
        signals = _passing_signals_for_position(price=100.0)
        signals.atr = None
        pos = make_scanner().recommend_position(signals, Bias.LONG, 80.0, True, self._config())
        assert pos.take_position is True
        assert pos.stop_loss < pos.entry


# ---------------------------------------------------------------------------
# recommend_scalp
# ---------------------------------------------------------------------------


class TestRecommendScalp:
    def test_high_volume_long_returns_candidate(self):
        signals = _passing_signals_for_position(price=50.0, atr=1.0, rvol=3.5)
        signals.price_vs_20ema = "above"
        signals.intraday_volume_trend = "accelerating"
        signals.vwap_signal = "triple_bullish"
        signals.gap_pct = 2.0
        signals.prev_candle_high = 49.8
        signals.session_high = 50.0

        scalp = make_scanner().recommend_scalp(signals, Bias.LONG, ScanConfig(basket=[]))

        assert scalp.action == "scalp_candidate"
        assert scalp.direction == "LONG"
        assert scalp.score >= 70
        assert scalp.entry_zone is not None
        assert scalp.stop < signals.last_price
        assert scalp.target > signals.last_price
        assert scalp.entry_timing is not None
        assert scalp.entry_timing.state == "enter_now"
        assert scalp.entry_timing.trigger_price is not None

    def test_unconfirmed_previous_high_waits_for_trigger(self):
        signals = _passing_signals_for_position(price=50.0, atr=1.0, rvol=3.5)
        signals.intraday_volume_trend = "accelerating"
        signals.vwap_signal = "triple_bullish"
        signals.prev_candle_high = 50.5

        scalp = make_scanner().recommend_scalp(signals, Bias.LONG, ScanConfig(basket=[]))

        assert scalp.action == "scalp_candidate"
        assert scalp.entry_timing.state == "wait_for_trigger"
        assert scalp.entry_timing.trigger_price >= 50.5

    def test_neutral_bias_skips(self):
        signals = _passing_signals_for_position(rvol=3.0)
        scalp = make_scanner().recommend_scalp(signals, Bias.NEUTRAL, ScanConfig(basket=[]))
        assert scalp.action == "skip"
        assert scalp.direction is None
        assert any("directional bias" in item for item in scalp.invalidations)
        assert scalp.entry_timing.state == "invalidated"

    def test_decelerating_volume_marks_avoid_late(self):
        signals = _passing_signals_for_position(price=50.0, atr=1.0, rvol=3.5)
        signals.price_vs_20ema = "above"
        signals.intraday_volume_trend = "decelerating"
        signals.gap_pct = 2.0

        scalp = make_scanner().recommend_scalp(signals, Bias.LONG, ScanConfig(basket=[]))

        assert scalp.entry_timing.state == "avoid_late"
        assert "Volume" in scalp.entry_timing.avoid_reason

    def test_vwap_extension_marks_avoid_late(self):
        signals = _passing_signals_for_position(price=50.0, atr=1.0, rvol=3.5)
        signals.intraday_volume_trend = "accelerating"
        signals.vwap_signal = "triple_bullish"
        signals.scalp_extension_state = "too_extended"

        scalp = make_scanner().recommend_scalp(signals, Bias.LONG, ScanConfig(basket=[]))

        assert scalp.entry_timing.state == "avoid_late"
        assert "VWAP" in scalp.entry_timing.avoid_reason


def test_below_average_rvol_does_not_earn_volume_points():
    """AutoPilot runs with min_rvol=0.5; 0.8x volume must not score like heavy volume."""
    from stock_finder import Scanner, ScanConfig
    from stock_finder.config import GateConfig
    from stock_finder.model import Bias, SignalValues

    scanner = Scanner(market_provider=None, news_provider=None)
    cfg = ScanConfig(basket=["X"], gates=GateConfig(min_rvol=0.5))

    low = scanner.recommend_scalp(SignalValues(rvol=0.8), Bias.LONG, cfg)
    mid = scanner.recommend_scalp(SignalValues(rvol=1.2), Bias.LONG, cfg)
    high = scanner.recommend_scalp(SignalValues(rvol=1.8), Bias.LONG, cfg)

    assert low.score < mid.score < high.score
    assert "Volume is not elevated enough for a clean scalp" in low.invalidations
