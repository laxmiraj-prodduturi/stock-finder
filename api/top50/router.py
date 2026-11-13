"""
HTTP endpoints for the Top 50 tab (all under /top50, behind the app's login).

  GET  /top50/latest            the current list with scores, tiers and Claude's analysis
  GET  /top50/changes           entered / exited alerts, newest first
  GET  /top50/stock/{symbol}    one stock's full breakdown and rank history
  GET  /top50/themes            the sector themes and their stated rationale
  GET  /top50/status            refresh progress and schedule
  POST /top50/refresh           start a refresh now (runs in the background)
  GET  /top50/labels            latest 52-week labels (strong buy … strong sell) for the list
  POST /top50/labels/refresh    recompute the labels now
"""
from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from api import market_calendar
from api.top50 import ai_pick, finnhub, labels, scoring, selection, service, store, themes

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/top50", tags=["top50"])

DISCLAIMER = ("Research to support your own due diligence, not financial advice. Facts come from Finnhub "
              "and Yahoo Finance data; the picks, scores, theses and risks are Claude's opinion based on those facts; "
              "the sector themes are a hand-made opinion.")


def _row(sym: str, e: dict, position: int, tier: str) -> dict:
    m = e["metrics"]
    ai = e.get("ai")
    ref = e["score"]
    if ai:
        score, comps = ai["total"], ai["scores"]
        note = {k: ai.get(k) for k in ("thesis", "catalyst", "biggest_risk", "thesis_breaker", "moat_type")}
    else:
        score, comps, note = ref["total"], ref["components"], None
    return {
        "position": position, "symbol": sym, "name": m.get("name"), "tier": tier,
        "theme_id": e["theme_id"], "theme": e["theme_name"], "industry": m.get("industry"),
        "market_cap": m.get("market_cap"), "cap_bucket": scoring.cap_bucket(m.get("market_cap")),
        "price": m.get("price"), "latest_fy": m.get("latest_fy"),
        "rev_cagr": m.get("rev_cagr"), "rev_cagr_span": m.get("rev_cagr_span"),
        "rev_cagr_5y": m.get("rev_cagr_5y"), "roic_avg": m.get("roic_avg"), "roe_avg": m.get("roe_avg"),
        "debt_to_equity": m.get("debt_to_equity"), "pe": m.get("pe"), "forward_pe": m.get("forward_pe"),
        "peg": m.get("peg"), "ev_ebitda": m.get("ev_ebitda"), "peer_ev_ebitda": e.get("peer_ev_ebitda"),
        "score": score, "components": comps, "scored_by": "ai" if ai else "numbers",
        "reference_score": ref["total"], "reference_components": ref["components"],
        "component_notes": ref["notes"], "flags": ref["flags"],
        "criteria_status": e.get("status"), "criteria_failed": e.get("near_miss") or [],
        "info_stale": e.get("info_stale", False), "price_date": e.get("price_date"),
        "profile_date": e.get("profile_date"), "note": note,
    }


@router.get("/latest")
def latest():
    run = store.last_run("ok")
    if not run:
        return {"run": None, "rows": [], "themes": themes.public(), "disclaimer": DISCLAIMER,
                "progress": service.progress()}
    mem = store.members(run["id"])
    syms = [m["symbol"] for m in mem]
    ev = store.evals(run["id"], syms)
    rows = [_row(m["symbol"], ev[m["symbol"]], m["position"], m["tier"]) for m in mem]
    lab = labels.latest()
    by_sym = {r["symbol"]: r for r in lab["rows"]}
    for r in rows:
        r["label52"] = by_sym.get(r["symbol"])
    # stocks that left the list on a failed filter still carry a strong-sell label
    broken = [r for r in lab["rows"] if not r.get("on_list")]
    return {"run": run, "rows": rows, "changes": store.changes(run_id=run["id"]),
            "labels": {"label_date": lab["label_date"], "left_list": broken,
                       "changes": [r for r in lab["rows"] if r.get("previous")], **_label_meta()},
            "themes": themes.public(), "weights": scoring.WEIGHTS,
            "rules": {"enter_rank": selection.ENTER_RANK, "keep_rank": selection.KEEP_RANK,
                      "max_per_theme": selection.MAX_PER_THEME, "tiers": selection.TIER_SIZES},
            "ai_status": ai_pick.disabled_reason(), "ai_model": ai_pick.model(),
            "schedule": service.schedule_label() if service.schedule_enabled() else None,
            "disclaimer": DISCLAIMER, "progress": service.progress()}


