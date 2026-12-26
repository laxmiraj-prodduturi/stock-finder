"""
Point-in-time historical data from official / public-record sources, for backtests.

  sp500 membership  the "List of S&P 500 companies" Wikipedia table as it stood at the start of
                    each month (the page's own revision history), so each date sees the index as it
                    was then, under the tickers of the time, including companies that later left it
  daily bars        Alpaca market-data API (official; split- and dividend-adjusted SIP bars from
                    2016), which keeps the history of delisted and acquired companies
  VIX               Cboe's official daily VIX history

Everything is cached under research/.cache/ (git-ignored). Known limits, stated on every report:
membership is monthly (a change mid-month shows from the next month); a few renamed tickers may
lack bars under their old symbol (coverage() measures it); no point-in-time fundamentals or
earnings dates in these free sources.

    from research import history
    members = history.members_at(date(2019, 3, 15))
    bars = history.daily_bars(sorted(members), date(2016, 1, 1), date(2026, 11, 20))
"""
from __future__ import annotations

import gzip
import io
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set

import pandas as pd
import requests

logger = logging.getLogger(__name__)

CACHE = Path(__file__).parent / ".cache"
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_PAGE = "List of S&P 500 companies"
UA = {"User-Agent": "stock-finder research (personal backtesting)"}
ALPACA_BARS = "https://data.alpaca.markets/v2/stocks/bars"
CBOE_VIX = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"


# ── S&P 500 membership by month ──────────────────────────────────────────────

def _months(start: date, end: date) -> List[str]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _wiki_get(params: dict, timeout: int = 60) -> dict:
    """GET the Wikipedia API politely: retries on 429/5xx, honouring Retry-After."""
    for attempt in range(8):
        r = requests.get(WIKI_API, params=params, headers=UA, timeout=timeout)
        if r.status_code == 429 or r.status_code >= 500:
            wait = float(r.headers.get("Retry-After") or 0) or min(120, 5 * 2 ** attempt)
            logger.info("history: Wikipedia asked us to wait %.0fs", wait)
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()
    return {}


def _revision_at(month: str) -> dict:
    js = _wiki_get({"action": "query", "prop": "revisions", "titles": WIKI_PAGE, "rvlimit": 1,
                    "rvstart": f"{month}-01T00:00:00Z", "rvdir": "older", "rvprop": "ids|timestamp", "format": "json"})
    return next(iter(js["query"]["pages"].values()))["revisions"][0]


def _members_in_revision(revid: int) -> Dict[str, str]:
    """{ticker: GICS sector} from one revision's constituents table."""
    js = _wiki_get({"action": "parse", "oldid": revid, "prop": "text", "format": "json"})
    table = pd.read_html(io.StringIO(js["parse"]["text"]["*"]))[0]
    sym_col = [c for c in table.columns if str(c).lower().startswith(("symbol", "ticker"))][0]
    sec_col = next((c for c in table.columns if "sector" in str(c).lower()), None)
    out = {}
    for _, row in table.iterrows():
        sym = norm_symbol(str(row[sym_col]))
        if sym:
            out[sym] = str(row[sec_col]).strip() if sec_col is not None else ""
    return out


def norm_symbol(raw: str) -> str:
    """Wikipedia ticker → Alpaca symbol: 'BRK-B' / 'BRK.B' → 'BRK.B'; '' for anything unusable."""
    import re
    sym = raw.strip().upper().replace("-", ".")
    return sym if re.fullmatch(r"[A-Z]{1,6}(\.[A-Z]{1,2})?", sym) else ""


def _revision_list(start: date, end: date) -> List[dict]:
    """Every revision id/timestamp from just before `start` to `end` (ids only: cheap)."""
    revs: List[dict] = []
    params = {"action": "query", "prop": "revisions", "titles": WIKI_PAGE, "rvlimit": "max", "rvdir": "newer",
              "rvstart": f"{start:%Y-%m-%d}T00:00:00Z", "rvend": f"{end:%Y-%m-%d}T23:59:59Z",
              "rvprop": "ids|timestamp", "format": "json"}
    while True:
        js = _wiki_get(params)
        revs += next(iter(js["query"]["pages"].values())).get("revisions", [])
        if "continue" not in js:
            break
        params.update(js["continue"])
        time.sleep(1.0)
    return [_revision_at(f"{start:%Y-%m}")] + revs   # the version in force on the first day


_TICKER_TPL = re.compile(r"\{\{\s*[A-Za-z]*(?:Symbol|symbol|NYSE|nyse|NASDAQ|Nasdaq|nasdaq|BZX|Cboe)[A-Za-z]*\s*\|\s*([A-Za-z.\-]+)")


