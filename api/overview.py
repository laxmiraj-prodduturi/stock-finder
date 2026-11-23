"""
The Overview page (GET /overview): the three paper accounts side by side, the market, recent
trades, what runs next, and system health, in one call. Built from the same sources as the other
pages (performance, paper_report, weekly), so the numbers always agree with them.

Each part is computed independently: one that fails comes back as {"error": ...} and the
rest of the page still loads.
"""
from __future__ import annotations

import logging
import os
import threading
import time as _time
from datetime import datetime, timezone
from typing import Callable, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

_market_cache: dict = {}
_market_lock = threading.Lock()
MARKET_TTL = 600   # seconds


def _safe(fn: Callable, *args):
    try:
        return fn(*args)
    except Exception as exc:
        logger.warning("overview: %s failed: %s", getattr(fn, "__name__", "part"), exc)
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def market() -> dict:
    """SPY (last daily close, 1-week change, trend) and VIX, cached for 10 minutes."""
    with _market_lock:
        if _market_cache.get("at") and _time.monotonic() - _market_cache["at"] < MARKET_TTL:
            return _market_cache["data"]
    from api.weekly import dossier, service
    spy = dossier.technicals(dossier.history(["SPY", "QQQ"]).get("SPY"))
    mkt = dossier.market_context(spy, dossier.vix_level())
    vix = mkt.get("vix")
    data = {"spy": {k: (spy or {}).get(k) for k in ("close", "close_date", "ret_1w", "ret_1m", "sma50", "sma200")},
            "spy_trend": mkt.get("spy_trend"), "vix": vix,
            "stand_down": vix is not None and vix >= service.max_vix(), "stand_down_at": service.max_vix()}
    with _market_lock:
        _market_cache.update(at=_time.monotonic(), data=data)
    return data


def session(now: Optional[datetime] = None) -> dict:
    from api import market_calendar
    et = (now or datetime.now(timezone.utc)).astimezone(ET)
    hours = market_calendar.session_hours(et.date())
    is_open = bool(hours) and hours[0] <= et.time() < hours[1]
    return {"now_et": et.isoformat(), "open": is_open,
            "label": "Market open" if is_open else "Market closed"}


def accounts() -> dict:
    from api import performance
    from api.weekly import paper as weekly_paper, store as weekly_store
    perf = performance.build()
    ap, tr = perf.get("autopilot") or {}, perf.get("trade_research") or {}
    apt, trt = ap.get("totals") or {}, tr.get("totals") or {}
    out = {
        "autopilot": {"start_cash": ap.get("start_cash"), "value": round((ap.get("start_cash") or 0) + (apt.get("pnl") or 0), 2),
                      "pnl": apt.get("pnl"), "return_pct": apt.get("return_pct"), "trades": apt.get("trades"),
                      "win_rate": apt.get("win_rate"), "avg_r": apt.get("avg_r"), "verdict": ap.get("verdict"),
                      "verdict_detail": ap.get("verdict_detail"), "error": ap.get("error")},
        "trade_research": {"started": tr.get("started"), "start_cash": tr.get("start_cash"), "value": trt.get("value"),
                           "pnl": trt.get("pnl"), "return_pct": trt.get("return_pct"),
                           "spy_return_pct": trt.get("spy_return_pct"), "vs_spy_pts": trt.get("vs_spy_pts"),
                           "open_positions": trt.get("open_positions"), "error": tr.get("error")},
        "weekly": None,
    }
    latest = weekly_store.latest("ready")
    wk = {"latest": {k: latest.get(k) for k in ("id", "week_of", "model", "source", "created_at")} if latest else None}
    if latest:
        m = latest.get("market") or {}
        wk["latest"].update(picks=len(latest.get("picks") or []), vix=m.get("vix"),
                            stand_down=bool(m.get("stand_down")) or "market stand-down (VIX)" in (m.get("notes") or []))
    if weekly_paper.enabled():
        p = weekly_paper.summary(limit=20)
        wk.update(start_cash=p["start_cash"], value=p["value"], pnl=round(p["value"] - p["start_cash"], 2),
                  return_pct=p["return_pct"], closed=p["closed"], wins=p["wins"], avg_r=p["avg_r"],
                  open=sum(1 for t in p["trades"] if t["status"] == "open"),
                  pending=sum(1 for t in p["trades"] if t["status"] == "pending"))
    out["weekly"] = wk
    out["ai_cost"] = perf.get("ai_cost")
    return out


def recent_trades(limit: int = 8) -> List[dict]:
    """Closed trades from every account, newest first."""
    from api import paper_report
    from api.weekly import paper as weekly_paper
    rows = []
    for t in (paper_report.build(weeks=4).get("recent_trades") or []):
        rows.append({"account": "AutoPilot", "symbol": t["symbol"], "at": t["exited_at"], "reason": t["reason"],
                     "pnl": t["pnl"], "r": t.get("r")})
    if weekly_paper.enabled():
        for t in weekly_paper.summary(limit=40)["trades"]:
            if t["status"] == "closed":
                rows.append({"account": "Weekly Picks", "symbol": t["symbol"], "at": t["exited_at"],
                             "reason": t["exit_reason"], "pnl": t["pnl"], "r": t.get("r")})
    try:
        from api.trade_research import paper as tr_paper
        if tr_paper.mode() == "paper":
            for o in tr_paper.orders(30):
                if o["status"] == "filled":
                    rows.append({"account": "Trade Research", "symbol": o["symbol"], "at": o["filled_at"],
                                 "reason": f"{o['side']} filled", "pnl": None, "r": None,
                                 "detail": f"{o['shares']} @ ${o['fill_price']:,.2f}"})
    except Exception as exc:
        logger.info("overview: trade research orders unavailable: %s", exc)

    def key(r):
        try:
            return datetime.fromisoformat(str(r["at"]).replace("Z", "+00:00")).astimezone(timezone.utc)
        except (TypeError, ValueError):
            return datetime.min.replace(tzinfo=timezone.utc)
    rows.sort(key=key, reverse=True)
    return rows[:limit]


def schedule() -> List[dict]:
    from api import autopilot_schedule
    from api.trade_research import service as tr_service
    from api.weekly import router as weekly_router, service as weekly_service
    out = []
    if autopilot_schedule.enabled():
        out.append({"when": f"Trading days {autopilot_schedule.start_time().strftime('%-H:%M')} ET",
                    "what": "AutoPilot starts its paper session"})
    if tr_service.auto_enabled():
        out.append({"when": "Trading days 10:00 ET", "what": "Trade Research daily paper run"})
    out.append({"when": weekly_service.schedule_label().replace("every ", ""),
                "what": "Weekly research on the research Mac"})
    out.append({"when": f"Mon {weekly_router.expect_by().strftime('%-H:%M')} ET",
                "what": "Alert if no Weekly Picks run has arrived"})
    return out


def system() -> dict:
    from api.weekly import compare, notify, paper as weekly_paper, store as weekly_store
    latest = weekly_store.latest(None)
    return {"email": notify.configured(), "claude_compare": compare.claude_enabled(),
            "receiving_picks": weekly_paper.enabled(),
            "last_research": {k: latest.get(k) for k in ("week_of", "status", "source", "created_at")} if latest else None}


def build() -> dict:
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "session": _safe(session),
            "market": _safe(market), "accounts": _safe(accounts), "recent_trades": _safe(recent_trades),
            "schedule": _safe(schedule), "system": _safe(system),
            "live_orders_possible": "sandbox" not in (os.environ.get("TRADIER_TRADING_BASE_URL") or "").lower()}
