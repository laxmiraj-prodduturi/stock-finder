"""
Research radar tables (shares the app's database engine; touches no other table).

  radar_headline  every headline seen, with its sentiment score (unique per symbol + url/title)
  radar_snapshot  the latest technical snapshot per symbol (events kept for change detection)
  radar_task      the research queue: one open task per symbol, highest priority first
  radar_note      the model's notes, newest per symbol shown; price at the time kept for scoring
  radar_kv        small state (last news poll, universe cache, last tick)
On the trading server only radar_note and radar_headline are filled, from the research machine.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import Column, DateTime, Float, Integer, String, Text, func, select
from sqlalchemy.orm import Session

from api import database
from api.database import Base


class RadarHeadline(Base):
    __tablename__ = "radar_headline"
    id        = Column(Integer, primary_key=True, autoincrement=True)
    key       = Column(String(64), unique=True, nullable=False)       # sha256(symbol|url or title)
    symbol    = Column(String(16), nullable=False, index=True)
    published = Column(String(32), nullable=True, index=True)          # ISO UTC
    title     = Column(Text, nullable=False)
    url       = Column(Text, nullable=True)
    source    = Column(String(80), nullable=True)
    score     = Column(Float, nullable=True)
    label     = Column(String(10), nullable=True)
    engine    = Column(String(10), nullable=True)
    seen_at   = Column(DateTime, default=datetime.utcnow, index=True)


class RadarSnapshot(Base):
    __tablename__ = "radar_snapshot"
    symbol = Column(String(16), primary_key=True)
    at     = Column(DateTime, nullable=False)
    data   = Column(Text, nullable=False)
    events = Column(Text, nullable=True)


class RadarTask(Base):
    __tablename__ = "radar_task"
    id         = Column(Integer, primary_key=True, autoincrement=True)
    symbol     = Column(String(16), nullable=False, index=True)
    priority   = Column(Integer, nullable=False)       # 1 = most urgent
    reasons    = Column(Text, nullable=True)            # JSON list
    status     = Column(String(10), nullable=False, default="open", index=True)  # open | done | failed
    created_at = Column(DateTime, default=datetime.utcnow)
    done_at    = Column(DateTime, nullable=True)
    error      = Column(Text, nullable=True)


class RadarNote(Base):
    __tablename__ = "radar_note"
    id         = Column(Integer, primary_key=True, autoincrement=True)
    origin_id  = Column(Integer, nullable=True)         # id on the research machine (trading server copy)
    symbol     = Column(String(16), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    segments   = Column(Text, nullable=True)            # JSON list: holding, day_pick, top50
    stance     = Column(String(10), nullable=True)      # bullish | neutral | bearish
    confidence = Column(Integer, nullable=True)
    flags      = Column(Text, nullable=True)            # JSON list
    price      = Column(Float, nullable=True)           # price when written (for scoring later)
    sentiment  = Column(Float, nullable=True)           # average headline score over 72 h
    data       = Column(Text, nullable=False)           # the full note
    pushed     = Column(Integer, nullable=False, default=0)


class RadarKV(Base):
    __tablename__ = "radar_kv"
    k = Column(String(40), primary_key=True)
    v = Column(Text, nullable=True)


TABLES = [RadarHeadline.__table__, RadarSnapshot.__table__, RadarTask.__table__, RadarNote.__table__, RadarKV.__table__]


def init() -> None:
    Base.metadata.create_all(database.engine, tables=TABLES)


def _j(v):
    return json.dumps(v, default=str) if v is not None else None


def _l(v, default=None):
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


# ── key/value ────────────────────────────────────────────────────────────────

def kv_get(k: str, default=None):
    with Session(database.engine) as s:
        r = s.get(RadarKV, k)
        return _l(r.v, default) if r else default


def kv_set(k: str, v) -> None:
    with Session(database.engine) as s:
        r = s.get(RadarKV, k) or RadarKV(k=k)
        r.v = _j(v)
        s.merge(r)
        s.commit()


# ── headlines ────────────────────────────────────────────────────────────────

def headline_key(symbol: str, url: Optional[str], title: str) -> str:
    return hashlib.sha256(f"{symbol}|{url or title}".encode()).hexdigest()


def new_headlines(items: List[dict]) -> List[dict]:
    """The items not stored yet (by symbol + url/title)."""
    keys = {headline_key(i["symbol"], i.get("url"), i["title"]): i for i in items}
    with Session(database.engine) as s:
        have = set(s.scalars(select(RadarHeadline.key).where(RadarHeadline.key.in_(list(keys)))).all())
    return [{**i, "key": k} for k, i in keys.items() if k not in have]


def save_headlines(items: List[dict]) -> None:
    with Session(database.engine) as s:
        for i in items:
            key = i.get("key") or headline_key(i["symbol"], i.get("url"), i["title"])
            if s.scalars(select(RadarHeadline.id).where(RadarHeadline.key == key)).first():
                continue
            s.add(RadarHeadline(key=key, symbol=i["symbol"], published=i.get("published"), title=i["title"][:1000],
                                url=i.get("url"), source=(i.get("source") or "")[:80], score=i.get("score"),
                                label=i.get("label"), engine=i.get("engine")))
        s.commit()


def headlines_for(symbol: str, hours: int = 72, limit: int = 12) -> List[dict]:
    since = (datetime.utcnow() - timedelta(hours=hours)).isoformat()
    with Session(database.engine) as s:
        rows = s.scalars(select(RadarHeadline).where(RadarHeadline.symbol == symbol, RadarHeadline.published >= since)
                         .order_by(RadarHeadline.published.desc()).limit(limit)).all()
        return [{"title": r.title, "url": r.url, "source": r.source, "published": r.published, "score": r.score,
                 "label": r.label, "engine": r.engine} for r in rows]


def sentiment_for(symbol: str, hours: int = 72) -> Optional[dict]:
    hs = [h for h in headlines_for(symbol, hours, limit=50) if h["score"] is not None]
    if not hs:
        return None
    return {"avg": round(sum(h["score"] for h in hs) / len(hs), 3), "n": len(hs),
            "positive": sum(1 for h in hs if h["label"] == "positive"),
            "negative": sum(1 for h in hs if h["label"] == "negative")}


# ── snapshots ────────────────────────────────────────────────────────────────

def snapshot_get(symbol: str) -> Optional[dict]:
    with Session(database.engine) as s:
        r = s.get(RadarSnapshot, symbol)
        return {"at": r.at, "data": _l(r.data, {}), "events": _l(r.events, [])} if r else None


def snapshot_set(symbol: str, snap: dict) -> None:
    with Session(database.engine) as s:
        s.merge(RadarSnapshot(symbol=symbol, at=datetime.utcnow(), data=_j(snap), events=_j(snap.get("events") or [])))
        s.commit()


# ── queue ────────────────────────────────────────────────────────────────────

def enqueue(symbol: str, priority: int, reason: str) -> bool:
    """Add or raise the symbol's open task. Returns True when a new task was created."""
    with Session(database.engine) as s:
        t = s.scalars(select(RadarTask).where(RadarTask.symbol == symbol, RadarTask.status == "open")).first()
        if t:
            reasons = _l(t.reasons, [])
            if reason not in reasons:
                reasons.append(reason)
            t.reasons, t.priority = _j(reasons[-8:]), min(t.priority, priority)
            s.commit()
            return False
        s.add(RadarTask(symbol=symbol, priority=priority, reasons=_j([reason]), status="open"))
        s.commit()
        return True