def _members_from_wikitext(text: str) -> Dict[str, str]:
    """{ticker: sector} from the constituents table's wikitext (first table on the page)."""
    start = text.find("{|")
    end = text.find("\n|}", start)
    table = text[start:end if end > 0 else len(text)]
    rows = table.split("\n|-")
    sector_i = None
    out: Dict[str, str] = {}
    for row in rows:
        row = row.strip()
        if row.startswith("!"):
            heads = [h.strip() for h in re.split(r"!!|\n!", row.lstrip("!"))]
            sector_i = next((i for i, h in enumerate(heads) if "sector" in h.lower()), None)
            continue
        if not row.startswith("|"):
            continue
        cells = [c.strip() for c in re.split(r"\|\||\n\|", row.lstrip("|"))]
        m = _TICKER_TPL.search(cells[0]) if cells else None
        sym = norm_symbol(m.group(1) if m else re.sub(r"[\[\]']", "", cells[0]).split()[-1] if cells and cells[0] else "")
        if sym:
            sec = cells[sector_i] if sector_i is not None and sector_i < len(cells) else ""
            out[sym] = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", sec).strip()
    return out


def _wikitext_batch(revids: List[int]) -> Dict[int, Dict[str, str]]:
    out: Dict[int, Dict[str, str]] = {}
    for k in range(0, len(revids), 50):
        js = _wiki_get({"action": "query", "prop": "revisions", "revids": "|".join(map(str, revids[k:k + 50])),
                        "rvprop": "ids|content", "rvslots": "main", "format": "json"}, timeout=120)
        for rv in next(iter(js["query"]["pages"].values())).get("revisions", []):
            out[rv["revid"]] = _members_from_wikitext(rv["slots"]["main"]["*"])
        time.sleep(2.0)
    return out


def sp500_monthly(start: date = date(2016, 1, 1), end: Optional[date] = None) -> Dict[str, Dict[str, str]]:
    """{'YYYY-MM': {ticker: sector}}: membership at the start of each month (cached per month).

    Batched: one listing of revision ids, then the wikitext of up to 50 revisions per request."""
    end = end or date.today()
    path = CACHE / "sp500_monthly.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    this_month = f"{date.today():%Y-%m}"
    todo = [m for m in _months(start, end) if m not in data or m == this_month]
    if todo:
        first = date.fromisoformat(f"{todo[0]}-01")
        revs = _revision_list(first, end)
        pick: Dict[str, dict] = {}
        for month in todo:
            cutoff = f"{month}-01T00:00:00Z"
            before = [r for r in revs if r["timestamp"] < cutoff]
            if before:
                pick[month] = before[-1]
        members = _wikitext_batch(sorted({r["revid"] for r in pick.values()}))
        for month, rv in pick.items():
            if members.get(rv["revid"]):
                data[month] = {"revid": rv["revid"], "revision_date": rv["timestamp"][:10], "members": members[rv["revid"]]}
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
    return {m: v["members"] for m, v in data.items() if start.strftime("%Y-%m") <= m <= end.strftime("%Y-%m")}


def members_at(d: date, monthly: Optional[Dict[str, Dict[str, str]]] = None) -> Dict[str, str]:
    monthly = monthly or sp500_monthly(end=d)
    return monthly.get(f"{d:%Y-%m}", {})


# ── daily bars (Alpaca) ──────────────────────────────────────────────────────

def _alpaca_session() -> requests.Session:
    key, secret = os.environ.get("ALPACA_API_KEY", "").strip(), os.environ.get("ALPACA_API_SECRET", "").strip()
    if not key or not secret:
        raise RuntimeError("ALPACA_API_KEY / ALPACA_API_SECRET are needed for historical bars")
    s = requests.Session()
    s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
    return s


def _bar_path(sym: str) -> Path:
    return CACHE / "alpaca_daily" / f"{sym.replace('/', '_')}.csv.gz"


def _load_cached(sym: str) -> Optional[pd.DataFrame]:
    p = _bar_path(sym)
    if not p.exists():
        return None
    with gzip.open(p, "rt") as f:
        df = pd.read_csv(f, index_col=0, parse_dates=True)
    return df


def _save_cached(sym: str, df: pd.DataFrame, fetched_to: date) -> None:
    p = _bar_path(sym)
    p.parent.mkdir(parents=True, exist_ok=True)
    df = df.copy()
    df.attrs = {}
    with gzip.open(p, "wt") as f:
        df.to_csv(f)
    meta = CACHE / "alpaca_daily" / "_fetched.json"
    m = json.loads(meta.read_text()) if meta.exists() else {}
    m[sym] = fetched_to.isoformat()
    meta.write_text(json.dumps(m))


