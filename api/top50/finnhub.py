"""
Step 2 of the Top 50 refresh: multi-year fundamentals from Finnhub.

One request per stock to /stock/metric?metric=all returns ready-made
3- and 5-year growth rates, 5-year return on capital, and year-by-year
series (ROIC, ROE, margins, free-cash-flow margin, debt/equity), each with its
fiscal period end date. That is the "as of" date shown for those figures.

Free plan: 60 requests a minute, so requests are paced at REQUESTS_PER_MINUTE
(55) and a 429 waits and retries. About 300 screened stocks take ~6 minutes.
Results are cached, and a stock fetched within CACHE_HOURS is not fetched
again, so a second refresh on the same day is quick.

Setting (env): FINNHUB_API_KEY (the same key the news feed uses).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

URL = "https://finnhub.io/api/v1/stock/metric"
REQUESTS_PER_MINUTE = 55
CACHE_HOURS = 20

METRIC_KEYS = [
    "revenueGrowth3Y", "revenueGrowth5Y", "revenueGrowthTTMYoy", "epsGrowth3Y", "epsGrowth5Y", "focfCagr5Y",
    "roe5Y", "roeTTM", "roi5Y", "roiTTM", "grossMargin5Y", "grossMarginTTM", "operatingMargin5Y",
    "operatingMarginTTM", "netProfitMargin5Y", "totalDebt/totalEquityAnnual", "netInterestCoverageAnnual",
    "peTTM", "pegTTM", "forwardPEG", "evEbitdaTTM", "psTTM", "pfcfShareTTM", "marketCapitalization", "beta",
]
SERIES_KEYS = ["roic", "roe", "grossMargin", "operatingMargin", "fcfMargin", "totalDebtToEquity", "netMargin"]
SERIES_YEARS = 6


def api_key() -> str:
    return os.environ.get("FINNHUB_API_KEY", "").strip()


def disabled_reason() -> Optional[str]:
    return None if api_key() else "set FINNHUB_API_KEY (free at finnhub.io) for the multi-year fundamentals"


class _Pacer:
    def __init__(self, per_minute: int):
        self.gap = 60.0 / per_minute
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self.gap
        if start > now:
            time.sleep(start - now)


pacer = _Pacer(REQUESTS_PER_MINUTE)


def _trim(data: dict) -> Optional[dict]:
    metric = data.get("metric") or {}
    if not metric:
        return None
    annual = (data.get("series") or {}).get("annual") or {}
    series = {}
    for k in SERIES_KEYS:
        pts = [[p["period"], p["v"]] for p in annual.get(k) or [] if p.get("v") is not None and p.get("period")]
        pts.sort()  # oldest → newest
        if pts:
            series[k] = pts[-SERIES_YEARS:]
    return {"metric": {k: metric.get(k) for k in METRIC_KEYS if metric.get(k) is not None}, "series": series}


def fetch(symbol: str, retries: int = 3) -> Optional[dict]:
    """{'metric': {...}, 'series': {name: [[period, value], ...]}} or None."""
    import requests

    key = api_key()
    if not key:
        return None
    for attempt in range(retries + 1):
        pacer.wait()
        try:
            r = requests.get(URL, params={"symbol": symbol, "metric": "all", "token": key}, timeout=20)
            if r.status_code == 429:
                logger.info("finnhub rate limit, waiting")
                time.sleep(10 * (attempt + 1))
                continue
            if r.status_code != 200:
                logger.info("finnhub %s for %s", r.status_code, symbol)
                return None
            return _trim(r.json())
        except Exception as exc:
            if attempt == retries:
                logger.info("finnhub fetch failed for %s: %s", symbol, type(exc).__name__)
                return None
            time.sleep(2 * (attempt + 1))
    return None


def fetch_many(symbols: List[str], on_progress=None) -> Dict[str, Optional[dict]]:
    out = {}
    for i, sym in enumerate(symbols, 1):
        out[sym] = fetch(sym)
        if on_progress:
            on_progress(i, len(symbols))
    return out
