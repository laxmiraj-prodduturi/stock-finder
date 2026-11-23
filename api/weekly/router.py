"""
HTTP endpoints for the Weekly Picks tab (under /weekly).

  GET  /weekly/overview        latest picks, recent runs, progress, paper account (one call for the tab)
  GET  /weekly/runs/{id}       one run with every candidate's review
  POST /weekly/run             start research now (research machine only)
  POST /weekly/runs/{id}/push  send a run to the trading server again
  POST /weekly/import          receive a run from the research machine (X-Weekly-Token, no login)
  (background) research_loop   the weekly schedule, research machine only
  (background) paper_loop      fills and exits every 5 minutes, trading server only
  (background) watch_loop      trading server: missing-run alert, nightly scorecard, Friday results email
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os

from fastapi import APIRouter, HTTPException, Request

from api.weekly import compare, llm, notify, paper, plan, scorecard, service, store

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
        "compare": compare.overview() if paper.enabled() else None,
        "email": notify.configured(),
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
    if created and paper.enabled():
        compare.start(run_id)   # Claude + numbers-only lists, then the "picks arrived" email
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


def expect_by():
    from datetime import time
    try:
        return time.fromisoformat(os.environ.get("WEEKLY_EXPECT_BY", "") or "08:00")
    except ValueError:
        return time(8, 0)


def watch_tick(now=None) -> dict:
    """Trading server, every 15 minutes: alert when this week's run is missing by Monday morning,
    re-score this week and last week after the close, and send the results email once a week is over."""
    from datetime import date, datetime, timedelta, timezone
    from zoneinfo import ZoneInfo
    et = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    done = {}
    week = plan.week_of(et.date())
    dates = plan.week_dates(week)
    if dates["first"] and et.date().isoformat() >= dates["first"] and not (
            et.date().isoformat() == dates["first"] and et.time() < expect_by()):
        if not any(r["week_of"] == week.isoformat() for r in store.recent(20)):
            last = store.latest("ready")
            done["missing"] = notify.missing_email(week.isoformat(), (last or {}).get("week_of"))
    if et.weekday() < 5 and et.hour >= 17 or et.weekday() >= 5:   # after the close, or a weekend
        for wk in {week, week - timedelta(days=7)} if et.weekday() < 5 else {week - timedelta(days=7)}:
            key = wk.isoformat()
            if _scored_on.get(key) == et.date() or store.notice_sent("results", key):
                continue   # once a day per week, and never after its results email
            _scored_on[key] = et.date()
            scores = scorecard.score_week(key)
            if scores and all(s.get("final") for s in scores.values()):
                if any(s.get("picks") for s in scores.values()):
                    done[f"results {key}"] = notify.results_email(key)
                else:
                    store.mark_notice("results", key)   # nothing was picked: the picks email already said so
    return done


_scored_on: dict = {}


async def watch_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(watch_tick)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Weekly watch failed")
        await asyncio.sleep(900)
