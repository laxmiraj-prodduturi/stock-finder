"""
Point-in-time company fundamentals for backtests, from public records.

  company ids  the CIK column of the same monthly Wikipedia S&P 500 tables research.history
               uses, so companies that later left the index are included
  filings      SEC EDGAR "company facts": every reported value with the date it was filed
  raw prices   Alpaca daily closes without split adjustment, to turn a reported share count
               into a company value

`known_at(facts, day)` only ever sees values filed before `day`. Annual (10-K) figures are
used, so they can be up to about 15 months old. SEC asks automated clients to identify
themselves; set SEC_USER_AGENT to add your own contact.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import time
from datetime import date
from typing import Dict, Iterable, List, Optional

import pandas as pd
import requests

from research import history

logger = logging.getLogger(__name__)
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{}.json"
SEC_DIR = history.CACHE / "sec"

# field -> XBRL tags, best first
TAGS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet",
                "RevenuesNetOfInterestExpense"],
    "operating_income": ["OperatingIncomeLoss",
                         "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "cash_flow": ["NetCashProvidedByUsedInOperatingActivities",
                  "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "assets": ["Assets"],
    "cover_shares": ["EntityCommonStockSharesOutstanding"],
    "average_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
}
ANNUAL = {"revenue", "operating_income", "net_income", "cash_flow", "capex", "average_shares"}


# ── company ids ──────────────────────────────────────────────────────────────

def ciks_in_table(wikitext: str) -> Dict[str, str]:
    """{ticker: 10-digit CIK} from the constituents table's wikitext."""
    start = wikitext.find("{|")
    end = wikitext.find("\n|}", start)
    out = {}
    for row in wikitext[start:end if end > 0 else len(wikitext)].split("\n|-"):
        row = row.strip()
        if not row.startswith("|"):
            continue
        first = re.split(r"\|\||\n\|", row.lstrip("|"))[0].strip()
        m = history._TICKER_TPL.search(first)
        sym = history.norm_symbol(m.group(1) if m else (re.sub(r"[\[\]']", "", first).split() or [""])[-1])
        cik = re.search(r"(?<!\d)0\d{9}(?!\d)", row)
        if sym and cik:
            out[sym] = cik.group(0)
    return out


def fill_thin_months(tables: Dict[str, dict]) -> Dict[str, dict]:
    """Some page revisions parse to a few dozen companies (2019-02 to 04): use the month before."""
    last: dict = {}
    out = {}
    for month in sorted(tables):
        if len(tables[month]) >= 400:
            last = tables[month]
        out[month] = last or tables[month]
    return out


def monthly_ciks() -> Dict[str, Dict[str, str]]:
    """{'YYYY-MM': {ticker: CIK}} for the revisions research.history already picked."""
    path = SEC_DIR / "monthly_ciks.json"
    if path.exists():
        return fill_thin_months(json.loads(path.read_text()))
    picked = json.loads((history.CACHE / "sp500_monthly.json").read_text())
    revids = sorted({v["revid"] for v in picked.values()})
    tables: Dict[int, Dict[str, str]] = {}
    for k in range(0, len(revids), 50):
        js = history._wiki_get({"action": "query", "prop": "revisions", "revids": "|".join(map(str, revids[k:k + 50])),
                                "rvprop": "ids|content", "rvslots": "main", "format": "json"}, timeout=120)
        for rv in next(iter(js["query"]["pages"].values())).get("revisions", []):
            tables[rv["revid"]] = ciks_in_table(rv["slots"]["main"]["*"])
        time.sleep(2.0)
    out = {month: tables.get(v["revid"], {}) for month, v in picked.items()}
    SEC_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out))
    return fill_thin_months(out)


# ── filings ──────────────────────────────────────────────────────────────────

def slim(companyfacts: dict) -> Dict[str, List[list]]:
    """{field: [[period_end, filed, value, tag_rank], ...]} keeping only what the scores use."""
    out: Dict[str, List[list]] = {}
    facts = companyfacts.get("facts") or {}
    for field, tags in TAGS.items():
        rows = []
        for rank, tag in enumerate(tags):
            node = (facts.get("us-gaap") or {}).get(tag) or (facts.get("dei") or {}).get(tag) or {}
            for unit in (node.get("units") or {}).values():
                for f in unit:
                    if field in ANNUAL:
                        if not f.get("start"):
                            continue
                        if not 330 <= (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days <= 400:
                            continue
                    rows.append([f["end"], f["filed"], f["val"], rank])
        out[field] = sorted(rows)
    return out


def company(cik: str, session: requests.Session) -> Optional[dict]:
    """Slimmed facts for one company, cached; None if SEC has none."""
    path = SEC_DIR / "facts" / f"{cik}.json.gz"
    if path.exists():
        with gzip.open(path, "rt") as f:
            return json.load(f)
    time.sleep(0.25)      # well under SEC's 10 requests a second
    r = session.get(FACTS_URL.format(cik), timeout=60)
    if r.status_code != 404:
        r.raise_for_status()
    data = None if r.status_code == 404 else slim(r.json())
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as f:
        json.dump(data, f)
    return data


def companies(ciks: Iterable[str]) -> Dict[str, dict]:
    session = requests.Session()
    session.headers["User-Agent"] = os.environ.get("SEC_USER_AGENT", "").strip() or "stock-finder-research (personal backtesting)"
    out, ciks = {}, sorted(set(ciks))
    for n, cik in enumerate(ciks, 1):
        data = company(cik, session)
        if data:
            out[cik] = data
        if n % 100 == 0:
            logger.info("fundamentals: %d/%d companies", n, len(ciks))
    return out


def known_at(rows: List[list], day: str, max_age_days: int = 550) -> List[tuple]:
    """[(period_end, value)] newest period first, using only values filed before `day`.

    For each period the most recent filing (so a restatement counts only once it is public),
    preferring the better tag. Empty if the newest period is too old to be current."""
    best: Dict[str, tuple] = {}
    for end, filed, value, rank in rows:
        if filed >= day:
            continue
        key = (-rank, filed)
        if end not in best or key >= best[end][0]:
            best[end] = (key, value)
    out = [(end, best[end][1]) for end in sorted(best, reverse=True)]
    if not out or (date.fromisoformat(day) - date.fromisoformat(out[0][0])).days > max_age_days:
        return []
    return out


# ── raw prices ───────────────────────────────────────────────────────────────

def raw_closes(symbols: Iterable[str], start: date, end: date) -> pd.DataFrame:
    """Unadjusted daily closes, one column per symbol, cached."""
    path = history.CACHE / f"alpaca_raw_{start}_{end}.csv.gz"
    if path.exists():
        return pd.read_csv(path, index_col=0, parse_dates=True)
    symbols = sorted(set(symbols))
    session = history._alpaca_session()
    frames = {}
    for k in range(0, len(symbols), 50):
        for sym, bars in history._download(session, symbols[k:k + 50], start, end, adjustment="raw").items():
            if bars:
                s = pd.Series({pd.Timestamp(b["t"][:10]): b["c"] for b in bars})
                frames[sym] = s[~s.index.duplicated()]
        logger.info("fundamentals: raw prices %d/%d symbols", min(k + 50, len(symbols)), len(symbols))
    out = pd.DataFrame(frames).sort_index()
    out.to_csv(path, compression="gzip")
    return out
