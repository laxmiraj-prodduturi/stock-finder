"""
Unusual sell-off alerts for a list of large companies.

A stock is flagged when it is down at least MIN_DROP on the day AND its move relative to SPY is
at least MIN_UNUSUAL times its own usual daily size (previous 60 days), so a 4% day in a jumpy
stock or a market-wide fall does not count. Checked every 10 minutes in market hours; one email
per stock per day, with recent headlines and (at most 3 a day) a short AI note on the likely
cause. Each is kept for the Buy the Dip page. It only informs: nothing here places an order.
research/selloff_study.py measures what has happened after such days, using the same thresholds.

Settings (env): SELLOFF_ALERTS=true turns it on; SELLOFF_SYMBOLS overrides the list; Buy the Dip
holdings are always added. Email uses the NOTIFY_* settings (api/weekly/notify.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import statistics
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import Column, String, Text, select
from sqlalchemy.orm import Session

from api import ai_notes, database
from api.database import Base

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
MIN_DROP = 0.04
MIN_UNUSUAL = 3.0
CHECK_EVERY = 600
# the largest S&P 500 companies, December 2026
DEFAULT_SYMBOLS = ("AAPL NVDA MSFT GOOG AMZN META TSLA AVGO LLY MU WMT JPM AMD XOM BRK.B JNJ V MA ABBV "
                   "PLTR CVX COST CSCO KO ORCL PG MRK UNH INTC BAC").split()


class SelloffEvent(Base):
    __tablename__ = "selloff_event"
    key  = Column(String(32), primary_key=True)   # "2026-12-28:AVGO"
    data = Column(Text, nullable=False)


def init() -> None:
    Base.metadata.create_all(database.engine, tables=[SelloffEvent.__table__])


def recent(limit: int = 10) -> List[dict]:
    """Newest first."""
    with Session(database.engine) as s:
        rows = s.scalars(select(SelloffEvent).order_by(SelloffEvent.key.desc()).limit(limit))
        return [json.loads(r.data) for r in rows]


def record(hit: dict, day: str, now: datetime) -> dict:
    """The stored alert for this stock and day; headlines and the AI note are fetched only the first time."""
    key = f"{day}:{hit['symbol']}"
    with Session(database.engine) as s:
        row = s.get(SelloffEvent, key)
        if row:
            return json.loads(row.data)
        today = s.scalars(select(SelloffEvent).where(SelloffEvent.key.like(f"{day}:%")))
        explained = sum(1 for r in today if json.loads(r.data).get("note"))
    news = _headlines(hit["symbol"], now)
    note = ai_notes.explain(hit, news) if explained < ai_notes.MAX_EXPLANATIONS else None
    event = {**hit, "date": day, "headlines": news, "note": note}
    with Session(database.engine) as s:
        s.add(SelloffEvent(key=key, data=json.dumps(event)))
        s.commit()
    return event


def enabled() -> bool:
    return os.environ.get("SELLOFF_ALERTS", "").strip().lower() in {"1", "true", "yes"}


def symbols() -> List[str]:
    raw = os.environ.get("SELLOFF_SYMBOLS", "").replace(",", " ").upper().split()
    wanted = list(raw or DEFAULT_SYMBOLS)
    try:
        from api import dip_paper
        wanted += list((dip_paper.load() or {}).get("positions", {}))
    except Exception as exc:
        logger.info("selloff: holdings unavailable: %s", type(exc).__name__)
    return list(dict.fromkeys(wanted))


def usual_move(stock_closes, spy_closes, today) -> Optional[float]:
    """Typical daily size of the stock's move relative to SPY over the 60 sessions before `today`."""
    import pandas as pd
    both = pd.concat([stock_closes, spy_closes], axis=1, keys=["s", "m"]).dropna()
    both = both[[d.date() < today for d in both.index]]
    excess = (both["s"].pct_change() - both["m"].pct_change()).dropna().iloc[-60:]
    return statistics.stdev(excess) if len(excess) >= 40 else None


