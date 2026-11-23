"""
The radar's watcher: what to watch, and what changed. Runs every few minutes (watch_interval()).

What to watch (universe):
  holding   open or pending positions in Trade Research and Weekly Picks, from the trading server
  day_pick  today's Daily Picks (the AutoPilot list), computed here from 07:00 ET, every 30 minutes
  top50     the latest Top 50 list

Each tick: real-time quotes (Tradier); new headlines (Alpaca/Benzinga, real time) scored with
FinBERT; technical snapshots (today's 5-minute bars for holdings and day picks during the session,
daily bars for everyone). A stock goes on the research queue when:
  news       a new headline scores |s| >= RADAR_NEWS_THRESHOLD (default 0.5)
  technical  a new trigger event (ta.TRIGGERS: MACD cross, breakout, gap, opening-range break...)
  premarket  a day pick not checked yet today (07:30–09:30 ET)
  routine    no note for RADAR_STALE_DAYS (default 7; holdings 2)
Priority: holding 1, day pick 2, Top 50 3; routine reviews 4 (holdings 3).
Nothing runs the model here: the worker does, one task at a time.
"""
from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, time, timedelta, timezone
from typing import Dict, List, Optional, Set
from zoneinfo import ZoneInfo

from api.radar import sentiment, store, ta

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
SEG_PRIORITY = {"holding": 1, "day_pick": 2, "top50": 3}

_daily_cache: Dict[str, tuple] = {}
_lock = threading.Lock()


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def enabled() -> bool:
    return os.environ.get("RADAR_ENABLED", "").strip().lower() in {"1", "true", "yes"}


def market_hours(now: datetime) -> Optional[tuple]:
    from api import market_calendar
    return market_calendar.session_hours(now.astimezone(ET).date())


def is_open(now: datetime) -> bool:
    h = market_hours(now)
    t = now.astimezone(ET).time()
    return bool(h) and h[0] <= t < h[1]


def watch_interval(now: datetime) -> int:
    """Seconds to the next tick: 3 minutes in the session, 5 pre-market, 15 otherwise."""
    if is_open(now):
        return 180
    h = market_hours(now)
    t = now.astimezone(ET).time()
    return 300 if h and time(7, 0) <= t < h[0] else 900


def priority(segments: Set[str]) -> int:
    return min((SEG_PRIORITY[s] for s in segments if s in SEG_PRIORITY), default=3)


# ── universe ─────────────────────────────────────────────────────────────────

def holdings(now: datetime) -> List[dict]:
    """[{symbol, account}] from the trading server, cached 15 minutes (last good copy on failure)."""
    cached = store.kv_get("holdings", {})
    if cached.get("at") and (now - datetime.fromisoformat(cached["at"])).total_seconds() < 900:
        return cached.get("rows", [])
    from api.radar import sync
    try:
        rows = sync.fetch_holdings()
        store.kv_set("holdings", {"at": now.isoformat(), "rows": rows})
        return rows
    except Exception as exc:
        logger.info("radar: holdings unavailable (%s), using the last copy", type(exc).__name__)
        return cached.get("rows", [])


def day_picks(now: datetime) -> List[str]:
    """Today's Daily Picks symbols; refreshed every 30 minutes from 07:00 to the close on trading days."""
    et = now.astimezone(ET)
    cached = store.kv_get("day_picks", {})
    today = et.date().isoformat()
    h = market_hours(now)
    if not h or et.time() < time(7, 0):
        return cached.get("symbols", []) if cached.get("date") == today else []
    fresh = cached.get("date") == today and cached.get("at") and (now - datetime.fromisoformat(cached["at"])).total_seconds() < 1800
    if fresh or et.time() >= h[1]:
        return cached.get("symbols", []) if cached.get("date") == today else []
    try:
        from api import picks_service
        from api.alpaca import AlpacaData
        from stock_finder.providers.tradier_provider import TradierMarketProvider
        snap = picks_service.build_snapshot(market=TradierMarketProvider(), alpaca=AlpacaData.from_env(), now=now,
                                            with_context=False)
        syms = [p["symbol"] for p in snap.get("picks") or []][:15]
        store.kv_set("day_picks", {"date": today, "at": now.isoformat(), "symbols": syms})
        return syms
    except Exception as exc:
        logger.warning("radar: Daily Picks unavailable: %s", exc)
        return cached.get("symbols", []) if cached.get("date") == today else []


def top50() -> List[str]:
    try:
        from api.top50 import store as top50_store
        run = top50_store.last_run("ok")
        return [m["symbol"] for m in top50_store.members(run["id"])] if run else []
    except Exception as exc:
        logger.info("radar: Top 50 unavailable: %s", exc)
        return []


def universe(now: datetime) -> Dict[str, Set[str]]:
    uni: Dict[str, Set[str]] = {}
    for h in holdings(now):
        uni.setdefault(h["symbol"], set()).add("holding")
    for s in day_picks(now):
        uni.setdefault(s, set()).add("day_pick")
    for s in top50():
        uni.setdefault(s, set()).add("top50")
    store.kv_set("universe", {s: sorted(v) for s, v in uni.items()})
    return uni


# ── data ─────────────────────────────────────────────────────────────────────