@router.get("/changes")
def changes(limit: int = Query(default=200, ge=1, le=1000)):
    return {"changes": store.changes(limit=limit)}


@router.get("/stock/{symbol}")
def stock(symbol: str):
    symbol = symbol.upper().strip()
    run = store.last_run("ok")
    if not run:
        raise HTTPException(404, "no Top 50 run yet")
    ev = store.evals(run["id"], [symbol]).get(symbol)
    if not ev:
        raise HTTPException(404, f"{symbol} was not screened in the latest run")
    member = next((m for m in store.members(run["id"]) if m["symbol"] == symbol), None)
    return {"symbol": symbol, "run_date": run["run_date"], "member": member, "eval": ev,
            "history": store.symbol_history(symbol),
            "changes": [c for c in store.changes(limit=1000) if c["symbol"] == symbol]}


@router.get("/themes")
def get_themes():
    return {"themes": themes.public()}


@router.get("/status")
def status():
    return {"progress": service.progress(), "last_run": store.last_run(None),
            "schedule": {"enabled": service.schedule_enabled(), "label": service.schedule_label()},
            "finnhub_status": finnhub.disabled_reason(),
            "ai_status": ai_pick.disabled_reason(), "ai_model": ai_pick.model()}


@router.post("/refresh")
def refresh():
    if service.progress().get("running"):
        return {"started": False, "detail": "a refresh is already running", "progress": service.progress()}
    threading.Thread(target=service.run, kwargs={"trigger": "manual"}, daemon=True, name="top50-refresh").start()
    return {"started": True}


def _label_meta() -> dict:
    return {"rules": {"buy": labels.BUY_DRAWDOWN, "strong_buy": labels.STRONG_BUY_DRAWDOWN,
                      "avoid": labels.AVOID_DRAWDOWN, "new_high_sessions": labels.NEW_HIGH_SESSIONS,
                      "strong_sell_days": labels.STRONG_SELL_DAYS},
            "schedule": (f"after each trading day's close ({labels.run_time().strftime('%H:%M')} ET)"
                         if labels.schedule_enabled() else None)}


@router.get("/labels")
def get_labels():
    return {**labels.latest(), **_label_meta(),
            "disclaimer": "Labels describe where each stock sits against its 52-week high under fixed rules. "
                          "They are untested and not financial advice."}


@router.post("/labels/refresh")
def refresh_labels():
    return labels.run()


async def labels_loop() -> None:
    """Checks every 10 min; labels once per trading day after the close. Never raises."""
    tries_on, tries = None, 0
    while True:
        try:
            now = datetime.now(service.ET)
            if tries_on != now.date():
                tries_on, tries = now.date(), 0
            hours = market_calendar.session_hours(now.date())
            last = labels.latest()["label_date"]
            # Yahoo can take a while to publish the day's bar: up to 3 tries a day
            if tries < 3 and labels.due(now, hours[1] if hours else None, last):
                tries += 1
                await asyncio.to_thread(labels.run)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Top 50 labels loop error")
        await asyncio.sleep(600)


async def daily_loop() -> None:
    """Checks every 5 min; runs once a week on the scheduled day (service.due). Never raises."""
    failures_on, failures = None, 0
    while True:
        try:
            now = datetime.now(service.ET)
            last = store.last_run("ok")
            if failures_on != now.date():
                failures_on, failures = now.date(), 0
            if failures < 3 and service.due(now, last["run_date"] if last else None):
                result = await asyncio.to_thread(service.run, "schedule")
                if result.get("status") == "failed":
                    failures += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Top 50 daily loop error")
        await asyncio.sleep(300)
