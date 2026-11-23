"""
HTTP endpoints for the Weekly Picks tab (under /weekly).

  GET  /weekly/overview        latest picks, recent runs, progress, paper account (one call for the tab)
  GET  /weekly/runs/{id}       one run with every candidate's review
  POST /weekly/run             start research now (research machine only)
  POST /weekly/runs/{id}/push  send a run to the trading server again
  POST /weekly/import          receive a run from the research machine (X-Weekly-Token, no login)
  (background) research_loop   the weekly schedule, research machine only
  (background) paper_loop      fills and exits every 5 minutes, trading server only
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os

from fastapi import APIRouter, HTTPException, Request

from api.weekly import llm, paper, plan, service, store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/weekly", tags=["weekly"])

IMPORT_PATH = "/weekly/import"

DISCLAIMER = ("Research to support your own decisions, not financial advice. Picks come from a small "
              "open-source model reading real market data; prices, stops and share counts are computed "
              "in code. Paper trading only.")


def import_token_ok(request: Request) -> bool:
    expected = os.environ.get("WEEKLY_IMPORT_TOKEN", "").strip()
    given = request.headers.get("x-weekly-token", "")
    return bool(expected) and len(expected) >= 24 and hmac.compare_digest(expected, given)


@router.get("/overview")
def overview():
    research_on = service.research_enabled()
    return {
        "role": {"research": research_on, "paper": paper.enabled()},
        "schedule": service.schedule_label() if research_on else None,
        "model": llm.model() if research_on else None,
        "llm": llm.status() if research_on else None,
        "push_target": service.push_target() if research_on else None,
        "progress": service.progress(), "latest": store.latest("ready"), "runs": store.recent(12),
        "plan_params": plan.params(),
        "paper": paper.summary() if paper.enabled() else None,
        "disclaimer": DISCLAIMER,
    }


@router.get("/runs/{run_id}")
def run_detail(run_id: int):
    r = store.get(run_id)
    if not r:
        raise HTTPException(404, "run not found")
    return r


@router.post("/run")
def run_now():
    res = service.start("manual")
    if res["status"] == "off":
        raise HTTPException(400, res["detail"])
    return res


@router.post("/runs/{run_id}/push")
def push_again(run_id: int):
    r = store.get(run_id)
    if not r or r["status"] != "ready" or r["source"] != "local":
        raise HTTPException(400, "only a finished run made on this machine can be pushed")
    return service.push(run_id, attempts=1)


@router.post("/import")
async def receive(request: Request):
    if not import_token_ok(request):
        raise HTTPException(401, "bad or missing X-Weekly-Token")
    try:
        body = service.clean_import(await request.json())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    run_id, created = store.save_import(body, f"import:{body['host']}")
    opened = paper.open_week(run_id) if created and paper.enabled() else None
    logger.info("Weekly import from %s: run %s (%s), %d picks", body["host"], run_id,
                "new" if created else "duplicate", len(body["picks"]))
    return {"run_id": run_id, "created": created, "paper": opened}


async def research_loop() -> None:
    """Every 10 minutes: start the weekly research when it is due."""
    while True:
        try:
            week = await asyncio.to_thread(service.due)
            if week:
                await asyncio.to_thread(service.run, "schedule", week)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Weekly research schedule failed")
        await asyncio.sleep(600)


async def paper_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(paper.check)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Weekly paper check failed")
        await asyncio.sleep(300)