def daily_bars(symbols: List[str], now: datetime) -> Dict[str, object]:
    """1 year of daily bars, downloaded once per day (and again after the close)."""
    from api.weekly import dossier
    stamp = (now.astimezone(ET).date().isoformat(), not is_open(now) and now.astimezone(ET).time() >= time(16, 10))
    with _lock:
        missing = [s for s in symbols if _daily_cache.get(s, (None,))[0] != stamp]
    if missing:
        for k in range(0, len(missing), 100):
            got = dossier.history(missing[k:k + 100])
            with _lock:
                for s, df in got.items():
                    _daily_cache[s] = (stamp, df)
    with _lock:
        return {s: _daily_cache[s][1] for s in symbols if s in _daily_cache}


def intraday_bars(symbol: str):
    from stock_finder.providers.tradier_provider import TradierMarketProvider
    try:
        return TradierMarketProvider().fetch_intraday_ohlcv(symbol, "5m")
    except Exception as exc:
        logger.info("radar: intraday bars failed for %s: %s", symbol, type(exc).__name__)
        return None


def quotes(symbols: List[str]) -> Dict[str, dict]:
    from api.trade_research import service
    out: Dict[str, dict] = {}
    for k in range(0, len(symbols), 150):
        try:
            out.update(service._quotes(symbols[k:k + 150]))
        except Exception as exc:
            logger.info("radar: quotes failed: %s", type(exc).__name__)
    return out


def fetch_news(symbols: List[str], since: datetime) -> List[dict]:
    """New articles for the symbols since `since`, one item per (symbol, article)."""
    from api.alpaca import AlpacaData
    alpaca = AlpacaData.from_env()
    wanted, items = set(symbols), []
    if alpaca is None:
        return items
    for k in range(0, len(symbols), 40):
        try:
            arts = alpaca.news(symbols[k:k + 40], since, limit=50)
        except Exception as exc:
            logger.info("radar: news failed: %s", type(exc).__name__)
            continue
        for a in arts:
            title = (a.get("headline") or "").strip()
            if not title:
                continue
            for sym in set(a.get("symbols") or []) & wanted:
                items.append({"symbol": sym, "title": title, "url": a.get("url"), "source": a.get("source"),
                              "published": a.get("created_at") or a.get("updated_at")})
    return items


def snapshot_for(symbol: str, segments: Set[str], now: datetime, quote: Optional[dict] = None) -> Optional[dict]:
    daily = daily_bars([symbol], now).get(symbol)
    intraday = intraday_bars(symbol) if is_open(now) and segments & {"holding", "day_pick"} else None
    return ta.snapshot(daily, intraday, quote, now)


# ── the tick ─────────────────────────────────────────────────────────────────

def tick(now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    uni = universe(now)
    syms = sorted(uni)
    stats = {"at": now.isoformat(timespec="seconds"), "symbols": len(syms), "headlines": 0, "queued": 0,
             "sentiment_engine": None}
    if not syms:
        store.kv_set("last_tick", stats)
        return stats
    q = quotes(syms)

    # 1. news, scored as it arrives
    since = store.kv_get("news_since")
    since = datetime.fromisoformat(since) if since else now - timedelta(hours=48)
    fresh = store.new_headlines(fetch_news(syms, since - timedelta(minutes=10)))
    if fresh:
        scores = sentiment.score(fresh)
        for item, sc in zip(fresh, scores):
            item.update(sc)
        store.save_headlines(fresh)
        stats["sentiment_engine"] = scores[0]["engine"] if scores else None
        threshold = _f("RADAR_NEWS_THRESHOLD", 0.5)
        for item in fresh:
            if abs(item.get("score") or 0) >= threshold:
                stats["queued"] += store.enqueue(item["symbol"], priority(uni[item["symbol"]]),
                                                 f"news ({item['label']}): {item['title'][:90]}")
    stats["headlines"] = len(fresh)
    store.kv_set("news_since", now.isoformat())

    # 2. technicals: intraday for holdings and day picks in the session, daily for everyone
    daily = daily_bars(syms, now)
    open_now = is_open(now)
    for s in syms:
        segs = uni[s]
        intraday = intraday_bars(s) if open_now and segs & {"holding", "day_pick"} else None
        snap = ta.snapshot(daily.get(s), intraday, q.get(s), now)
        if not snap:
            continue
        prev = store.snapshot_get(s)
        trig = ta.new_triggers(prev["events"], snap["events"]) if prev else []
        store.snapshot_set(s, snap)
        if trig:
            stats["queued"] += store.enqueue(s, priority(segs), "technical: " + ", ".join(trig))

    # 3. pre-market check of today's day picks
    h = market_hours(now)
    if h and time(7, 30) <= et.time() < h[0]:
        done = store.kv_get("premarket_done", {})
        today = et.date().isoformat()
        checked = set(done.get(today, []))
        for s in syms:
            if "day_pick" in uni[s] and s not in checked:
                stats["queued"] += store.enqueue(s, 2, "pre-market check")
                checked.add(s)
        store.kv_set("premarket_done", {today: sorted(checked)})

    # 4. routine reviews of stale notes, a few per tick so the queue never floods
    last = store.last_note_times()
    stale_days, hold_days = _f("RADAR_STALE_DAYS", 7), _f("RADAR_STALE_DAYS_HOLDING", 2)
    added = 0
    for s in sorted(syms, key=lambda x: last.get(x) or datetime.min):
        limit = hold_days if "holding" in uni[s] else stale_days
        if last.get(s) and (now.replace(tzinfo=None) - last[s]).total_seconds() < limit * 86400:
            continue
        if store.enqueue(s, 3 if "holding" in uni[s] else 4, "routine review"):
            added += 1
            stats["queued"] += 1
        if added >= 10:
            break
    stats["queue"] = store.queue_size()
    store.kv_set("last_tick", stats)
    return stats
