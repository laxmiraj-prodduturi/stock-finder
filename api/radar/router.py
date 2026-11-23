"""
HTTP endpoints for the Research radar (under /radar).

  GET  /radar/overview         latest note per stock, queue, last check (behind the login)
  GET  /radar/notes/{symbol}   a stock's recent notes and headlines (behind the login)
  GET  /radar/universe         holdings for the research machine (X-Weekly-Token, no login)
  POST /radar/import           notes from the research machine (X-Weekly-Token, no login)
  (background) watch_loop, worker_loop   research machine only (RADAR_ENABLED=true)
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from api.radar import store, sync, watch, worker

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/radar", tags=["radar"])
TOKEN_PATHS = {"/radar/universe", "/radar/import"}
_SYM = re.compile(r"^[A-Z][A-Z.\-]{0,9}$")

DISCLAIMER = ("Notes are written by a small open-source model from computed technicals and FinBERT-scored "
              "headlines. They are recorded and measured only; they do not change any trade.")


def _token_ok(request: Request) -> bool:
    from api.weekly.router import import_token_ok
    return import_token_ok(request)


@router.get("/overview")
def overview():
    from api.weekly import llm
    research = watch.enabled()
    return {"role": {"research": research}, "model": llm.model() if research else None,
            "server": sync.server() if research else None, "last_tick": store.kv_get("last_tick"),
            "queue": store.queue_size() if research else None, "notes": store.latest_notes(),
            "disclaimer": DISCLAIMER}


@router.get("/notes/{symbol}")
def notes_for(symbol: str):
    symbol = symbol.upper()
    if not _SYM.match(symbol):
        raise HTTPException(400, "bad symbol")
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from api import database
    with Session(database.engine) as s:
        rows = s.scalars(select(store.RadarNote).where(store.RadarNote.symbol == symbol)
                         .order_by(store.RadarNote.id.desc()).limit(10)).all()
        notes = [store.note_row(r) for r in rows]
    return {"symbol": symbol, "notes": notes, "headlines": store.headlines_for(symbol, 24 * 7, 30)}


@router.get("/universe")
def universe(request: Request):
    if not _token_ok(request):
        raise HTTPException(401, "bad or missing X-Weekly-Token")
    rows = []
    try:
        from sqlalchemy import select
        from sqlalchemy.orm import Session
        from api import database
        from api.trade_research.paper import PaperPosition
        from api.weekly.store import WeeklyTrade
        with Session(database.engine) as s:
            rows += [{"symbol": p.symbol, "account": "Trade Research"} for p in s.scalars(select(PaperPosition)).all()]
            rows += [{"symbol": t.symbol, "account": "Weekly Picks", "status": t.status} for t in
                     s.scalars(select(WeeklyTrade).where(WeeklyTrade.status.in_(("open", "pending")))).all()]
    except Exception as exc:
        logger.warning("radar universe: %s", exc)
    return {"holdings": rows}


@router.post("/import")
async def receive(request: Request):
    if not _token_ok(request):
        raise HTTPException(401, "bad or missing X-Weekly-Token")
    body = await request.json()
    notes = body.get("notes") if isinstance(body, dict) else None
    if not isinstance(notes, list) or len(notes) > 100:
        raise HTTPException(400, "notes must be a list of at most 100")
    saved = 0
    for n in notes:
        if not isinstance(n, dict) or not _SYM.match(str(n.get("symbol") or "")) or not isinstance(n.get("id"), int):
            continue
        if store.note_exists(n["id"]):
            continue
        try:
            created = datetime.fromisoformat(str(n.get("created_at") or "").replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            created = None
        store.save_note({k: v for k, v in n.items() if k not in ("pushed",)}, origin_id=n["id"], created_at=created)
        heads = [dict(h, symbol=n["symbol"]) for h in (n.get("headlines") or []) if isinstance(h, dict) and h.get("title")]
        store.save_headlines(heads)
        saved += 1
    return {"saved": saved}


async def watch_loop() -> None:
    while True:
        now = datetime.now(timezone.utc)
        try:
            stats = await asyncio.to_thread(watch.tick, now)
            logger.info("radar tick: %s symbols, %s new headlines, %s queued", stats.get("symbols"),
                        stats.get("headlines"), stats.get("queued"))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("radar: watch tick failed")
        await asyncio.sleep(watch.watch_interval(now))


async def worker_loop() -> None:
    """Research queued stocks one after another; when the queue is empty, wait and look again."""
    await asyncio.sleep(60)   # let the first tick fill the queue
    while True:
        try:
            res = await asyncio.to_thread(worker.work_one)
            await asyncio.to_thread(sync.push)
            if res is None:
                await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("radar: worker failed")
            await asyncio.sleep(60)
