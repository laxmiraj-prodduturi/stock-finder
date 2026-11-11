"""
Alpaca market-data client: screener (most-actives, movers) and Benzinga news.

Used for *discovery and context only*: which stocks are in play, and news.
Prices and spreads come from Tradier quotes. Screener freshness depends on the
account's data entitlement, so callers report the observed `last_updated` age
rather than assuming a fixed delay.

Keys come from ALPACA_API_KEY / ALPACA_API_SECRET. Without them, from_env()
returns None and callers fall back to other sources.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

DATA_URL = "https://data.alpaca.markets"


class AlpacaData:
    def __init__(self, key: str, secret: str, base_url: str = DATA_URL, timeout: float = 10.0):
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._session = requests.Session()
        self._session.headers.update({
            "APCA-API-KEY-ID": key,
            "APCA-API-SECRET-KEY": secret,
            "Accept": "application/json",
        })
        self._cache: Dict[tuple, Tuple[float, object]] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> Optional["AlpacaData"]:
        key = os.environ.get("ALPACA_API_KEY", "").strip()
        secret = os.environ.get("ALPACA_API_SECRET", "").strip()
        if not key or not secret:
            return None
        return cls(key, secret)

    # ── HTTP with a small TTL cache (screener data only changes ~1/min) ──────

    def _get(self, path: str, params: dict, ttl: float) -> dict:
        cache_key = (path, tuple(sorted(params.items())))
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(cache_key)
            if hit and now - hit[0] < ttl:
                return hit[1]  # type: ignore[return-value]
        resp = self._session.get(f"{self._base}{path}", params=params, timeout=self._timeout)
        resp.raise_for_status()
        data = resp.json()
        with self._lock:
            self._cache[cache_key] = (now, data)
        return data

    # ── Screener ─────────────────────────────────────────────────────────────

    def most_actives(self, by: str = "volume", top: int = 100) -> Tuple[List[dict], Optional[str]]:
        """[{symbol, volume, trade_count}], last_updated (ISO, UTC)."""
        data = self._get("/v1beta1/screener/stocks/most-actives", {"by": by, "top": top}, ttl=60)
        return data.get("most_actives") or [], data.get("last_updated")

    def movers(self, top: int = 50) -> Tuple[List[dict], List[dict], Optional[str]]:
        """gainers, losers ([{symbol, percent_change, change, price}]), last_updated.

        Resets at the market open; before that it shows the previous session.
        """
        data = self._get("/v1beta1/screener/stocks/movers", {"top": top}, ttl=60)
        return data.get("gainers") or [], data.get("losers") or [], data.get("last_updated")

    # ── Snapshots (latest trade + daily bars) ────────────────────────────────

    def snapshots(self, symbols: List[str], feed: str = "sip", chunk: int = 200) -> Dict[str, dict]:
        """{symbol: snapshot}. The free plan rejects recent 'sip' snapshots (HTTP 403);
        'iex' works but covers IEX trades only (IEX trades 8:00–17:00 ET)."""
        out: Dict[str, dict] = {}
        for i in range(0, len(symbols), chunk):
            part = symbols[i:i + chunk]
            data = self._get("/v2/stocks/snapshots", {"symbols": ",".join(part), "feed": feed}, ttl=60)
            out.update({k: v for k, v in data.items() if isinstance(v, dict)})
        return out

    # ── News (Benzinga) ──────────────────────────────────────────────────────

    def news(self, symbols: List[str], start: datetime, limit: int = 50) -> List[dict]:
        """Recent articles tagged with any of `symbols`, newest first."""
        if not symbols:
            return []
        params = {
            "symbols": ",".join(sorted(set(symbols))),
            "start": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "limit": min(limit, 50),
            "sort": "desc",
            "include_content": "false",
        }
        data = self._get("/v1beta1/news", params, ttl=120)
        return data.get("news") or []


# ── Catalyst tagging ──────────────────────────────────────────────────────────
# Keyword tags on Benzinga headlines. A tag says what the headline is about;
# it is not a judgment that the news is material.

_CATALYST_PATTERNS = [
    ("earnings", r"\b(earnings|eps|q[1-4]\b|quarter(ly)?|results|revenue|guidance|outlook|forecast|beats?|miss(es)?)\b"),
    ("analyst", r"\b(upgrade[sd]?|downgrade[sd]?|price target|initiates?|reiterates?|overweight|underweight|outperform|neutral rating)\b"),
    ("m&a", r"\b(acquir\w*|acquisition|merger|merge[sd]?|buyout|takeover|to buy|deal to)\b"),
    ("fda/clinical", r"\b(fda|approval|approves?|clinical|trial|phase [123i]+|pdufa)\b"),
    ("offering", r"\b(offering|priced|private placement|dilution|shelf|convertible)\b"),
    ("contract", r"\b(contract|partnership|agreement|award(ed)?|order)\b"),
]
_COMPILED = [(name, re.compile(rx, re.IGNORECASE)) for name, rx in _CATALYST_PATTERNS]


def tag_catalysts(headline: str) -> List[str]:
    return [name for name, rx in _COMPILED if rx.search(headline or "")]


def news_by_symbol(articles: List[dict], symbols: List[str], per_symbol: int = 3) -> Dict[str, List[dict]]:
    """Group Alpaca news articles under each requested symbol they're tagged with."""
    wanted = set(symbols)
    out: Dict[str, List[dict]] = {s: [] for s in symbols}
    for a in articles:
        for sym in a.get("symbols") or []:
            if sym in wanted and len(out[sym]) < per_symbol:
                out[sym].append({
                    "title": a.get("headline", ""),
                    "url": a.get("url", ""),
                    "published": a.get("created_at", ""),
                    "snippet": (a.get("summary") or "")[:200],
                    "source": a.get("source", "benzinga"),
                    "catalysts": tag_catalysts(a.get("headline", "")),
                    "tagged_symbols": len(a.get("symbols") or []),
                })
    return out
