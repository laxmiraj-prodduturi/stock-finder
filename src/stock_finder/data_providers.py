from abc import ABC, abstractmethod
from typing import Dict, List, Optional


class MarketDataProvider(ABC):
    """Abstract provider for market data and derived OHLCV signals."""

    @abstractmethod
    def fetch_historical_ohlcv(self, ticker: str, days: int, interval: str):
        raise NotImplementedError

    @abstractmethod
    def fetch_intraday_ohlcv(self, ticker: str, interval: str):
        raise NotImplementedError

    @abstractmethod
    def fetch_premarket_snapshot(self, ticker: str) -> Dict:
        raise NotImplementedError

    def fetch_batch_quotes(self, tickers: List[str]) -> Dict[str, Dict]:
        """Fetch real-time quotes for multiple tickers in one call where possible.
        Default implementation loops; providers may override with a true batch call."""
        return {t: self.fetch_premarket_snapshot(t) for t in tickers}


class NewsProvider(ABC):
    """Abstract provider for news, earnings, filings, and catalysts."""

    @abstractmethod
    def fetch_news(self, ticker: str, hours: int = 24) -> List[Dict]:
        raise NotImplementedError

    @abstractmethod
    def fetch_earnings_event(self, ticker: str) -> Optional[Dict]:
        raise NotImplementedError

    @abstractmethod
    def fetch_sec_filings(self, ticker: str) -> List[Dict]:
        raise NotImplementedError

    @abstractmethod
    def fetch_analyst_actions(self, ticker: str) -> List[Dict]:
        raise NotImplementedError
