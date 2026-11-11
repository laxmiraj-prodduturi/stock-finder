"""
Shared data loading for research scripts.

Bars come from yfinance (free): 5-minute bars cover only the last ~60 days,
daily bars a year. Downloads are cached under research/.cache/ (git-ignored),
keyed by ET date, so re-running a study the same day is instant.

    from research.data import sp1500, load_bars
    five, daily = load_bars(sp1500() + extra_symbols)
"""
from __future__ import annotations

import io
import pickle
import warnings
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

ET = ZoneInfo("America/New_York")
CACHE = Path(__file__).parent / ".cache"
UNIVERSE_FILE = Path(__file__).resolve().parent.parent / "api" / "data" / "sp1500.txt"

_WIKI = {
    "sp500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
    "sp400": "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
    "sp600": "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies",
}


def refresh_sp1500() -> List[str]:
    """Rebuild api/data/sp1500.txt from Wikipedia (needs `lxml`: pip install -e '.[research]')."""
    import requests
    tickers = set()
    for url in _WIKI.values():
        html = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (research script)"}, timeout=30).text
        table = pd.read_html(io.StringIO(html))[0]
        col = [c for c in table.columns if str(c).lower().startswith(("symbol", "ticker"))][0]
        tickers |= set(table[col].astype(str).str.replace(".", "-", regex=False))
    UNIVERSE_FILE.parent.mkdir(parents=True, exist_ok=True)
    UNIVERSE_FILE.write_text("\n".join(sorted(tickers)) + "\n")
    return sorted(tickers)


def sp1500() -> List[str]:
    """S&P 500 + 400 + 600 constituents (current membership — note survivorship)."""
    if not UNIVERSE_FILE.exists():
        return refresh_sp1500()
    return [t for t in UNIVERSE_FILE.read_text().split() if t]


def _split(df: pd.DataFrame, symbols: Iterable[str]) -> Dict[str, pd.DataFrame]:
    out = {}
    for s in symbols:
        try:
            part = df[s] if isinstance(df.columns, pd.MultiIndex) else df
        except KeyError:
            continue
        part = part.dropna(how="all")
        if part.empty:
            continue
        idx = pd.to_datetime(part.index)
        if idx.tz is not None:
            idx = idx.tz_convert(ET).tz_localize(None)
        part = part.copy()
        part.index = idx
        out[s] = part
    return out


def _download(symbols: List[str], period: str, interval: str, chunk: int = 100) -> Dict[str, pd.DataFrame]:
    import yfinance as yf
    warnings.filterwarnings("ignore")
    out: Dict[str, pd.DataFrame] = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i:i + chunk]
        df = yf.download(part, period=period, interval=interval, group_by="ticker",
                         progress=False, auto_adjust=False, threads=True)
        out.update(_split(df, part))
        print(f"  {interval}: {min(i + chunk, len(symbols))}/{len(symbols)}", flush=True)
    return out


def load_bars(symbols: Iterable[str], refresh: bool = False) -> Tuple[Dict[str, pd.DataFrame], Dict[str, pd.DataFrame]]:
    """(five_minute, daily) bars per symbol. 5-min bars are regular session only."""
    symbols = sorted(set(symbols))
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"bars_{datetime.now(ET).date()}.pkl"
    five: Dict[str, pd.DataFrame] = {}
    daily: Dict[str, pd.DataFrame] = {}
    if path.exists() and not refresh:
        five, daily = pickle.loads(path.read_bytes())
    missing = [s for s in symbols if s not in five or s not in daily]
    if missing:
        print(f"downloading bars for {len(missing)} symbols ...", flush=True)
        f = _download(missing, "60d", "5m")
        d = _download(missing, "1y", "1d")
        five.update({s: x.between_time("09:30", "15:55") for s, x in f.items()})
        daily.update(d)
        path.write_bytes(pickle.dumps((five, daily)))
    return ({s: five[s] for s in symbols if s in five}, {s: daily[s] for s in symbols if s in daily})


def trading_days(five: Dict[str, pd.DataFrame], complete_only: bool = True) -> List:
    """Dates present in the 5-min data; drops today's partial session by default."""
    days = sorted({d for x in five.values() for d in pd.to_datetime(x.index).date})
    today = datetime.now(ET).date()
    if complete_only and days and days[-1] == today and datetime.now(ET).hour < 16:
        days = days[:-1]
    return days
