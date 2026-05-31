from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import pandas as pd
import yfinance as yf

from ..data_providers import NewsProvider

logger = logging.getLogger(__name__)


class YFinanceNewsProvider(NewsProvider):
    def fetch_news(self, ticker: str, hours: int = 24) -> List[Dict]:
        try:
            symbol = yf.Ticker(ticker)
            raw_news = getattr(symbol, "news", []) or []
            cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
            items: List[Dict] = []

            for item in raw_news:
                ts = item.get("providerPublishTime")
                if ts is None:
                    continue
                published_at = datetime.fromtimestamp(ts, tz=timezone.utc)
                if published_at < cutoff:
                    continue

                items.append(
                    {
                        "title": item.get("title"),
                        "link": item.get("link"),
                        "publisher": item.get("publisher"),
                        "published_at": published_at.isoformat(),
                    }
                )

            return items
        except Exception as exc:
            logger.debug("fetch_news failed for %s: %s", ticker, exc)
            return []

    def fetch_earnings_event(self, ticker: str) -> Optional[Dict]:
        try:
            symbol = yf.Ticker(ticker)
            calendar = getattr(symbol, "calendar", None)
            if isinstance(calendar, pd.DataFrame) and not calendar.empty:
                key = "Earnings Date"
                if key in calendar.index:
                    earnings_date = calendar.loc[key].iat[0]
                    if isinstance(earnings_date, (pd.Timestamp, datetime)):
                        today = datetime.now(timezone.utc).date()
                        if abs((earnings_date.date() - today).days) <= 1:
                            return {"earnings_date": earnings_date.isoformat()}
        except Exception as exc:
            logger.debug("fetch_earnings_event failed for %s: %s", ticker, exc)
        return None

    def fetch_sec_filings(self, ticker: str) -> List[Dict]:
        # yfinance does not expose SEC filings directly.
        return []

    def fetch_analyst_actions(self, ticker: str) -> List[Dict]:
        try:
            symbol = yf.Ticker(ticker)
            recommendations = getattr(symbol, "recommendations", None)
            if isinstance(recommendations, pd.DataFrame) and not recommendations.empty:
                latest = recommendations.tail(1)
                action = latest["Action"].iloc[0] if "Action" in latest.columns else None
                firm = latest["Firm"].iloc[0] if "Firm" in latest.columns else None
                date = latest.index[0]
                return [
                    {
                        "action": f"{action} by {firm}",
                        "date": pd.Timestamp(date).isoformat(),
                    }
                ]
        except Exception as exc:
            logger.debug("fetch_analyst_actions failed for %s: %s", ticker, exc)
        return []
