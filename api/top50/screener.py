"""
Step 1 of the Top 50 refresh: Yahoo Finance's screener narrows the universe.

Yahoo filters on its own servers, so this is one small request per theme
industry (about 36 in total) instead of a download per stock. Filters:
  - listed on a major US exchange (NASDAQ, NYSE, NYSE American; no OTC)
  - market cap ≥ $1B
  - levered free cash flow (last 12 months) > 0
  - revenue growth (last 12 months) ≥ 0
  - industry in one of the sector themes (themes.py)
Results are then limited to S&P 1500 members (api/data/sp1500.txt).

Each quote carries the price, market cap, P/E and listing date the later
steps use. Yahoo's screener only has trailing-12-month figures, so the real
multi-year checks happen in step 2 (finnhub.py).
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Dict, List, Optional, Set

from api.top50 import themes

logger = logging.getLogger(__name__)

UNIVERSE_FILE = Path(__file__).resolve().parent.parent / "data" / "sp1500.txt"
EXCHANGES = ["NMS", "NGM", "NCM", "NYQ", "ASE"]
MIN_MARKET_CAP = 1e9
PAGE = 250
PAUSE_SECONDS = 0.5

QUOTE_KEYS = ["symbol", "longName", "shortName", "quoteType", "exchange", "marketCap", "regularMarketPrice",
              "regularMarketTime", "trailingPE", "forwardPE", "firstTradeDateMilliseconds", "sharesOutstanding"]


def universe() -> Set[str]:
    return {s.strip().upper() for s in UNIVERSE_FILE.read_text().splitlines() if s.strip()}


def screener_name(industry: str) -> str:
    """themes.py uses Yahoo profile names ('Software - Infrastructure'); the screener spells
    them with an em dash ('Software—Infrastructure')."""
    return industry.replace(" - ", "—")


def _query(industry: str):
    import yfinance as yf

    EQ = yf.EquityQuery
    return EQ("and", [
        EQ("is-in", ["exchange", *EXCHANGES]),
        EQ("gte", ["intradaymarketcap", MIN_MARKET_CAP]),
        EQ("gt", ["leveredfreecashflow.lasttwelvemonths", 0]),
        EQ("gte", ["totalrevenues1yrgrowth.lasttwelvemonths", 0]),
        EQ("eq", ["industry", screener_name(industry)]),
    ])


def _screen_industry(industry: str) -> List[dict]:
    import yfinance as yf

    out: List[dict] = []
    offset = 0
    while True:
        for attempt in range(3):
            try:
                r = yf.screen(_query(industry), size=PAGE, offset=offset, sortField="intradaymarketcap",
                              sortAsc=False)
                break
            except Exception as exc:
                if attempt == 2:
                    raise
                logger.info("top50 screener retry (%s): %s", industry, type(exc).__name__)
                time.sleep(5 * (attempt + 1))
        quotes = r.get("quotes") or []
        out.extend(quotes)
        offset += len(quotes)
        if not quotes or offset >= (r.get("total") or 0):
            return out
        time.sleep(PAUSE_SECONDS)


def run(restrict_to: Optional[Set[str]] = None) -> Dict[str, dict]:
    """{symbol: quote + industry + theme_id} for screened S&P 1500 stocks.

    Raises if every industry query failed (the run then fails and the last list stays).
    """
    restrict_to = universe() if restrict_to is None else restrict_to
    found: Dict[str, dict] = {}
    failed = []
    for theme in themes.THEMES:
        for industry in theme["industries"]:
            try:
                quotes = _screen_industry(industry)
            except Exception as exc:
                failed.append(industry)
                logger.warning("top50 screener failed for %s: %s", industry, type(exc).__name__)
                continue
            for q in quotes:
                sym = str(q.get("symbol", "")).upper()
                if sym in restrict_to:
                    found[sym] = {**{k: q.get(k) for k in QUOTE_KEYS}, "symbol": sym,
                                  "industry": industry, "theme_id": theme["id"]}
            time.sleep(PAUSE_SECONDS)
    if failed and not found:
        raise RuntimeError(f"Yahoo screener failed for all {len(failed)} industries")
    if failed:
        logger.warning("top50 screener: %d industries failed: %s", len(failed), ", ".join(failed))
    return found
