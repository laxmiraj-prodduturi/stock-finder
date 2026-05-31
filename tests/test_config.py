from __future__ import annotations

import pytest

from stock_finder.config import GateConfig, ScanConfig, ScanMode, WeightConfig


class TestWeightConfig:
    def test_normalize_scales_to_sum_1(self):
        w = WeightConfig(volume=1.0, technical=2.0, catalyst=2.0)
        w.normalize()
        assert w.volume + w.technical + w.catalyst == pytest.approx(1.0)

    def test_normalize_preserves_ratios(self):
        w = WeightConfig(volume=1.0, technical=1.0, catalyst=2.0)
        w.normalize()
        assert w.catalyst == pytest.approx(w.volume * 2)

    def test_zero_total_does_not_raise(self):
        w = WeightConfig(volume=0.0, technical=0.0, catalyst=0.0)
        w.normalize()  # guard against divide-by-zero

    def test_already_normalized_unchanged(self):
        w = WeightConfig(volume=0.35, technical=0.45, catalyst=0.20)
        original = (w.volume, w.technical, w.catalyst)
        w.normalize()
        assert (w.volume, w.technical, w.catalyst) == original


class TestScanConfig:
    def test_default_weights_sum_to_1(self):
        config = ScanConfig(basket=[])
        total = config.weights.volume + config.weights.technical + config.weights.catalyst
        assert total == pytest.approx(1.0)

    def test_unnormalized_weights_are_normalized_on_construction(self):
        config = ScanConfig(basket=[], weights=WeightConfig(volume=2.0, technical=2.0, catalyst=1.0))
        total = config.weights.volume + config.weights.technical + config.weights.catalyst
        assert total == pytest.approx(1.0)

    def test_pre_normalized_weights_not_mutated(self):
        w = WeightConfig(volume=0.5, technical=0.3, catalyst=0.2)
        config = ScanConfig(basket=[], weights=w)
        assert config.weights.volume == pytest.approx(0.5)
        assert config.weights.technical == pytest.approx(0.3)
        assert config.weights.catalyst == pytest.approx(0.2)

    def test_default_mode_is_pre_market(self):
        assert ScanConfig(basket=[]).mode == ScanMode.PRE_MARKET

    def test_default_gates(self):
        gates = ScanConfig(basket=[]).gates
        assert gates.min_rvol == 1.5
        assert gates.min_atr == pytest.approx(0.50)
        assert gates.min_volume == 500_000
        assert gates.min_price == pytest.approx(5.00)

    def test_custom_gates(self):
        gates = GateConfig(min_rvol=2.0, min_atr=1.0, min_volume=1_000_000, min_price=10.0)
        config = ScanConfig(basket=[], gates=gates)
        assert config.gates.min_rvol == 2.0
        assert config.gates.min_volume == 1_000_000

    def test_default_basket_is_empty(self):
        assert ScanConfig(basket=[]).basket == []

    def test_include_news_default_true(self):
        assert ScanConfig(basket=[]).include_news is True
