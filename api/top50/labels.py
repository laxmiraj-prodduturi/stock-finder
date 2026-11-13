"""
52-week labels for Top 50 stocks: strong buy / buy / hold / sell / strong sell / avoid.

Labels only: there are no positions, no orders and no backtest behind them.
Fundamentals come from the latest weekly Top 50 list; the labels come from
daily prices, refreshed after each trading day's close.

Rules (drawdown = 1 − last close / 52-week high, from daily highs):
  strong_sell  left the Top 50 in the last STRONG_SELL_DAYS days because it failed a
               filter (its fundamentals broke), whatever the price
  sell         set a new 52-week high in the last NEW_HIGH_SESSIONS sessions
  avoid        drawdown > 45% (a drop that size usually means something is broken)
  strong_buy   drawdown 30–45%, back above its 20-day average (has stabilised), and
               EV/EBITDA at or below its theme median
  buy          drawdown 25–45% without all of the strong-buy conditions
  hold         everything else (less than 25% off the high, no new high)

The rules are untested: they describe where a stock sits, they are not advice.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import Column, DateTime, Float, Integer, String, Text, select
from sqlalchemy.orm import Session

from api import database
from api.database import Base
from api.top50 import store

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
BUY_DRAWDOWN = 0.25
STRONG_BUY_DRAWDOWN = 0.30
AVOID_DRAWDOWN = 0.45
NEW_HIGH_SESSIONS = 5
STRONG_SELL_DAYS = 28
SESSIONS_PER_YEAR = 252
SMA_DAYS = 20
LABELS = ["strong_buy", "buy", "hold", "sell", "strong_sell", "avoid"]


class Top50Label(Base):
    __tablename__ = "top50_label"
    id         = Column(Integer, primary_key=True, autoincrement=True)
    label_date = Column(String(10), nullable=False, index=True)   # date of the last close used
    symbol     = Column(String(16), nullable=False, index=True)
    label      = Column(String(16), nullable=False)
    previous   = Column(String(16), nullable=True)                 # label on the previous date, if different
    price      = Column(Float, nullable=True)
    high_52w   = Column(Float, nullable=True)
    high_date  = Column(String(10), nullable=True)
    drawdown   = Column(Float, nullable=True)                      # 0.27 = 27% below the 52-week high
    sma20      = Column(Float, nullable=True)
    reason     = Column(Text, nullable=False)
    details    = Column(Text, nullable=True)                       # JSON: tier, theme, valuation used
    created_at = Column(DateTime, default=datetime.utcnow)


def init() -> None:
    Base.metadata.create_all(database.engine, tables=[Top50Label.__table__])


# ── rules (pure) ─────────────────────────────────────────────────────────────

def price_facts(bars) -> Optional[dict]:
    """From a daily OHLC frame (oldest → newest): close, 52-week high and date, drawdown,
    20-day average, and whether a new 52-week high was set in the last few sessions."""
    if bars is None or len(bars) < SMA_DAYS + NEW_HIGH_SESSIONS:
        return None
    bars = bars.dropna(subset=["Close", "High"])
    year = bars.iloc[-SESSIONS_PER_YEAR:]
    close = float(year["Close"].iloc[-1])
    high = float(year["High"].max())
    high_date = year["High"].idxmax()
    # a "new 52-week high" = a session in the last N whose high beat the prior 52 weeks
    recent_new_high = False
    for i in range(1, NEW_HIGH_SESSIONS + 1):
        if len(bars) < SESSIONS_PER_YEAR + i:
            break
        window = bars["High"].iloc[-(SESSIONS_PER_YEAR + i):-i]
        if float(bars["High"].iloc[-i]) >= float(window.max()):
            recent_new_high = True
            break
    sma = float(bars["Close"].iloc[-SMA_DAYS:].mean())
    return {"close": close, "high_52w": high, "high_date": high_date.strftime("%Y-%m-%d"),
            "drawdown": max(0.0, 1 - close / high) if high else None, "sma20": sma,
            "above_sma20": close > sma, "new_high_recent": recent_new_high,
            "last_date": bars.index[-1].strftime("%Y-%m-%d")}


def label_for(p: dict, *, ev_ebitda: Optional[float], peer_ev_ebitda: Optional[float],
              broke: Optional[str] = None) -> tuple:
    """(label, reason). `broke` = why the stock left the Top 50 on a failed filter."""
    dd = p["drawdown"] or 0.0
    off = f"{dd * 100:.1f}% below its 52-week high of {p['high_52w']:.2f} ({p['high_date']})"
    if broke:
        return "strong_sell", f"Fundamentals broke: {broke}"
    if p["new_high_recent"]:
        return "sell", f"Set a new 52-week high in the last {NEW_HIGH_SESSIONS} sessions (now {off})."
    if dd > AVOID_DRAWDOWN:
        return "avoid", f"{off[0].upper() + off[1:]}: a drop this large usually means something is broken."
    if dd >= BUY_DRAWDOWN:
        cheap = ev_ebitda is not None and peer_ev_ebitda and 0 < ev_ebitda <= peer_ev_ebitda
        if dd >= STRONG_BUY_DRAWDOWN and p["above_sma20"] and cheap:
            return "strong_buy", (f"{off[0].upper() + off[1:]}; back above its 20-day average "
                                  f"({p['sma20']:.2f}); EV/EBITDA {ev_ebitda:.1f} ≤ theme median "
                                  f"{peer_ev_ebitda:.1f}.")
        missing = []
        if dd < STRONG_BUY_DRAWDOWN:
            missing.append("less than 30% off the high")
        if not p["above_sma20"]:
            missing.append(f"still below its 20-day average ({p['sma20']:.2f})")
        if not cheap:
            missing.append("EV/EBITDA not below the theme median" if ev_ebitda and peer_ev_ebitda
                           else "valuation vs theme unverified")
        return "buy", f"{off[0].upper() + off[1:]}. Not a strong buy: " + "; ".join(missing) + "."
    return "hold", f"{off[0].upper() + off[1:]}: inside the 25% buy zone and no new high."


# ── data ─────────────────────────────────────────────────────────────────────

def download_bars(symbols: List[str]) -> Dict[str, object]:
    """{symbol: daily OHLC DataFrame, ~13 months} in one batch download."""
    import yfinance as yf

    if not symbols:
        return {}
    df = yf.download(symbols, period="14mo", interval="1d", auto_adjust=False, progress=False,
                     group_by="ticker", threads=True)
    out = {}
    for sym in symbols:
        try:
            sub = df[sym] if len(symbols) > 1 else df
            sub = sub.dropna(how="all")
            if not sub.empty:
                out[sym] = sub
        except KeyError:
            continue
    return out


def _subjects() -> tuple:
    """(current members with their eval, {symbol: why it broke} for recent filter exits)."""
    run = store.last_run("ok")
    if not run:
        return {}, {}
    members = [m["symbol"] for m in store.members(run["id"])]
    evals = store.evals(run["id"], members)
    tiers = {m["symbol"]: m["tier"] for m in store.members(run["id"])}
    cutoff = (date.fromisoformat(run["run_date"]) - timedelta(days=STRONG_SELL_DAYS)).isoformat()
    broke = {}
    for c in store.changes(limit=500):
        if (c["change"] == "exited" and c["run_date"] >= cutoff and c["symbol"] not in members
                and c["reason"].startswith("Failed a filter")):
            broke.setdefault(c["symbol"], c["reason"].removeprefix("Failed a filter: "))
    subjects = {s: {"eval": evals.get(s) or {}, "tier": tiers.get(s)} for s in members}
    return subjects, broke


def _last_labels() -> Dict[str, str]:
    with Session(database.engine) as s:
        last = s.scalars(select(Top50Label.label_date).order_by(Top50Label.id.desc()).limit(1)).first()
        if not last:
            return {}
        rows = s.scalars(select(Top50Label).where(Top50Label.label_date == last)).all()
        return {r.symbol: r.label for r in rows}


_lock = threading.Lock()


def run() -> dict:
    """Label every current member (and recent filter exits). Replaces labels for the same date."""
    if not _lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        subjects, broke = _subjects()
        if not subjects and not broke:
            return {"status": "skipped", "detail": "no Top 50 list yet"}
        symbols = sorted(set(subjects) | set(broke))
        bars = download_bars(symbols)
        prev = _last_labels()
        rows, missing = [], []
        for sym in symbols:
            p = price_facts(bars.get(sym))
            if not p:
                missing.append(sym)
                continue
            e = (subjects.get(sym) or {}).get("eval") or {}
            m = e.get("metrics") or {}
            label, reason = label_for(p, ev_ebitda=m.get("ev_ebitda"), peer_ev_ebitda=e.get("peer_ev_ebitda"),
                                      broke=broke.get(sym))
            rows.append(Top50Label(
                label_date=p["last_date"], symbol=sym, label=label,
                previous=prev.get(sym) if prev.get(sym) not in (None, label) else None,
                price=p["close"], high_52w=p["high_52w"], high_date=p["high_date"], drawdown=p["drawdown"],
                sma20=p["sma20"], reason=reason,
                details=json.dumps({"tier": (subjects.get(sym) or {}).get("tier"), "theme": e.get("theme_name"),
                                    "name": m.get("name"), "ev_ebitda": m.get("ev_ebitda"),
                                    "peer_ev_ebitda": e.get("peer_ev_ebitda"),
                                    "on_list": sym in subjects}, default=str)))
        if not rows:
            return {"status": "failed", "detail": "no price data downloaded"}
        day = max(r.label_date for r in rows)
        counts = {l: sum(1 for r in rows if r.label == l) for l in LABELS}
        with Session(database.engine) as s:
            s.query(Top50Label).filter(Top50Label.label_date == day).delete()
            s.add_all(rows)
            s.commit()
        logger.info("Top 50 labels for %s: %s (no prices: %s)", day, counts, missing)
        return {"status": "ok", "label_date": day, "counts": counts, "missing_prices": missing}
    except Exception as exc:
        logger.exception("Top 50 labels failed")
        return {"status": "failed", "detail": f"{type(exc).__name__}: {exc}"}
    finally:
        _lock.release()


def latest() -> dict:
    with Session(database.engine) as s:
        last = s.scalars(select(Top50Label.label_date).order_by(Top50Label.id.desc()).limit(1)).first()
        if not last:
            return {"label_date": None, "rows": []}
        rows = s.scalars(select(Top50Label).where(Top50Label.label_date == last)).all()
        out = []
        for r in rows:
            d = json.loads(r.details or "{}")
            out.append({"symbol": r.symbol, "label": r.label, "previous": r.previous, "price": r.price,
                        "high_52w": r.high_52w, "high_date": r.high_date, "drawdown": r.drawdown,
                        "sma20": r.sma20, "reason": r.reason, **d})
        out.sort(key=lambda x: (LABELS.index(x["label"]), -(x["drawdown"] or 0)))
        return {"label_date": last, "rows": out}


# ── schedule ─────────────────────────────────────────────────────────────────

def schedule_enabled() -> bool:
    return os.environ.get("TOP50_LABELS_DAILY", "true").strip().lower() not in {"0", "false", "no"}


def run_time() -> time:
    try:
        return time.fromisoformat(os.environ.get("TOP50_LABELS_TIME", "") or "16:30")
    except ValueError:
        return time(16, 30)


def due(now_et: datetime, close: Optional[time], last_label_date: Optional[str]) -> bool:
    """After each trading day's close (run_time, or 30 min after an early close)."""
    if close is None:
        return False
    at = min(run_time(), (datetime.combine(now_et.date(), close) + timedelta(minutes=30)).time())
    return now_et.time() >= at and last_label_date != now_et.date().isoformat()
