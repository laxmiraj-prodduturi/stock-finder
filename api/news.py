"""
News and catalysts for Daily Picks.

Two independent layers:

1. Verified catalysts — SEC EDGAR 8-K / 6-K filings (free, no key). Each
   filing lists item codes, e.g. 2.02 = results of operations (earnings),
   1.01 = material agreement, 5.02 = executive change. These are official
   disclosures, not keyword guesses.

2. Headlines — first provider that returns articles, in this order:
     Finnhub (FINNHUB_API_KEY) → Alpaca/Benzinga (ALPACA_API_KEY/SECRET)
     → Yahoo via yfinance (no key, unofficial) → Tavily (TAVILY_API_KEY)
   Headlines get keyword tags (earnings, analyst, ...) that describe what the
   headline is about; they are not verified.

Every item has the same shape: {title, url, published (ISO UTC), source,
catalysts}.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

import requests

from api.alpaca import AlpacaData, news_by_symbol, tag_catalysts

logger = logging.getLogger(__name__)

# ── SEC EDGAR ─────────────────────────────────────────────────────────────────

# SEC's fair-access policy asks automated clients to identify themselves.
# Set SEC_USER_AGENT to "<app name> <contact email>" to use your own contact.
_DEFAULT_SEC_UA = "stock-finder/1.0 (research client; admin@example.com)"
_SEC_MIN_INTERVAL = 0.12           # stay well under SEC's 10 requests/second

# 8-K item code → catalyst label. 9.01 (exhibits) is omitted: it's attached to
# nearly every filing and says nothing on its own.
EDGAR_ITEMS = {
    "1.01": "material agreement",
    "1.02": "agreement terminated",
    "1.03": "bankruptcy",
    "2.01": "acquisition/disposal completed",
    "2.02": "earnings",
    "2.03": "new debt",
    "2.04": "debt acceleration",
    "2.05": "restructuring",
    "2.06": "impairment",
    "3.01": "delisting notice",
    "3.02": "share sale (dilution)",
    "3.03": "shareholder rights change",
    "4.01": "auditor change",
    "4.02": "restatement",
    "5.01": "change of control",
    "5.02": "executive change",
    "5.03": "bylaws change",
    "5.07": "shareholder vote",
    "7.01": "reg FD disclosure",
    "8.01": "other material event",
}


class Edgar:
    """Minimal EDGAR client: ticker→CIK map (cached daily) and recent 8-K/6-K."""

    def __init__(self, user_agent: Optional[str] = None, timeout: float = 10.0):
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": user_agent or os.environ.get("SEC_USER_AGENT") or _DEFAULT_SEC_UA,
            "Accept-Encoding": "gzip, deflate",
        })
        self._timeout = timeout
        self._ciks: Dict[str, int] = {}
        self._ciks_day: Optional[str] = None
        self._submissions: Dict[int, Tuple[float, dict]] = {}
        self._lock = threading.Lock()
        self._last_request = 0.0

    def _get(self, url: str) -> dict:
        with self._lock:  # global pacing for SEC fair access
            wait = _SEC_MIN_INTERVAL - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()
        r = self._session.get(url, timeout=self._timeout)
        r.raise_for_status()
        return r.json()

    def cik(self, ticker: str) -> Optional[int]:
        today = datetime.now(timezone.utc).date().isoformat()
        if self._ciks_day != today:
            data = self._get("https://www.sec.gov/files/company_tickers.json")
            self._ciks = {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}
            self._ciks_day = today
        t = ticker.upper()
        return self._ciks.get(t) or self._ciks.get(t.replace(".", "-"))

    def submissions(self, cik: int, ttl: float = 300) -> dict:
        hit = self._submissions.get(cik)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        data = self._get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
        self._submissions[cik] = (time.monotonic(), data)
        return data

    def current_reports(self, ticker: str, since: datetime, until: Optional[datetime] = None) -> List[dict]:
        """8-K / 6-K filings accepted in [since, until), newest first."""
        cik = self.cik(ticker)
        if not cik:
            return []
        return parse_current_reports(self.submissions(cik), cik, since, until)


def parse_current_reports(sub: dict, cik: int, since: datetime, until: Optional[datetime] = None) -> List[dict]:
    rec = (sub.get("filings") or {}).get("recent") or {}
    forms = rec.get("form") or []
    out = []
    for i, form in enumerate(forms):
        if form not in ("8-K", "8-K/A", "6-K"):
            continue
        accepted = _parse_edgar_time(rec["acceptanceDateTime"][i])
        if accepted is None or accepted < since or (until is not None and accepted >= until):
            continue
        codes = [c.strip() for c in (rec.get("items") or [""] * len(forms))[i].split(",") if c.strip()]
        labels = [EDGAR_ITEMS[c] for c in codes if c in EDGAR_ITEMS]
        accession = rec["accessionNumber"][i].replace("-", "")
        doc = (rec.get("primaryDocument") or [""] * len(forms))[i]
        out.append({
            "title": f"{form}: " + (", ".join(labels) if labels else "current report"),
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{doc}",
            "published": accepted.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": "sec",
            "form": form,
            "items": codes,
            "catalysts": labels,
        })
    out.sort(key=lambda f: f["published"], reverse=True)
    return out


def _parse_edgar_time(stamp: str) -> Optional[datetime]:
    try:
        return datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


# ── Headline providers ────────────────────────────────────────────────────────

def finnhub_news(symbol: str, since: datetime, key: str, limit: int = 3) -> List[dict]:
    today = datetime.now(timezone.utc).date()
    # Key goes in a header, never the URL, so it can't leak into logs or errors
    r = requests.get("https://finnhub.io/api/v1/company-news", timeout=10,
                     headers={"X-Finnhub-Token": key},
                     params={"symbol": symbol, "from": str(since.astimezone(timezone.utc).date()),
                             "to": str(today)})
    r.raise_for_status()
    items = []
    for a in r.json() or []:
        ts = datetime.fromtimestamp(int(a.get("datetime") or 0), tz=timezone.utc)
        if ts < since:
            continue
        items.append({
            "title": a.get("headline", ""),
            "url": a.get("url", ""),
            "published": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": (a.get("source") or "finnhub").lower(),
            "snippet": (a.get("summary") or "")[:200],
            "catalysts": tag_catalysts(a.get("headline", "")),
        })
    items.sort(key=lambda n: n["published"], reverse=True)
    return items[:limit]


def alpaca_news(symbol: str, since: datetime, alpaca: AlpacaData, limit: int = 3) -> List[dict]:
    articles = alpaca.news([symbol], start=since, limit=10)
    return news_by_symbol(articles, [symbol], per_symbol=limit)[symbol]


def yahoo_news(symbol: str, since: datetime, limit: int = 3) -> List[dict]:
    import yfinance as yf
    items = []
    for a in yf.Ticker(symbol).news or []:
        c = a.get("content", a)
        pub = c.get("pubDate") or c.get("displayTime")
        ts = None
        if pub:
            try:
                ts = datetime.strptime(pub[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            except ValueError:
                ts = None
        elif c.get("providerPublishTime"):
            ts = datetime.fromtimestamp(int(c["providerPublishTime"]), tz=timezone.utc)
        if ts is None or ts < since:
            continue
        url = ((c.get("canonicalUrl") or {}).get("url") if isinstance(c.get("canonicalUrl"), dict)
               else c.get("link")) or ""
        provider = c.get("provider")
        items.append({
            "title": c.get("title", ""),
            "url": url,
            "published": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": (provider.get("displayName") if isinstance(provider, dict) else c.get("publisher")) or "yahoo",
            "catalysts": tag_catalysts(c.get("title", "")),
        })
    items.sort(key=lambda n: n["published"], reverse=True)
    return items[:limit]


def tavily_news(symbol: str, since: datetime, key: str, limit: int = 3) -> List[dict]:
    r = requests.post("https://api.tavily.com/search", timeout=8, json={
        "api_key": key, "query": f"{symbol} stock news today", "search_depth": "basic",
        "max_results": limit, "include_answer": False,
    })
    r.raise_for_status()
    return [{
        "title": x.get("title", ""), "url": x.get("url", ""),
        "published": x.get("published_date", ""), "source": "web",
        "snippet": (x.get("content") or "")[:200], "catalysts": [],
    } for x in r.json().get("results", [])]


HeadlineFn = Callable[[str, datetime], List[dict]]


def headline_providers(alpaca: Optional[AlpacaData]) -> List[Tuple[str, HeadlineFn]]:
    """Configured headline providers, in preference order."""
    providers: List[Tuple[str, HeadlineFn]] = []
    fk = os.environ.get("FINNHUB_API_KEY", "").strip()
    if fk:
        providers.append(("finnhub", lambda s, since: finnhub_news(s, since, fk)))
    if alpaca is not None:
        providers.append(("benzinga", lambda s, since: alpaca_news(s, since, alpaca)))
    providers.append(("yahoo", yahoo_news))
    tk = os.environ.get("TAVILY_API_KEY", "").strip()
    if tk:
        providers.append(("tavily", lambda s, since: tavily_news(s, since, tk)))
    return providers


def first_headlines(symbol: str, since: datetime,
                    providers: List[Tuple[str, HeadlineFn]]) -> Tuple[List[dict], Optional[str]]:
    """Headlines from the first provider that returns any; (items, provider name)."""
    for name, fn in providers:
        try:
            items = fn(symbol, since)
        except Exception as exc:
            # Log only the error type / HTTP status: exception text can include
            # request URLs, and some providers authenticate via URL parameters.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            logger.info("headline provider %s failed for %s: %s%s", name, symbol,
                        type(exc).__name__, f" (HTTP {status})" if status else "")
            continue
        if items:
            return items, name
    return [], None


def summarize(pick: dict) -> None:
    """Set pick['catalysts'] (all tags) and pick['verified_catalysts'] (SEC only)."""
    verified = sorted({c for f in pick.get("filings", []) for c in f.get("catalysts", [])})
    tagged = {c for n in pick.get("news", []) for c in n.get("catalysts", [])}
    pick["verified_catalysts"] = verified
    pick["catalysts"] = sorted(tagged | set(verified))


_edgar: Optional[Edgar] = None


def edgar() -> Edgar:
    global _edgar
    if _edgar is None:
        _edgar = Edgar()
    return _edgar


def default_since(now: datetime) -> datetime:
    """News window: since the start of the previous weekday's afternoon (covers
    after-close releases and pre-market news), at least 36 hours."""
    return now - timedelta(hours=36 if now.weekday() not in (0, 6) else 84)