def next_task() -> Optional[dict]:
    with Session(database.engine) as s:
        t = s.scalars(select(RadarTask).where(RadarTask.status == "open")
                      .order_by(RadarTask.priority, RadarTask.created_at).limit(1)).first()
        return {"id": t.id, "symbol": t.symbol, "priority": t.priority, "reasons": _l(t.reasons, [])} if t else None


def finish_task(task_id: int, status: str = "done", error: Optional[str] = None) -> None:
    with Session(database.engine) as s:
        t = s.get(RadarTask, task_id)
        t.status, t.done_at, t.error = status, datetime.utcnow(), error
        s.commit()


def queue_size() -> Dict[int, int]:
    with Session(database.engine) as s:
        rows = s.execute(select(RadarTask.priority, func.count()).where(RadarTask.status == "open")
                         .group_by(RadarTask.priority)).all()
        return {p: n for p, n in rows}


# ── notes ────────────────────────────────────────────────────────────────────

def note_row(r: RadarNote) -> dict:
    return {"id": r.id, "origin_id": r.origin_id, "symbol": r.symbol,
            "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
            "segments": _l(r.segments, []), "stance": r.stance, "confidence": r.confidence,
            "flags": _l(r.flags, []), "price": r.price, "sentiment": r.sentiment, **_l(r.data, {})}


def save_note(note: dict, origin_id: Optional[int] = None, created_at: Optional[datetime] = None) -> int:
    with Session(database.engine) as s:
        core = {"symbol", "segments", "stance", "confidence", "flags", "price", "sentiment", "id", "origin_id", "created_at"}
        r = RadarNote(origin_id=origin_id, symbol=note["symbol"], segments=_j(note.get("segments") or []),
                      stance=note.get("stance"), confidence=note.get("confidence"), flags=_j(note.get("flags") or []),
                      price=note.get("price"), sentiment=note.get("sentiment"),
                      data=_j({k: v for k, v in note.items() if k not in core}), created_at=created_at or datetime.utcnow())
        s.add(r)
        s.commit()
        return r.id


def last_note(symbol: str) -> Optional[dict]:
    with Session(database.engine) as s:
        r = s.scalars(select(RadarNote).where(RadarNote.symbol == symbol).order_by(RadarNote.id.desc()).limit(1)).first()
        return note_row(r) if r else None


def last_note_times() -> Dict[str, datetime]:
    with Session(database.engine) as s:
        rows = s.execute(select(RadarNote.symbol, func.max(RadarNote.created_at)).group_by(RadarNote.symbol)).all()
        return {sym: at for sym, at in rows}


def latest_notes(limit: int = 300) -> List[dict]:
    """Newest note per symbol."""
    with Session(database.engine) as s:
        latest_ids = select(func.max(RadarNote.id)).group_by(RadarNote.symbol)
        rows = s.scalars(select(RadarNote).where(RadarNote.id.in_(latest_ids)).order_by(RadarNote.created_at.desc())
                         .limit(limit)).all()
        return [note_row(r) for r in rows]


def unpushed_notes(limit: int = 50) -> List[dict]:
    with Session(database.engine) as s:
        return [note_row(r) for r in s.scalars(select(RadarNote).where(RadarNote.pushed == 0)
                                               .order_by(RadarNote.id).limit(limit)).all()]


def mark_pushed(ids: List[int]) -> None:
    with Session(database.engine) as s:
        for r in s.scalars(select(RadarNote).where(RadarNote.id.in_(ids))).all():
            r.pushed = 1
        s.commit()


def note_exists(origin_id: int) -> bool:
    with Session(database.engine) as s:
        return s.scalars(select(RadarNote.id).where(RadarNote.origin_id == origin_id).limit(1)).first() is not None
