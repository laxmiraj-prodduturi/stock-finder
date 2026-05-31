from __future__ import annotations

from typing import Dict, List, Optional

from ..data_providers import NewsProvider


class DummyNewsProvider(NewsProvider):
    def fetch_news(self, ticker: str, hours: int = 24) -> List[Dict]:
        return []

    def fetch_earnings_event(self, ticker: str) -> Optional[Dict]:
        return None

    def fetch_sec_filings(self, ticker: str) -> List[Dict]:
        return []

    def fetch_analyst_actions(self, ticker: str) -> List[Dict]:
        return []
