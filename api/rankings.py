"""
Daily ranking of the 100 most valuable S&P 500 companies on five factors, with what changed.

The scores are those of research/scores_backtest.py, which FAILED its bar: the top 10 did not
reliably beat SPY over three months. So this is a ranking to watch, not buy or sell advice.

  weekly   the current S&P 500 list (Wikipedia), company values (Yahoo), filings (SEC EDGAR)
  daily    after the close: prices (Yahoo), scores, ranks; one stored snapshot per session
  record   the top 10 of the first ranking of each month, followed against SPY

No AI calls. Settings (env): RANKINGS=true turns it on.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import APIRouter
from sqlalchemy import Column, String, Text, select
from sqlalchemy.orm import Session

from api import database, market_calendar
from api.database import Base
from research import fundamentals, history
from research.quality_value_backtest import company_metrics
from research.scores_backtest import FACTORS, GROUPS

logger = logging.getLogger(__name__)
router = APIRouter(tags=["rankings"])
ET = ZoneInfo("America/New_York")
UNIVERSE, TOP = 100, 10
BACKFILL = 10                  # sessions ranked on the first run, so changes show at once
REFRESH_DAYS = 7
READY_AT = clock(16, 30)


class RankStore(Base):
    __tablename__ = "rank_store"
    key  = Column(String(24), primary_key=True)      # "companies" or "day:2026-12-28"
    data = Column(Text(16_000_000), nullable=False)     # filings run to a few MB; MySQL's TEXT holds 64 KB


def init() -> None:
    Base.metadata.create_all(database.engine, tables=[RankStore.__table__])


def _get(key: str) -> Optional[dict]:
    with Session(database.engine) as s:
        row = s.get(RankStore, key)
        return json.loads(row.data) if row else None


def _put(key: str, value: dict) -> None:
    with Session(database.engine) as s:
        row = s.get(RankStore, key) or RankStore(key=key)
        row.data = json.dumps(value)
        s.add(row)
        s.commit()


def snapshots(limit: int = 30) -> List[dict]:
    """Newest first."""
    with Session(database.engine) as s:
        rows = s.scalars(select(RankStore).where(RankStore.key.like("day:%")).order_by(RankStore.key.desc())
                         .limit(limit))
        return [json.loads(r.data) for r in rows]


def enabled() -> bool:
    return os.environ.get("RANKINGS", "").strip().lower() in {"1", "true", "yes"}


# ── the scores (pure) ────────────────────────────────────────────────────────

def rank(metrics: Dict[str, dict]) -> List[dict]:
    """{symbol: raw numbers} -> rows ordered best first; factors are percentiles 0-100."""
    frame = pd.DataFrame.from_dict(metrics, orient="index")
    parts = pd.DataFrame({k: frame.reindex(columns=cols).rank(pct=True).mean(axis=1) for k, cols in GROUPS.items()})
    for k in ("momentum", "trend"):
        parts[k] = frame.reindex(columns=[k])[k].rank(pct=True)
    score = parts[list(FACTORS)].mean(axis=1).where(parts[list(FACTORS)].count(axis=1) >= 4).dropna()
    order = sorted(score.index, key=lambda s: (-score[s], s))
    pc = lambda v: None if pd.isna(v) else round(float(v) * 100)  # noqa: E731
    return [{"symbol": s, "rank": i + 1, "score": pc(score[s]), **{k: pc(parts.at[s, k]) for k in FACTORS}}
            for i, s in enumerate(order)]


def snapshot(companies: dict, closes: pd.DataFrame, highs: pd.DataFrame, lows: pd.DataFrame,
             day: pd.Timestamp) -> dict:
    """The ranking as of `day`'s close, with each stock's 52-week high and low up to then."""
    past = closes[:day]
    metrics, prices = {}, {}
    for c in companies["list"]:
        sym = c["symbol"]
        if sym not in past:
            continue
        p = past[sym].dropna()
        if len(p) < 150 or p.index[-1] != day:
            continue
        m = company_metrics(c["facts"], (day.date() + timedelta(days=1)).isoformat())
        ref = closes[sym][:companies["date"]].dropna()
        worth = c["value"] * p.iloc[-1] / (ref.iloc[-1] if len(ref) else p.iloc[-1])
        if "net_income" in m:
            m["earnings_yield"] = m["net_income"] / worth
        if "free_cash" in m:
            m["cash_yield"] = m["free_cash"] / worth
        if len(p) > 252:
            m["momentum"] = p.iloc[-22] / p.iloc[-253] - 1
        m["trend"] = p.iloc[-1] / p.iloc[-200:].mean() - 1
        metrics[sym] = m
        prices[sym] = {"price": round(float(p.iloc[-1]), 2),
                       "high_52w": round(float(highs[sym][:day].iloc[-252:].max()), 2),
                       "low_52w": round(float(lows[sym][:day].iloc[-252:].min()), 2)}
    rows = [{**r, **prices[r["symbol"]]} for r in rank(metrics)]
    return {"date": day.date().isoformat(), "rows": rows}


def month_record(older: List[dict], latest: dict, closes: pd.DataFrame) -> List[dict]:
    """For the first live ranking of each month: the top 10's average return since, and SPY's."""
    firsts: Dict[str, dict] = {}
    for snap in sorted(older + [latest], key=lambda s: s["date"]):
        if not snap.get("backfill"):
            firsts.setdefault(snap["date"][:7], snap)
    out = []
    for month, snap in sorted(firsts.items(), reverse=True):
        top = [r["symbol"] for r in snap["rows"][:TOP]]
        since = closes[snap["date"]:latest["date"]]
        moves = [since[s].dropna() for s in top + ["SPY"] if s in since]
        if len(since) < 2:
            continue
        ret = [float(m.iloc[-1] / m.iloc[0] - 1) * 100 for m in moves]
        out.append({"date": snap["date"], "symbols": top, "top_pct": round(sum(ret[:-1]) / len(ret[:-1]), 2),
                    "spy_pct": round(ret[-1], 2)})
    return out


# ── live data ────────────────────────────────────────────────────────────────

def _yahoo(sym: str) -> str:
    return sym.replace(".", "-")


def refresh_companies(today: date) -> Optional[dict]:
    """The 100 most valuable S&P 500 companies now, with their filing figures."""
    import requests
    import yfinance as yf
    js = history._wiki_get({"action": "query", "prop": "revisions", "titles": history.WIKI_PAGE,
                            "rvprop": "content", "rvslots": "main", "format": "json"})
    page = next(iter(js["query"]["pages"].values()))
    ciks = fundamentals.ciks_in_table(page["revisions"][0]["slots"]["main"]["*"])
    values = {}
    for sym in ciks:
        try:
            values[sym] = float(yf.Ticker(_yahoo(sym)).fast_info["marketCap"])
        except Exception:
            continue
    if len(ciks) < 400 or len(values) < 0.9 * len(ciks):
        logger.warning("rankings: company values for only %d of %d", len(values), len(ciks))
        return None
    session = requests.Session()
    session.headers["User-Agent"] = os.environ.get("SEC_USER_AGENT", "stock-finder-research (personal use)")
    picked, seen, missing = [], set(), 0
    for sym in sorted(values, key=values.get, reverse=True):
        if ciks[sym] in seen:                        # one share class per company
            continue
        seen.add(ciks[sym])
        try:
            r = session.get(fundamentals.FACTS_URL.format(ciks[sym]), timeout=60)
            r.raise_for_status()
            facts = fundamentals.slim(r.json())
        except Exception as exc:
            logger.warning("rankings: no filings for %s: %s", sym, type(exc).__name__)
            facts, missing = {}, missing + 1
        picked.append({"symbol": sym, "value": values[sym], "facts": facts})
        time.sleep(0.25)
        if len(picked) == UNIVERSE:
            break
    if missing > 10:
        return None
    return {"date": today.isoformat(), "list": picked}


def prices_for(symbols: List[str]):
    """(closes, highs, lows): two years of adjusted daily bars, one column per symbol (our spelling)."""
    import yfinance as yf
    data = yf.download([_yahoo(s) for s in symbols], period="2y", interval="1d", auto_adjust=True,
                       group_by="column", threads=True, progress=False)
    data.index = pd.DatetimeIndex(data.index).tz_localize(None).normalize()
    names = {_yahoo(s): s for s in symbols}
    return tuple(data[col].rename(columns=names) for col in ("Close", "High", "Low"))


def last_session(now: datetime) -> date:
    """The latest trading day whose close is in."""
    et = now.astimezone(ET)
    day = et.date() if et.time() >= READY_AT else et.date() - timedelta(days=1)
    while not market_calendar.session_hours(day):
        day -= timedelta(days=1)
    return day


def run(now: Optional[datetime] = None) -> Optional[dict]:
    """Rank the latest session if it has not been ranked. None if there is nothing to do."""
    now = now or datetime.now(timezone.utc)
    due = last_session(now)
    have = snapshots(400)
    if have and have[0]["date"] >= due.isoformat():
        return None
    companies = _get("companies")
    if not companies or (due - date.fromisoformat(companies["date"])).days >= REFRESH_DAYS:
        fresh = refresh_companies(due)
        if fresh:
            _put("companies", fresh)
        companies = fresh or companies
    if not companies:
        return None
    closes, highs, lows = (f[:pd.Timestamp(due)]
                           for f in prices_for([c["symbol"] for c in companies["list"]] + ["SPY"]))
    day = closes["SPY"].dropna().index[-1]
    if have and have[0]["date"] >= day.date().isoformat():
        return None                                  # nothing newer (a holiday, or prices not in yet)
    if closes.loc[day].notna().sum() < 0.9 * len(closes.columns):
        logger.warning("rankings: prices for %s are incomplete", day.date())
        return None
    if not have:
        for earlier in closes["SPY"].dropna().index[-BACKFILL - 1:-1]:
            old = {**snapshot(companies, closes, highs, lows, earlier), "backfill": True}
            _put(f"day:{old['date']}", old)
            have.insert(0, old)
    latest = snapshot(companies, closes, highs, lows, day)
    if len(latest["rows"]) < 0.8 * UNIVERSE:
        logger.warning("rankings: only %d companies scored, not saved", len(latest["rows"]))
        return None
    latest["record"] = month_record(have, latest, closes)
    _put(f"day:{latest['date']}", latest)
    logger.info("rankings: %s ranked %d companies", latest["date"], len(latest["rows"]))
    return latest


async def loop() -> None:
    """Every 30 minutes; does work once per session. Never raises."""
    while True:
        try:
            await asyncio.to_thread(run)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("rankings run failed")
        await asyncio.sleep(1800)


# ── page ─────────────────────────────────────────────────────────────────────

def summary() -> dict:
    snaps = snapshots(30)
    if not snaps:
        return {"ready": False, "enabled": enabled()}
    now, before = snaps[0], snaps[1] if len(snaps) > 1 else None
    prev = {r["symbol"]: r["rank"] for r in before["rows"]} if before else {}
    week = {r["symbol"]: r["rank"] for r in snaps[min(5, len(snaps) - 1)]["rows"]}
    tops = [{r["symbol"] for r in s["rows"][:TOP]} for s in snaps]
    rows = []
    for r in now["rows"]:
        sym, streak = r["symbol"], 0
        while streak < len(tops) and sym in tops[streak]:
            streak += 1
        rows.append({**r, "change": prev[sym] - r["rank"] if sym in prev else None,
                     "week_change": week[sym] - r["rank"] if sym in week else None,
                     "new": bool(before) and sym not in prev,
                     "entered_top": bool(before) and r["rank"] <= TOP and sym not in tops[1],
                     "days_in_top": streak})
    movers = sorted((r for r in rows if r["change"]), key=lambda r: r["change"])
    return {"ready": True, "enabled": enabled(), "date": now["date"], "previous": before and before["date"],
            "rows": rows, "entered": [r["symbol"] for r in rows if r["entered_top"]],
            "left": sorted(tops[1] - tops[0]) if before else [],
            "climbers": [r for r in movers[::-1] if r["change"] > 0][:5],
            "fallers": [r for r in movers if r["change"] < 0][:5],
            "history": [{"date": s["date"], "top": [r["symbol"] for r in s["rows"][:TOP]]} for s in snaps],
            "record": now.get("record", [])}


@router.get("/rankings")
def get_rankings():
    return summary()
