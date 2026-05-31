from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class ScanMode(str, Enum):
    PRE_MARKET = "pre_market"
    INTRADAY = "intraday"
    BASKET_UPDATE = "basket_update"
    SELL_SHORT = "sell_short"   # scan for short-selling candidates (profit from decline)
    EXIT_LONG = "exit_long"     # scan for existing longs that should be exited
    TREND_BUY = "trend_buy"     # daily chart trend identification — established or emerging uptrend


@dataclass
class GateConfig:
    min_rvol: float = 1.5
    min_atr: float = 0.50
    min_volume: int = 500_000
    min_price: float = 5.00


@dataclass
class WeightConfig:
    volume: float = 0.35
    technical: float = 0.45
    catalyst: float = 0.20

    def normalize(self) -> None:
        total = self.volume + self.technical + self.catalyst
        if total == 0:
            return
        self.volume /= total
        self.technical /= total
        self.catalyst /= total


@dataclass
class ScanConfig:
    basket: List[str] = field(default_factory=list)
    mode: ScanMode = ScanMode.PRE_MARKET
    gates: GateConfig = field(default_factory=GateConfig)
    weights: WeightConfig = field(default_factory=WeightConfig)
    historical_days: int = 90
    intraday_interval: str = "5m"
    max_top_picks: int = 3
    output_limit: int = 10
    include_news: bool = True
    include_filings: bool = True
    include_analyst_actions: bool = True
    timezone: str = "US/Eastern"
    # Position sizing parameters
    min_score_for_position: float = 60.0   # minimum score to recommend entering
    reward_ratio: float = 2.0              # target = entry ± (risk × reward_ratio)
    stop_atr_multiplier: float = 0.75      # stop distance = ATR × this

    def __post_init__(self):
        total = self.weights.volume + self.weights.technical + self.weights.catalyst
        if abs(total - 1.0) > 1e-9:
            self.weights.normalize()
