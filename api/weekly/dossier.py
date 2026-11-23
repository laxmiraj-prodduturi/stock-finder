"""
The facts each stock is judged on, all from real data sources (no model involved):

  prices      1 year of daily bars from Yahoo (yfinance)      → trend, momentum, ATR, RSI, 52-week range
  fundamentals the latest Top 50 run's metrics (Finnhub + Yahoo screener)
  earnings    Finnhub earnings calendar for the trading week   → stocks reporting that week are excluded
  headlines   last 7 days: Finnhub + Alpaca/Benzinga, Yahoo as fallback (api.news)
  filings     SEC 8-K / 6-K of the last 14 days, when SEC_USER_AGENT is set (api.news.Edgar)
  market      SPY trend and VIX

The code ranks the candidates on the numbers first (tech_score) and only the strongest
WEEKLY_MAX_CANDIDATES go to the model, which keeps a run on a small machine to ~10–20 minutes.
"""
from __future__ import annotations

import logging
import math
import os
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

MIN_PRICE = 5.0
MIN_DOLLAR_VOLUME = 10e6   # 20-day average, so a week's position can be entered and left


# ── indicators (pure) ────────────────────────────────────────────────────────

def _r(v, n=2):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else round(float(v), n)


def technicals(df) -> Optional[dict]:
    """Indicators from daily OHLCV bars (oldest first). None with fewer than 60 bars."""
    if df is None or len(df) < 60:
        return None
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    close = float(c.iloc[-1])
    prev = c.shift(1)
    tr = (h - l).combine((h - prev).abs(), max).combine((l - prev).abs(), max)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    rsi = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)

    def ret(n):
        return (close / float(c.iloc[-1 - n]) - 1) * 100 if len(c) > n else None

    def sma(n):
        return float(c.tail(n).mean()) if len(c) >= n else None

    year = df.tail(252)
    hi, lo = float(year["High"].max()), float(year["Low"].min())
    dollar_vol = float((c * v).tail(20).mean())
    s20, s50, s200 = sma(20), sma(50), sma(200)
    last_ts = df.index[-1]
    return {
        "close": _r(close), "close_date": str(getattr(last_ts, "date", lambda: last_ts)()),
        "sma20": _r(s20), "sma50": _r(s50), "sma200": _r(s200), "rsi14": _r(rsi, 1), "atr14": _r(atr, 3),
        "atr_pct": _r(atr / close * 100), "ret_1w": _r(ret(5)), "ret_1m": _r(ret(21)), "ret_3m": _r(ret(63)),
        "high_52w": _r(hi), "low_52w": _r(lo), "pct_from_high": _r((close / hi - 1) * 100),
        "low_20d": _r(float(l.tail(20).min())), "high_20d": _r(float(h.tail(20).max())),
        "avg_dollar_volume": _r(dollar_vol, 0),
        "volume_ratio_5_50": _r(float(v.tail(5).mean()) / float(v.tail(50).mean()) if float(v.tail(50).mean()) else None),
        "dist_sma20_atr": _r((close - s20) / atr if s20 and atr else None),
    }


def _band(x: Optional[float], lo: float, hi: float, fade: float) -> float:
    """1 inside [lo, hi], falling linearly to 0 at `fade` outside it."""
    if x is None:
        return 0.0
    if lo <= x <= hi:
        return 1.0
    d = lo - x if x < lo else x - hi
    return max(0.0, 1 - d / fade)


