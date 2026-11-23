"""
A weekly research run, on the research machine (WEEKLY_RESEARCH_ENABLED=true):

  1. Candidates   the latest Top 50 list (refreshed first, numbers only, if older than 6 days)
                  plus WEEKLY_EXTRA_SYMBOLS
  2. Data         prices, earnings week, market (dossier.py); stocks reporting earnings that
                  week, illiquid or too short a history are excluded
  3. Pre-rank     numbers score; the best WEEKLY_MAX_CANDIDATES (default 15) get headlines,
                  filings and a model review
  4. Model        review each, then rank (research.py); VIX ≥ WEEKLY_MAX_VIX (30) → no picks
  5. Plan         entry / stop / target from close and ATR (plan.py)
  6. Save, push   to WEEKLY_PUSH_URL with WEEKLY_PUSH_TOKEN (the trading server's
                  WEEKLY_IMPORT_TOKEN), retried a few times

Schedule: WEEKLY_RUN_DAY (default sun) at WEEKLY_RUN_TIME (default 19:00) ET, once a week,
or as soon as the machine is up later that week before the entry window closes.
"""
from __future__ import annotations

import logging
import os
import re
import socket
import threading
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import requests

from api.weekly import dossier, llm, plan, research, store

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
TOP50_MAX_AGE_DAYS = 6

_lock = threading.Lock()
_progress: dict = {"running": False}


def progress() -> dict:
    return dict(_progress)


def _set(**kw) -> None:
    _progress.update(kw)


def _flag(name: str, default: str = "false") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes"}


def research_enabled() -> bool:
    return _flag("WEEKLY_RESEARCH_ENABLED")


def max_candidates() -> int:
    try:
        return max(1, int(os.environ.get("WEEKLY_MAX_CANDIDATES", "") or 15))
    except ValueError:
        return 15


def max_vix() -> float:
    try:
        return float(os.environ.get("WEEKLY_MAX_VIX", "") or 30)
    except ValueError:
        return 30.0


def extra_symbols() -> List[str]:
    raw = os.environ.get("WEEKLY_EXTRA_SYMBOLS", "")
    return sorted({s.strip().upper() for s in raw.split(",") if re.fullmatch(r"[A-Za-z.\-]{1,10}", s.strip())})


# ── schedule ─────────────────────────────────────────────────────────────────

def run_day() -> int:
    d = (os.environ.get("WEEKLY_RUN_DAY", "") or "sun").strip().lower()[:3]
    return DAYS.index(d) if d in DAYS else 6


def run_time() -> time:
    try:
        return time.fromisoformat(os.environ.get("WEEKLY_RUN_TIME", "") or "19:00")
    except ValueError:
        return time(19, 0)


def schedule_label() -> str:
    return f"every {DAYS[run_day()].capitalize()} at {run_time().strftime('%H:%M')} ET"


def _scheduled_at(week: date) -> datetime:
    """The scheduled moment for a trading week: run day/time on or before that Monday's week."""
    monday = datetime.combine(week, run_time(), ET)
    offset = run_day() if run_day() < 5 else run_day() - 7   # sat/sun belong to the week before
    return monday + timedelta(days=offset)


def due(now: Optional[datetime] = None) -> Optional[str]:
    """The week to research now, or None. Catches up if the machine was asleep at the time,
    as long as the week's entry window is still open."""
    if not research_enabled():
        return None
    now = (now or datetime.now(timezone.utc)).astimezone(ET)
    week = plan.week_of(now.date())
    if now < _scheduled_at(week) or store.ran_for_week(week.isoformat(), "schedule"):
        return None
    deadline = plan.week_dates(week)["entry_deadline"]
    if deadline is None or now.date().isoformat() > deadline:
        return None
    return week.isoformat()


# ── the run ──────────────────────────────────────────────────────────────────

def _top50_candidates() -> tuple:
    """([{symbol, name, theme, fundamentals}], top50 run date). Refreshes the list first if stale."""
    from api.top50 import service as top50_service, store as top50
    last = top50.last_run("ok")
    fresh = last and (date.today() - date.fromisoformat(last["run_date"])).days <= TOP50_MAX_AGE_DAYS
    if not fresh:
        _set(stage="Top 50 refresh (numbers only)")
        res = top50_service.run(trigger="weekly", use_ai=False)
        if res.get("status") != "ok" and not last:
            raise RuntimeError(f"no Top 50 list and the refresh failed: {res.get('error') or res.get('detail')}")
        last = top50.last_run("ok")
    members = [m["symbol"] for m in top50.members(last["id"])]
    evals = top50.evals(last["id"], members)
    out = []
    for sym in members:
        e = evals.get(sym) or {}
        m = e.get("metrics") or {}
        out.append({"symbol": sym, "name": m.get("name"), "theme": e.get("theme_name"),
                    "fundamentals": {k: m.get(k) for k in ("rev_cagr", "revenue_ttm_growth", "op_margin", "fcf_margin",
                                                           "roic_avg", "debt_to_equity", "pe", "forward_pe",
                                                           "market_cap", "latest_fy")}})
    return out, last["run_date"]


