"""
HTTP endpoints for the Trade Research tab (under /trade-research, behind the app's login).

  GET  /trade-research/inputs                    candidates, rating meaning, account, limits
  POST /trade-research/run                       start research (background; Claude + web search)
  GET  /trade-research/status                    progress of the running research
  GET  /trade-research/proposals                 recent proposals
  GET  /trade-research/proposals/{id}            one proposal
  POST /trade-research/proposals/{id}/order      preview or place that proposal's exact order
  GET  /trade-research/paper/orders               paper orders (open, filled, expired, cancelled)
  (background) auto_paper_loop                    once a trading day: the default engine's paper orders
  POST /trade-research/paper/orders/{id}/cancel   cancel an open paper order
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Literal, Optional

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.trade_research import paper, research, service, store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/trade-research", tags=["trade-research"])

DISCLAIMER = ("Research to support your own decision, not financial advice. Nothing is bought or sold "
              "unless you press the order button; in paper mode orders only move the simulated account. "
              "Claude's numbers come from its cited sources; check them.")


class RunRequest(BaseModel):
    horizon: str = Field(default="3–5 years", max_length=40)
    risk: Literal["moderate", "aggressive"] = "moderate"
    restrictions: str = Field(default="", max_length=500)
    engine: Optional[Literal["rules", "claude"]] = None   # default: TRADE_RESEARCH_ENGINE (rules)


class OrderRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=10)
    side: Literal["buy", "sell"]
    preview: bool = True
    duration: Literal["day", "gtc"] = "day"


@router.get("/inputs")
def inputs():
    cands, meaning = service.candidates()
    try:
        acct, acct_error = service.account(), None
    except Exception as exc:
        acct, acct_error = None, f"{type(exc).__name__}: {exc}"[:300]
    today = datetime.now(service.ET).date().isoformat()
    return {"candidates": cands, "rating_meaning": meaning, "account": acct, "account_error": acct_error,
            "mode": paper.mode(), "paper_orders": paper.orders(30) if paper.mode() == "paper" else [],
            "budget": round(acct["settled_cash"] * service.BUDGET_SHARE, 2) if acct else None,
            "runs_today": store.runs_on(today), "max_runs_per_day": service.max_runs_per_day(),
            "research_status": research.disabled_reason(), "model": research.model(),
            "engine": service.engine(), "auto": {"enabled": service.auto_enabled(),
                                                 "window_et": "10:00–15:30, trading days, once a day",
                                                 "ran_today": store.ran_today(today, source="auto")},
            "broker_mode": service.broker_mode(), "progress": service.progress(), "disclaimer": DISCLAIMER}


@router.post("/run")
def run(req: RunRequest):
    return service.start(req.model_dump())


@router.get("/paper/orders")
def paper_orders():
    return {"orders": paper.orders(100)}


@router.post("/paper/orders/{order_id}/cancel")
def paper_cancel(order_id: int):
    if not paper.cancel(order_id):
        raise HTTPException(400, "order not found or not open")
    return {"cancelled": True}


async def paper_fill_loop() -> None:
    """Every 5 minutes: fill open paper orders the live price has reached, expire old DAY orders."""
    while True:
        try:
            if paper.mode() == "paper":
                await asyncio.to_thread(paper.check_fills)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Paper fill check failed")
        await asyncio.sleep(300)


async def auto_paper_loop() -> None:
    """Every 5 minutes: once a trading day (10:00–15:30 ET), run the default engine and place its
    paper orders. Paper mode only (service.auto_enabled); never touches a live account."""
    while True:
        try:
            if await asyncio.to_thread(service.auto_due):
                await asyncio.to_thread(service.auto_run)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Trade Research auto run failed")
        await asyncio.sleep(300)


@router.get("/status")
def status():
    return {"progress": service.progress()}


@router.get("/proposals")
def proposals(limit: int = 20):
    return {"proposals": store.recent(min(max(limit, 1), 100))}


@router.get("/proposals/{pid}")
def proposal(pid: int):
    p = store.get(pid)
    if not p:
        raise HTTPException(404, "proposal not found")
    return p


@router.post("/proposals/{pid}/order")
def place(pid: int, req: OrderRequest):
    try:
        return service.order(pid, req.symbol, req.side, preview=req.preview, duration=req.duration)
    except service.OrderRefused as exc:
        raise HTTPException(400, str(exc))
    except requests.HTTPError as exc:
        raise HTTPException(502, f"broker rejected the order: {exc}")