def judge(move: float, spy_move: float, usual: Optional[float]) -> Optional[float]:
    """How many times its usual size the fall is, if it qualifies; else None."""
    if not usual or move > -MIN_DROP:
        return None
    times = -(move - spy_move) / usual
    return round(times, 1) if times >= MIN_UNUSUAL else None


def _move(quote: dict, today) -> Optional[float]:
    """Today's change from a Tradier quote; None if the quote is not from today."""
    last, prev, ts = quote.get("last"), quote.get("prevclose"), quote.get("trade_date")
    if not last or not prev or not ts or datetime.fromtimestamp(ts / 1000, ET).date() != today:
        return None
    return float(last) / float(prev) - 1


def _headlines(symbol: str, now: datetime) -> List[str]:
    try:
        from api.alpaca import AlpacaData
        alpaca = AlpacaData.from_env()
        arts = alpaca.news([symbol], now - timedelta(hours=36), limit=8) if alpaca else []
        return [a["headline"].strip() for a in arts if a.get("headline")][:5]
    except Exception as exc:
        logger.info("selloff: headlines failed for %s: %s", symbol, type(exc).__name__)
        return []


def check(now: Optional[datetime] = None) -> List[dict]:
    """The stocks selling off unusually right now."""
    from api.weekly import dossier
    from stock_finder.providers.tradier_provider import TradierMarketProvider
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ET).date()
    wanted = symbols()
    quotes = TradierMarketProvider().fetch_batch_quotes(wanted + ["SPY"])
    spy_move = _move(quotes.get("SPY") or {}, today)
    if spy_move is None:
        return []
    moves = {s: _move(quotes.get(s) or {}, today) for s in wanted}
    down = [s for s, m in moves.items() if m is not None and m <= -MIN_DROP]
    if not down:
        return []
    yahoo = {s: s.replace(".", "-") for s in down}
    bars = dossier.history(list(yahoo.values()) + ["SPY"])
    hits = []
    for s in down:
        df = bars.get(yahoo[s])
        usual = usual_move(df["Close"], bars["SPY"]["Close"], today) if df is not None else None
        times = judge(moves[s], spy_move, usual)
        if times:
            hits.append({"symbol": s, "move_pct": round(moves[s] * 100, 1), "spy_pct": round(spy_move * 100, 1),
                         "times_usual": times})
    return hits


def alert(now: Optional[datetime] = None) -> List[dict]:
    """check(), keep each new one and email it. Returns those emailed."""
    from api.weekly import notify, store
    now = now or datetime.now(timezone.utc)
    sent = []
    for hit in check(now):
        day = now.astimezone(ET).date().isoformat()
        event = record(hit, day, now)
        key = f"{hit['symbol']}:{day}"
        if store.notice_sent("selloff", key):
            continue
        news = event["headlines"]
        body = "\n".join([
            f"{hit['symbol']} is down {abs(hit['move_pct'])}% today (SPY {hit['spy_pct']:+}%).",
            f"Against SPY, that is {hit['times_usual']} times its usual daily move.", "",
            *([f"AI note: {event['note']}", ""] if event["note"] else []),
            "Recent headlines:", *([f"  - {h}" for h in news] or ["  (none found)"]), "",
            "Past sell-offs like this have gone both ways; this is a prompt to look, not a buy signal.",
            notify.APP_URL])
        if notify.send_once("selloff", key, f"Sell-off: {hit['symbol']} {hit['move_pct']}%", body):
            sent.append(hit)
    return sent


async def loop() -> None:
    """Every 10 minutes while the market is open; never raises."""
    from api import market_calendar
    while True:
        try:
            now = datetime.now(timezone.utc)
            et = now.astimezone(ET)
            hours = market_calendar.session_hours(et.date())
            if hours and hours[0] <= et.time() < hours[1]:
                await asyncio.to_thread(alert, now)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("selloff check failed")
        await asyncio.sleep(CHECK_EVERY)