def start(trigger: str = "manual", week: Optional[str] = None) -> dict:
    if not research_enabled():
        return {"status": "off", "detail": "weekly research runs on the research machine (WEEKLY_RESEARCH_ENABLED=true)"}
    if _progress.get("running"):
        return {"status": "busy", "detail": "a research run is already going"}
    threading.Thread(target=run, kwargs={"trigger": trigger, "week": week}, daemon=True,
                     name="weekly-research").start()
    return {"status": "started"}


def run(trigger: str = "manual", week: Optional[str] = None, now: Optional[datetime] = None) -> dict:
    if not _lock.acquire(blocking=False):
        return {"status": "busy"}
    now = now or datetime.now(timezone.utc)
    week = week or plan.week_of(now.astimezone(ET).date()).isoformat()
    run_id = store.start(week, trigger, llm.model())
    t0 = _time.monotonic()
    usage: Dict[str, float] = {}
    _set(running=True, run_id=run_id, stage="starting", done=0, total=0, started_at=now.isoformat(), week_of=week)
    try:
        st = llm.status()
        if not st["ok"]:
            raise RuntimeError(st["detail"])

        cands, top50_date = _top50_candidates()
        seen = {c["symbol"] for c in cands}
        cands += [{"symbol": s, "name": None, "theme": None, "fundamentals": {}} for s in extra_symbols() if s not in seen]

        _set(stage="prices", done=0, total=len(cands))
        bars = dossier.history([c["symbol"] for c in cands] + ["SPY"])
        spy = dossier.technicals(bars.get("SPY"))
        mkt = dossier.market_context(spy, dossier.vix_level())
        mkt_text = dossier.market_text(mkt)
        monday = date.fromisoformat(week)
        earnings, earnings_gap = dossier.earnings_in(monday, monday + timedelta(days=4))

        considered, excluded = [], []
        for c in cands:
            t = dossier.technicals(bars.get(c["symbol"]))
            why = dossier.exclusion(t, earnings.get(c["symbol"]))
            if why:
                excluded.append({"symbol": c["symbol"], "why": why})
                continue
            considered.append({**c, "tech": t, "tech_score": dossier.tech_score(t, spy)})
        considered.sort(key=lambda c: -c["tech_score"])
        chosen, not_reviewed = considered[:max_candidates()], considered[max_candidates():]

        stand_down = mkt.get("vix") is not None and mkt["vix"] >= max_vix()
        since = dossier.news_since(now)
        if not stand_down:
            for i, c in enumerate(chosen, 1):
                _set(stage=f"model review: {c['symbol']}", done=i - 1, total=len(chosen))
                c["news"] = dossier.headlines(c["symbol"], c.get("name"), since)
                c["filings"] = dossier.filings(c["symbol"], now - timedelta(days=14))
                c["sheet"] = dossier.stock_text(c["symbol"], c)
                try:
                    c["review"], u = research.review(c["symbol"], c["sheet"], mkt_text, week)
                    research.add_usage(usage, u)
                except Exception as exc:
                    logger.warning("weekly: review failed for %s: %s", c["symbol"], exc)
                    c["review"] = {**research.validate_review({}), "notes": f"review failed: {type(exc).__name__}"}

        kept = [c for c in chosen if (c.get("review") or {}).get("verdict") == "candidate"]
        _set(stage="model ranking", done=len(chosen), total=len(chosen))
        if stand_down:
            ranked = {"market_note": f"VIX {mkt['vix']} is at or above {max_vix():.0f}: no new swing trades this week.",
                      "picks": [], "notes": ["market stand-down (VIX)"]}
        else:
            ranked, u = research.rank(kept, mkt_text, week)
            research.add_usage(usage, u)

        by_sym = {c["symbol"]: c for c in chosen}
        picks = []
        for i, p in enumerate(ranked["picks"], 1):
            c = by_sym[p["symbol"]]
            lv = plan.levels(c["tech"]["close"], c["tech"]["atr14"])
            if not lv:
                continue
            picks.append({"rank": i, "symbol": c["symbol"], "name": c.get("name"), "theme": c.get("theme"),
                          "why": p["why"], **lv, "setup": c["review"]["setup"],
                          "conviction": c["review"]["conviction"], "news_read": c["review"]["news_read"],
                          "thesis": c["review"]["thesis"], "risks": c["review"]["risks"],
                          "catalysts_this_week": c["review"]["catalysts_this_week"],
                          "news": c.get("news") or [], "close_date": c["tech"]["close_date"]})
        preview = plan.size_picks(picks, plan_equity(), plan_equity())
        for p, s in zip(picks, preview):
            p["example_shares"], p["example_cost"] = s["shares"], s["cost"]

        usage["minutes"] = round((_time.monotonic() - t0) / 60, 1)
        market = {**mkt, "text": mkt_text, "stand_down": stand_down,
                  "note": ranked.get("market_note"), "notes": ranked.get("notes"),
                  "top50_date": top50_date, "earnings_gap": earnings_gap, "plan_params": plan.params(),
                  "week": plan.week_dates(monday), "excluded": excluded,
                  "not_reviewed": [c["symbol"] for c in not_reviewed]}
        candidates = [{"symbol": c["symbol"], "name": c.get("name"), "theme": c.get("theme"),
                       "tech_score": c["tech_score"], "tech": c["tech"], "review": c.get("review"),
                       "news": c.get("news") or [], "sheet": c.get("sheet")} for c in chosen]
        store.finish(run_id, status="ready", market=market, picks=picks, candidates=candidates, usage=usage)
        logger.info("Weekly research %s for %s: %d reviewed, %d kept, %d picks in %.1f min",
                    run_id, week, len(chosen), len(kept), len(picks), usage["minutes"])
        push(run_id)
        return {"status": "ok", "run_id": run_id, "picks": len(picks)}
    except Exception as exc:
        logger.exception("Weekly research failed")
        store.finish(run_id, status="failed", usage=usage or None, error=f"{type(exc).__name__}: {exc}"[:500])
        from api.weekly import notify
        notify.failure_email("weekly research failed", f"Run {run_id} for the week of {week}: {type(exc).__name__}: {exc}",
                             f"run-{run_id}")
        return {"status": "failed", "run_id": run_id, "error": str(exc)}
    finally:
        _set(running=False, stage="idle")
        _lock.release()


