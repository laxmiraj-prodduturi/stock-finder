from __future__ import annotations

import logging
from typing import Dict

import pandas as pd
import yfinance as yf

from ..data_providers import MarketDataProvider

logger = logging.getLogger(__name__)


class YFinanceMarketProvider(MarketDataProvider):
    def fetch_historical_ohlcv(self, ticker: str, days: int, interval: str):
        symbol = yf.Ticker(ticker)
        try:
            history = symbol.history(period=f"{days}d", interval=interval, actions=False)
            if isinstance(history, pd.DataFrame):
                return history
        except Exception as exc:
            logger.debug("fetch_historical_ohlcv failed for %s: %s", ticker, exc)
        return pd.DataFrame()

    def fetch_intraday_ohlcv(self, ticker: str, interval: str):
        symbol = yf.Ticker(ticker)
        try:
            history = symbol.history(period="1d", interval=interval, actions=False)
            if isinstance(history, pd.DataFrame):
                return history
        except Exception as exc:
            logger.debug("fetch_intraday_ohlcv failed for %s: %s", ticker, exc)
        return pd.DataFrame()

    def fetch_premarket_snapshot(self, ticker: str) -> Dict:
        symbol = yf.Ticker(ticker)
        try:
            info = symbol.fast_info
            return {
                "last_price": getattr(info, "last_price", None),
                "pre_market_price": getattr(info, "pre_market_price", None),
                "pre_market_volume": getattr(info, "pre_market_volume", None),
            }
        except Exception as exc:
            logger.debug("fetch_premarket_snapshot failed for %s: %s", ticker, exc)
            return {
                "last_price": None,
                "pre_market_price": None,
                "pre_market_volume": None,
            }
