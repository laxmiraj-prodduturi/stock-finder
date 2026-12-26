"""
Daily Picks pipeline as one function: build_snapshot().

The Daily Picks page and its trade plans
all call this, so a card, its plan and any order come from the same quotes,
bars, setup and moment in time.

    discover → real-time quote pre-filter → validate & rank → setup → plan
    (→ news/SEC context and AI research notes for the page; the page skips both)

Market-wide discovery needs Tradier quotes (security type, last-trade time,
bid/ask). Without Tradier the snapshot falls back to the fixed watchlist and
says so in `warnings`.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

import pandas as pd

from api import daily_picks, market_calendar, news, pick_research, universe
from api.alpaca import AlpacaData

logger = logging.getLogger(__name__)

# Hand-made watchlist: the fallback universe; tier only breaks ranking ties.
WATCHLIST_TIERS: List[dict] = [
    # S — highest priority
    {"symbol": "NVDA",  "tier": "S", "tier_weight": 4},
    {"symbol": "AMD",   "tier": "S", "tier_weight": 4},
    {"symbol": "PLTR",  "tier": "S", "tier_weight": 4},
    {"symbol": "TSLA",  "tier": "S", "tier_weight": 4},
    {"symbol": "MARA",  "tier": "S", "tier_weight": 4},
    # A
    {"symbol": "SOFI",  "tier": "A", "tier_weight": 3},
    {"symbol": "AFRM",  "tier": "A", "tier_weight": 3},
    {"symbol": "HOOD",  "tier": "A", "tier_weight": 3},
    {"symbol": "RKLB",  "tier": "A", "tier_weight": 3},
    {"symbol": "SOUN",  "tier": "A", "tier_weight": 3},
    {"symbol": "ACHR",  "tier": "A", "tier_weight": 3},
    {"symbol": "CRDO",  "tier": "A", "tier_weight": 3},
    {"symbol": "SMCI",  "tier": "A", "tier_weight": 3},
    {"symbol": "UBER",  "tier": "A", "tier_weight": 3},
    # B
    {"symbol": "NET",   "tier": "B", "tier_weight": 2},
    {"symbol": "DELL",  "tier": "B", "tier_weight": 2},
    {"symbol": "IONQ",  "tier": "B", "tier_weight": 2},
    {"symbol": "BBAI",  "tier": "B", "tier_weight": 2},
    {"symbol": "SNAP",  "tier": "B", "tier_weight": 2},
    {"symbol": "LYFT",  "tier": "B", "tier_weight": 2},
    {"symbol": "DKNG",  "tier": "B", "tier_weight": 2},
    {"symbol": "IREN",  "tier": "B", "tier_weight": 2},
    {"symbol": "CLSK",  "tier": "B", "tier_weight": 2},
    {"symbol": "HIMS",  "tier": "B", "tier_weight": 2},
    # C
    {"symbol": "PATH",  "tier": "C", "tier_weight": 1},
    {"symbol": "GTLB",  "tier": "C", "tier_weight": 1},
    {"symbol": "TWLO",  "tier": "C", "tier_weight": 1},
    {"symbol": "CELH",  "tier": "C", "tier_weight": 1},
    {"symbol": "LUNR",  "tier": "C", "tier_weight": 1},
    {"symbol": "RXRX",  "tier": "C", "tier_weight": 1},
    {"symbol": "OSCR",  "tier": "C", "tier_weight": 1},
    {"symbol": "JOBY",  "tier": "C", "tier_weight": 1},
    {"symbol": "RIVN",  "tier": "C", "tier_weight": 1},
]

# Neutral labels: tiers are preferences, not claims about today's news.
TIER_LABELS = {"S": "Priority 1", "A": "Priority 2", "B": "Priority 3", "C": "Priority 4"}


# ── Bars (yfinance) with a per-day cache ─────────────────────────────────────

def download_bars(symbols: List[str], *, period: str, interval: str) -> Dict[str, pd.DataFrame]:
    """One batched yfinance download, split per symbol (naive ET index)."""
    import yfinance as yf
    if not symbols:
        return {}
    # Yahoo writes share classes with a dash (BRK-B); Alpaca/Tradier use a dot
    yf_syms = {s.replace(".", "-"): s for s in symbols}
    try:
        df = yf.download(list(yf_syms), period=period, interval=interval, group_by="ticker",
                         auto_adjust=False, progress=False, threads=True)
    except Exception:
        logger.exception("yfinance download failed (%s, %s)", period, interval)
        return {}
    return {yf_syms[k]: v for k, v in daily_picks.split_by_symbol(df, list(yf_syms)).items()}


# History for completed sessions doesn't change during the day, so each
# symbol's daily bars and prior-day 5-min bars are downloaded once per ET day
# (daily bars again after the close). Only today's 5-min bars are re-fetched.
_bar_cache: Dict[tuple, tuple] = {}
_bar_cache_lock = threading.Lock()


def _cached_bars(symbols, *, period, interval, stamp, transform=None):
    with _bar_cache_lock:
        missing = [s for s in symbols if _bar_cache.get((s, interval), (None,))[0] != stamp]
    if missing:
        fresh = download_bars(missing, period=period, interval=interval)
        with _bar_cache_lock:
            for s, frame in fresh.items():
                _bar_cache[(s, interval)] = (stamp, transform(frame) if transform else frame)
    with _bar_cache_lock:
        return {s: _bar_cache[(s, interval)][1] for s in symbols
                if _bar_cache.get((s, interval), (None,))[0] == stamp}


def daily_bars(symbols, now, phase):
    return _cached_bars(symbols, period="3mo", interval="1d", stamp=(now.date(), phase == "closed"))


def intraday_bars(symbols, now):
    """Prior sessions' 5-min bars (cached for the day) + today's bars (fresh)."""
    today = now.date()
    history = _cached_bars(symbols, period="1mo", interval="5m", stamp=(today,),
                           transform=lambda f: f[pd.to_datetime(f.index).date < today])
    todays = download_bars(symbols, period="1d", interval="5m")
    out = {}
    for s in symbols:
        parts = [f for f in (history.get(s), todays.get(s)) if f is not None and not f.empty]
        if parts:
            out[s] = pd.concat(parts)
    return out


def batch_quotes(market, symbols: List[str], chunk: int = 150) -> dict:
    quotes: dict = {}
    for i in range(0, len(symbols), chunk):
        try:
            quotes.update(market.fetch_batch_quotes(symbols[i:i + chunk]))
        except Exception:
            logger.exception("quote fetch failed for %d symbols", len(symbols[i:i + chunk]))
    return quotes


def has_full_quotes(market) -> bool:
    """Tradier quotes carry type, last-trade time and bid/ask — needed for
    market-wide discovery. Yahoo's don't."""
    return type(market).__name__ == "TradierMarketProvider"


# ── Snapshot ─────────────────────────────────────────────────────────────────

def build_snapshot(
    *,
    market,
    alpaca: Optional[AlpacaData],
    now: Optional[datetime] = None,
    max_picks: int = 5,
    max_price: float = 150.0,
    min_price: float = universe.MIN_PRICE,
    min_rvol: float = daily_picks.MIN_RVOL_OPEN,
    source: str = "auto",
    risk_dollars: float = daily_picks.DEFAULT_RISK_DOLLARS,
    with_context: bool = True,
) -> dict:
    """Everything Daily Picks shows — and the page trades — from one moment.

    Returns `setups` (setup_detected, ranked by RVOL) and `watchlist` (all other
    eligible names, ranked by RVOL/activity), each pick with its `plan`.
    """
    now = (now or datetime.now(daily_picks.ET)).astimezone(daily_picks.ET)
    phase = daily_picks.session_phase(now)
    session = market_calendar.session_info(now.date())
    tier_map = {row["symbol"]: row for row in WATCHLIST_TIERS}
    warnings: List[str] = []
    if not session["confirmed"]:
        warnings.append("Exchange calendar unavailable — assuming a regular weekday session")

    if not has_full_quotes(market) and source != "watchlist":
        warnings.append("Market-wide discovery needs Tradier quotes (security type, last-trade time, "
                        "bid/ask); showing the fixed watchlist instead")
        source = "watchlist"

    disc = universe.discover(alpaca, WATCHLIST_TIERS, now, source)
    quotes = batch_quotes(market, list(disc.symbols))
    # Pre-market: Tradier's 'last' may not include pre-market trades — use the
    # latest IEX trade the gapper scan found (same overlay the plans use)
    for sym, price in disc.prices.items():
        if sym in quotes:
            quotes[sym] = {**quotes[sym], "last": price, "price_source": "iex_premarket"}
    candidates, prefilter_reasons = universe.prefilter(disc, quotes, phase=phase, max_price=max_price,
                                                       min_price=min_price, now_epoch=now.timestamp())

    d_bars = daily_bars(candidates, now, phase)
    i_bars = intraday_bars(candidates, now) if phase == "open" else {}

    eligible, excluded = [], []
    for sym in candidates:
        meta = tier_map.get(sym, {"tier": None, "tier_weight": 0})
        row = daily_picks.evaluate_symbol(
            symbol=sym, tier=meta["tier"], tier_weight=meta["tier_weight"], quote=quotes.get(sym),
            daily=d_bars.get(sym), intraday=i_bars.get(sym), now=now, max_price=max_price,
            min_price=min_price, min_rvol=min_rvol,
        )
        if not row["eligible"]:
            excluded.append({"symbol": sym, "reason": row["reason"]})
            continue
        row.pop("eligible", None)
        row.pop("reason", None)
        row["tier_label"] = TIER_LABELS.get(row["tier"]) if row["tier"] else None
        row["sources"] = disc.symbols.get(sym, [])
        row["score"] = row["rank_value"]
        row["price_source"] = quotes.get(sym, {}).get("price_source", "tradier")
        row["company"] = quotes.get(sym, {}).get("description")
        row["plan"] = daily_picks.build_plan(row, risk_dollars=risk_dollars)
        eligible.append(row)

    ranked = daily_picks.rank(eligible)
    setups = [r for r in ranked if r["status"] == daily_picks.SETUP_DETECTED][:max_picks]
    watchlist = [r for r in ranked if r["status"] != daily_picks.SETUP_DETECTED][:max_picks]

    news_sources = None
    research_usage = None
    if with_context:
        news_sources = enrich_with_context(setups + watchlist, now, alpaca)
        # Research only: notes are written in the background and shown on the
        # page. Nothing in ranking, plans or the page reads them.
        for pick in setups + watchlist:
            pick["research"] = pick_research.request(pick, now)
        research_usage = pick_research.usage()

    return {
        "snapshot_at": now.isoformat(timespec="seconds"),
        "phase": phase,
        "session": {"hours": [t.strftime("%H:%M") for t in session["hours"]] if session["hours"] else None,
                    "confirmed": session["confirmed"], "early_close": session["early_close"]},
        "setups": setups,
        "watchlist": watchlist,
        "picks": setups + watchlist,     # combined, setups first (kept for older clients)
        "pick_count": len(setups) + len(watchlist),
        "rank_basis": (setups or watchlist)[0]["rank_basis"] if (setups or watchlist) else None,
        "universe": universe_report(disc, now, len(candidates), prefilter_reasons),
        "quote_source": "tradier" if has_full_quotes(market) else "yahoo",
        "news_sources": news_sources,
        "research": research_usage,
        "warnings": warnings,
        "excluded_count": len(excluded),
        "excluded": excluded,
        "max_price": max_price,
    }


def universe_report(disc: universe.Discovery, now: datetime, n_candidates: int, reasons) -> dict:
    """What was actually observed about the discovery source — no assumptions
    about plan entitlements or delay."""
    as_of = universe.parse_utc(disc.as_of)
    age = int((now - as_of).total_seconds()) if as_of else None
    return {
        "source": disc.source,
        "as_of": disc.as_of,
        "age_seconds": age,
        # Age is measured; whether the feed is *intentionally* delayed is unknown
        "stale": (age is not None and age > 20 * 60),
        "note": disc.note,
        "fallback_reasons": disc.fallback_reasons,
        "discovered": len(disc.symbols),
        "candidates": n_candidates,
        "prefiltered_out": dict(reasons.most_common()),
    }


def plans_for(symbols: List[str], *, market, alpaca, now=None, risk_dollars=50.0,
              stop_loss=None, target_gain=None) -> List[dict]:
    """Plans for explicit symbols, evaluated the same way as build_snapshot()."""
    now = (now or datetime.now(daily_picks.ET)).astimezone(daily_picks.ET)
    phase = daily_picks.session_phase(now)
    quotes = batch_quotes(market, symbols)
    d_bars = daily_bars(symbols, now, phase)
    i_bars = intraday_bars(symbols, now) if phase == "open" else {}
    out = []
    for sym in symbols:
        row = daily_picks.evaluate_symbol(
            symbol=sym, tier=None, tier_weight=0, quote=quotes.get(sym), daily=d_bars.get(sym),
            intraday=i_bars.get(sym), now=now, max_price=1e9, min_price=0.01, min_rvol=0.0,
        )
        if not row["eligible"]:
            out.append({"symbol": sym, "error": row["reason"]})
            continue
        plan = daily_picks.build_plan(row, risk_dollars=risk_dollars, stop_loss=stop_loss,
                                      target_gain=target_gain)
        out.append(plan or {"symbol": sym, "error": "no ATR/price"})
    return out


# ── Context for the page (not used for selection or orders) ──────────────────

def enrich_with_context(picks: List[dict], now: datetime, alpaca) -> dict:
    """SEC filings, headlines and the earnings flag for each pick."""
    if not picks:
        return {"headlines": [], "filings": None, "filings_unavailable": "no picks"}
    since = news.default_since(now)
    providers = news.headline_providers(alpaca)
    used: set = set()
    filings_state = {"ok": news.edgar_enabled(), "reason": news.edgar_disabled_reason()}

    def for_pick(pick: dict) -> None:
        items, names = news.merged_headlines(pick["symbol"], since, providers, company=pick.get("company"))
        pick["news"] = items
        pick["news_providers"] = names
        used.update(names)
        pick["filings"] = []
        if filings_state["ok"]:
            try:
                pick["filings"] = news.edgar().current_reports(pick["symbol"], since)[:3]
            except Exception as exc:
                logger.warning("EDGAR lookup failed for %s: %s", pick["symbol"], type(exc).__name__)
                filings_state["ok"] = False
                filings_state["reason"] = f"EDGAR error ({type(exc).__name__})"
        news.summarize(pick)

    with ThreadPoolExecutor(max_workers=len(picks)) as ex:
        list(ex.map(for_pick, picks))
    _flag_earnings(picks)
    return {"headlines": sorted(used), "filings": "sec" if filings_state["ok"] else None,
            "filings_unavailable": None if filings_state["ok"] else filings_state["reason"]}


_ET = daily_picks.ET
_symbol_meta_cache: dict = {}


def _fetch_symbol_meta(symbol: str) -> dict:
    """Fetch sector, short interest %, and earnings proximity from yfinance. Cached daily."""
    today_str = datetime.now(_ET).date().isoformat()
    cache_key = f"{symbol}:{today_str}"
    if cache_key in _symbol_meta_cache:
        return _symbol_meta_cache[cache_key]

    result: dict = {"sector": None, "short_pct": None, "earnings_blackout": False}
    try:
        import yfinance as yf

        tk = yf.Ticker(symbol)
        info = tk.info or {}
        result["sector"] = info.get("sector")
        raw_si = info.get("shortPercentOfFloat")
        result["short_pct"] = float(raw_si) if raw_si is not None else None

        # Earnings proximity check (3-day window)
        try:
            cal = tk.calendar
            today = datetime.now(_ET).date()
            cutoff = today + timedelta(days=3)
            dates: list = []
            if isinstance(cal, dict):
                raw = cal.get("Earnings Date", [])
                dates = raw if isinstance(raw, list) else ([raw] if raw else [])
            elif hasattr(cal, "loc"):
                try:
                    raw = cal.loc["Earnings Date"]
                    dates = raw.tolist() if hasattr(raw, "tolist") else [raw]
                except Exception:
                    dates = []
            for d in dates:
                if d is None:
                    continue
                if hasattr(d, "date"):
                    d = d.date()
                elif isinstance(d, str):
                    try:
                        d = date.fromisoformat(d[:10])
                    except Exception:
                        continue
                if isinstance(d, date) and today <= d <= cutoff:
                    result["earnings_blackout"] = True
                    break
        except Exception:
            pass
    except Exception:
        logger.debug("_fetch_symbol_meta: yfinance lookup failed for %s", symbol)

    _symbol_meta_cache[cache_key] = result
    return result


def _flag_earnings(picks: List[dict]) -> None:
    """Earnings-within-3-days flag (yfinance calendar, cached daily)."""
    with ThreadPoolExecutor(max_workers=max(len(picks), 1)) as ex:
        futures = {ex.submit(_fetch_symbol_meta, p["symbol"]): p for p in picks}
        for future in as_completed(futures):
            try:
                futures[future]["earnings_within_3d"] = bool(future.result().get("earnings_blackout"))
            except Exception:
                futures[future]["earnings_within_3d"] = None