def plan_equity() -> float:
    """Account size for the example share counts shown on the research machine."""
    from api.weekly import paper
    return paper.start_cash()


# ── push to the trading server ───────────────────────────────────────────────

def push_target() -> Optional[str]:
    return os.environ.get("WEEKLY_PUSH_URL", "").strip() or None


def payload(run: dict) -> dict:
    return {"origin_id": run["id"], "host": socket.gethostname()[:60], "week_of": run["week_of"],
            "model": run["model"], "market": run["market"], "usage": run["usage"],
            "picks": run["picks"], "candidates": run["candidates"]}


def push(run_id: int, attempts: int = 4) -> dict:
    url, token = push_target(), os.environ.get("WEEKLY_PUSH_TOKEN", "").strip()
    if not url or not token:
        res = {"status": "skipped", "detail": "WEEKLY_PUSH_URL / WEEKLY_PUSH_TOKEN not set"}
        store.set_push(run_id, res)
        return res
    run = store.get(run_id)
    res: dict = {}
    for i in range(attempts):
        try:
            r = requests.post(url, json=payload(run), headers={"X-Weekly-Token": token}, timeout=60)
            if r.status_code == 200:
                res = {"status": "ok", "at": plan.now_iso(), "response": r.json()}
                break
            res = {"status": "failed", "at": plan.now_iso(), "detail": f"HTTP {r.status_code}: {r.text[:200]}"}
            if r.status_code in (400, 401, 403):
                break   # retrying won't help
        except Exception as exc:
            res = {"status": "failed", "at": plan.now_iso(), "detail": type(exc).__name__}
        _time.sleep(min(60, 5 * 2 ** i))
    store.set_push(run_id, res)
    logger.info("Weekly push of run %s: %s", run_id, res.get("status"))
    if res.get("status") == "failed" and attempts > 1:
        from api.weekly import notify
        notify.failure_email("sending the picks to AWS failed",
                             f"Run {run_id} (week of {run['week_of']}): {res.get('detail')}. The run is saved on the "
                             "research Mac and can be sent again.", f"push-{run_id}")
    return res


# ── import on the trading server ─────────────────────────────────────────────

_SYM = re.compile(r"^[A-Z][A-Z.\-]{0,9}$")


def clean_import(body: dict) -> dict:
    """Check a pushed run; raise ValueError with the reason if it can't be traded safely."""
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    try:
        week = date.fromisoformat(str(body.get("week_of")))
        origin = int(body.get("origin_id"))
    except (TypeError, ValueError):
        raise ValueError("week_of (YYYY-MM-DD) and origin_id are required")
    if week.weekday() != 0:
        raise ValueError("week_of must be a Monday")
    picks = body.get("picks")
    if not isinstance(picks, list) or len(picks) > 10:
        raise ValueError("picks must be a list of at most 10")
    out = []
    for i, p in enumerate(picks, 1):
        sym = str((p or {}).get("symbol") or "").upper()
        try:
            entry, stop, target = (float(p[k]) for k in ("entry_limit", "stop", "target"))
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"pick {i}: entry_limit, stop and target must be numbers")
        if not _SYM.match(sym):
            raise ValueError(f"pick {i}: bad symbol")
        if not 0 < stop < entry < target:
            raise ValueError(f"{sym}: needs 0 < stop < entry_limit < target")
        out.append({**{k: v for k, v in p.items() if k not in ("shares", "cost", "risk_usd")},
                    "symbol": sym, "rank": i, "entry_limit": entry, "stop": stop, "target": target})
    return {"origin_id": origin, "week_of": week.isoformat(), "model": str(body.get("model") or "")[:80],
            "market": body.get("market"), "usage": body.get("usage"), "picks": out,
            "candidates": body.get("candidates") if isinstance(body.get("candidates"), list) else [],
            "host": re.sub(r"[^A-Za-z0-9.\-]", "", str(body.get("host") or "remote"))[:60] or "remote"}