def tech_score(t: dict, spy: Optional[dict]) -> float:
    """0–100 swing-setup score from the numbers alone: trend 35, relative strength 25,
    entry location 20, tradability 20. Used to choose what the model reviews, not to pick."""
    s = 0.0
    if t.get("sma50") and t["close"] > t["sma50"]:
        s += 10
    if t.get("sma200") and t["close"] > t["sma200"]:
        s += 10
    if t.get("sma50") and t.get("sma200") and t["sma50"] > t["sma200"]:
        s += 10
    if t.get("sma20") and t.get("sma50") and t["sma20"] > t["sma50"]:
        s += 5
    rel = (t.get("ret_3m") or 0) - ((spy or {}).get("ret_3m") or 0)
    s += 25 * _band(rel, 5, 40, 25)
    s += 12 * _band(t.get("dist_sma20_atr"), -0.5, 1.5, 1.5)   # near the 20-day average, not stretched
    s += 8 * _band(t.get("rsi14"), 45, 68, 12)
    s += 10 * _band(t.get("atr_pct"), 1.2, 4.5, 2.5)
    s += 10 * _band(math.log10(max(t.get("avg_dollar_volume") or 1, 1)), 7.7, 12, 0.7)  # ≥ ~$50M a day
    return round(s, 1)


def exclusion(t: Optional[dict], earnings_on: Optional[str]) -> Optional[str]:
    if t is None:
        return "not enough price history"
    if (t.get("close") or 0) < MIN_PRICE:
        return f"price under ${MIN_PRICE:.0f}"
    if (t.get("avg_dollar_volume") or 0) < MIN_DOLLAR_VOLUME:
        return "average daily dollar volume under $10M"
    if earnings_on:
        return f"reports earnings on {earnings_on}, during the trading week"
    return None


# ── data sources ─────────────────────────────────────────────────────────────

def history(symbols: List[str]) -> Dict[str, object]:
    """{symbol: daily OHLCV DataFrame} for 1 year, from Yahoo. Missing symbols are left out."""
    import yfinance as yf
    out: Dict[str, object] = {}
    if not symbols:
        return out
    data = yf.download(symbols, period="1y", interval="1d", auto_adjust=True, group_by="ticker",
                       threads=True, progress=False)
    for sym in symbols:
        try:
            df = data[sym] if len(symbols) > 1 else data
            df = df.dropna(subset=["Close"])
            if len(df):
                out[sym] = df
        except KeyError:
            continue
    return out


def vix_level() -> Optional[float]:
    try:
        import yfinance as yf
        h = yf.Ticker("^VIX").history(period="5d", interval="1d")
        return _r(float(h["Close"].iloc[-1])) if len(h) else None
    except Exception as exc:
        logger.info("weekly: VIX fetch failed: %s", type(exc).__name__)
        return None


def earnings_in(start: date, end: date) -> Tuple[Dict[str, str], Optional[str]]:
    """({symbol: date} reporting between start and end, from Finnhub), or ({}, why not)."""
    key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not key:
        return {}, "FINNHUB_API_KEY not set: earnings dates unknown"
    try:
        r = requests.get("https://finnhub.io/api/v1/calendar/earnings",
                         params={"from": start.isoformat(), "to": end.isoformat(), "token": key}, timeout=20)
        r.raise_for_status()
        rows = r.json().get("earningsCalendar") or []
    except Exception as exc:
        return {}, f"earnings calendar unavailable ({type(exc).__name__})"
    out: Dict[str, str] = {}
    for row in rows:
        sym, d = row.get("symbol"), row.get("date")
        if sym and d and (sym not in out or d < out[sym]):
            out[sym] = d
    return out, None


def headlines(symbol: str, company: Optional[str], since: datetime, limit: int = 6) -> List[dict]:
    from api import news
    from api.alpaca import AlpacaData
    try:
        items, _ = news.merged_headlines(symbol, since, news.headline_providers(AlpacaData.from_env()),
                                         limit=limit, company=company)
    except Exception as exc:
        logger.info("weekly: headlines failed for %s: %s", symbol, type(exc).__name__)
        return []
    return [{"title": it.get("title"), "url": it.get("url"), "published": it.get("published"),
             "source": it.get("source"), "catalysts": it.get("catalysts") or []} for it in items]


def filings(symbol: str, since: datetime) -> List[dict]:
    from api import news
    if not news.edgar_enabled():
        return []
    try:
        return news.edgar().current_reports(symbol, since)[:5]
    except Exception as exc:
        logger.info("weekly: SEC filings failed for %s: %s", symbol, type(exc).__name__)
        return []