def _fetched_to() -> Dict[str, str]:
    meta = CACHE / "alpaca_daily" / "_fetched.json"
    return json.loads(meta.read_text()) if meta.exists() else {}


def _download(session: requests.Session, symbols: List[str], start: date, end: date,
              adjustment: str = "all") -> Dict[str, list]:
    """Bars for a batch; a batch Alpaca rejects (400, e.g. one unknown symbol) is retried in halves."""
    try:
        return _download_batch(session, symbols, start, end, adjustment)
    except requests.HTTPError as exc:
        if getattr(exc.response, "status_code", None) != 400:
            raise
        if len(symbols) == 1:
            logger.info("history: Alpaca rejected %s", symbols[0])
            return {symbols[0]: []}
        mid = len(symbols) // 2
        return {**_download(session, symbols[:mid], start, end, adjustment),
                **_download(session, symbols[mid:], start, end, adjustment)}


def _download_batch(session: requests.Session, symbols: List[str], start: date, end: date,
                    adjustment: str = "all") -> Dict[str, list]:
    out: Dict[str, list] = {s: [] for s in symbols}
    token = None
    while True:
        params = {"symbols": ",".join(symbols), "timeframe": "1Day", "start": start.isoformat(),
                  "end": end.isoformat(), "adjustment": adjustment, "feed": "sip", "limit": 10000}
        if token:
            params["page_token"] = token
        for attempt in range(5):
            r = session.get(ALPACA_BARS, params=params, timeout=60)
            if r.status_code == 429:
                time.sleep(3 * (attempt + 1))
                continue
            r.raise_for_status()
            break
        js = r.json()
        for sym, bars in (js.get("bars") or {}).items():
            out.setdefault(sym, []).extend(bars)
        token = js.get("next_page_token")
        if not token:
            return out


def daily_bars(symbols: Iterable[str], start: date, end: date, chunk: int = 50) -> Dict[str, pd.DataFrame]:
    """{symbol: OHLCV DataFrame indexed by date} from `start` to `end`, cached; symbols with no data are left out."""
    symbols = sorted({norm_symbol(s) for s in symbols} - {""})
    fetched = _fetched_to()
    need = [s for s in symbols if fetched.get(s, "") < end.isoformat()]
    if need:
        session = _alpaca_session()
        for k in range(0, len(need), chunk):
            part = need[k:k + chunk]
            got = _download(session, part, start, end)
            for sym in part:
                rows = got.get(sym) or []
                df = pd.DataFrame([{"Date": b["t"][:10], "Open": b["o"], "High": b["h"], "Low": b["l"], "Close": b["c"],
                                    "Volume": b["v"]} for b in rows])
                if not df.empty:
                    df["Date"] = pd.to_datetime(df["Date"])
                    df = df.drop_duplicates("Date").set_index("Date").sort_index()
                else:
                    df = pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
                _save_cached(sym, df, end)
            logger.info("history: daily bars %d/%d symbols", min(k + chunk, len(need)), len(need))
    out = {}
    for s in symbols:
        df = _load_cached(s)
        if df is not None and len(df):
            out[s] = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
    return out


# ── VIX (Cboe) ───────────────────────────────────────────────────────────────

def vix() -> pd.Series:
    """Daily VIX close indexed by date (refreshed once a day)."""
    path = CACHE / "vix.csv"
    if not path.exists() or datetime.fromtimestamp(path.stat().st_mtime).date() < date.today():
        r = requests.get(CBOE_VIX, headers=UA, timeout=30)
        r.raise_for_status()
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_text(r.text)
    df = pd.read_csv(path)
    df["DATE"] = pd.to_datetime(df["DATE"], format="%m/%d/%Y")
    return df.set_index("DATE")["CLOSE"].astype(float)


# ── coverage ─────────────────────────────────────────────────────────────────

def coverage(monthly: Dict[str, Dict[str, str]], bars: Dict[str, pd.DataFrame]) -> dict:
    """Share of point-in-time members with price data in their month (the honesty number on reports)."""
    total = have = 0
    missing: Dict[str, int] = {}
    for month, members in monthly.items():
        m_start = pd.Timestamp(f"{month}-01")
        m_end = m_start + pd.offsets.MonthEnd(0)
        for sym in members:
            total += 1
            df = bars.get(sym)
            if df is not None and len(df[(df.index >= m_start) & (df.index <= m_end)]):
                have += 1
            else:
                missing[sym] = missing.get(sym, 0) + 1
    worst = sorted(missing.items(), key=lambda kv: -kv[1])[:15]
    return {"member_months": total, "with_prices": have, "pct": round(have / total * 100, 2) if total else None,
            "most_missing": worst}