# ── market and per-stock text for the model ──────────────────────────────────

def market_context(spy: Optional[dict], vix: Optional[float]) -> dict:
    trend = "unknown"
    if spy and spy.get("sma50") and spy.get("sma200"):
        above50, above200 = spy["close"] > spy["sma50"], spy["close"] > spy["sma200"]
        trend = ("uptrend" if above50 and above200 else "pullback within uptrend" if above200
                 else "downtrend" if not above50 else "rebound below 200-day")
    return {"spy": spy, "vix": vix, "spy_trend": trend}


def market_text(mkt: dict) -> str:
    s = mkt.get("spy") or {}
    return (f"SPY {s.get('close')} on {s.get('close_date')}: 1-week {s.get('ret_1w')}%, 1-month {s.get('ret_1m')}%, "
            f"50-day avg {s.get('sma50')}, 200-day avg {s.get('sma200')} → {mkt.get('spy_trend')}. "
            f"VIX {mkt.get('vix') if mkt.get('vix') is not None else 'unknown'}.")


def _fmt(v, suffix=""):
    return "n/a" if v is None else f"{v}{suffix}"


def stock_text(sym: str, d: dict) -> str:
    """The fact sheet the model reads for one stock."""
    t, f = d["tech"], d.get("fundamentals") or {}
    lines = [
        f"STOCK {sym} — {d.get('name') or ''} ({d.get('theme') or 'theme n/a'})",
        f"Price {t['close']} (close {t['close_date']}). Returns: 1 week {_fmt(t['ret_1w'], '%')}, "
        f"1 month {_fmt(t['ret_1m'], '%')}, 3 months {_fmt(t['ret_3m'], '%')}.",
        f"Averages: 20-day {t['sma20']}, 50-day {t['sma50']}, 200-day {_fmt(t['sma200'])}. "
        f"Price is {_fmt(t['dist_sma20_atr'])} ATRs from the 20-day average.",
        f"RSI(14) {t['rsi14']}. ATR(14) {t['atr14']} ({t['atr_pct']}% of price). "
        f"20-day range {t['low_20d']}–{t['high_20d']}. 52-week range {t['low_52w']}–{t['high_52w']} "
        f"({t['pct_from_high']}% from the high).",
        f"Volume last 5 days vs 50-day average: {_fmt(t['volume_ratio_5_50'])}x. "
        f"Avg daily dollar volume ${(t['avg_dollar_volume'] or 0) / 1e6:.0f}M.",
        f"Fundamentals (latest fiscal year {f.get('latest_fy') or 'n/a'}): revenue growth 3y {_fmt(f.get('rev_cagr'), '%/yr')}, "
        f"TTM {_fmt(f.get('revenue_ttm_growth'), '%')}; operating margin {_fmt(f.get('op_margin'), '%')}; "
        f"FCF margin {_fmt(f.get('fcf_margin'), '%')}; ROIC avg {_fmt(f.get('roic_avg'), '%')}; "
        f"debt/equity {_fmt(f.get('debt_to_equity'))}; P/E {_fmt(f.get('pe'))}, forward P/E {_fmt(f.get('forward_pe'))}.",
        f"Next earnings: {d.get('earnings_next') or 'not within the trading week'}.",
    ]
    news = d.get("news") or []
    lines.append("Headlines, last 7 days:" if news else "Headlines, last 7 days: none found.")
    for n in news:
        lines.append(f"- {(n.get('published') or '')[:10]} {n.get('source') or ''}: {n.get('title')}")
    fl = d.get("filings") or []
    if fl:
        lines.append("SEC filings, last 14 days:")
        for x in fl:
            lines.append(f"- {(x.get('published') or '')[:10]} {x.get('title') or ''}")
    return "\n".join(str(s) for s in lines)


def round_vals(d: dict, n: int = 2) -> dict:
    return {k: (round(v, n) if isinstance(v, float) else v) for k, v in d.items()}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def news_since(now: datetime) -> datetime:
    return now - timedelta(days=7)
