"""
Top 50 refresh:

Weekly (see Schedule below):
  1. Yahoo screener  ~1,500 S&P 1500 stocks → ~300 in the themes with market cap
                     ≥ $1B, positive free cash flow, revenue not shrinking (screener.py)
  2. Finnhub         3- and 5-year fundamentals for those ~300 (finnhub.py)
  3. Data filters    the prompt's thresholds, with near-misses flagged (scoring.py)
  4. Claude          picks and explains the final 50 (ai_pick.py); if Claude is
                     unavailable, a numbers-based list is used (selection.py)
  5. Diff            entered / exited alerts with reasons, saved (store.py)

    from api.top50 import service
    service.run(trigger="manual")        # blocking; the API runs it in a thread

Schedule: once a week, every Monday at 08:00 ET (TOP50_RUN_DAY, TOP50_RUN_TIME),
before the open, on the previous close's data. It runs on market holidays too,
since it only needs the last close. If the server was down at that time, the
run happens as soon as it is back the same day. TOP50_SCHEDULE=false turns the
schedule off; the "Refresh now" button still works.

Data that fails to download today is not a reason to drop a stock: the last
cached copy is used and counted under data gaps.
"""
from __future__ import annotations

import logging
import os
import statistics
import threading
from datetime import datetime, time, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from api.top50 import ai_pick, finnhub, scoring, screener, selection, store, themes

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
DATA_SOURCE = "yahoo-screener+finnhub"
SCREENED_OUT = ("no longer passes the Yahoo screen (market cap ≥ $1B, positive free cash flow over the "
                "last 12 months, revenue not shrinking)")

_lock = threading.Lock()
_progress: dict = {"running": False}


def progress() -> dict:
    return dict(_progress)


def _set(**kw) -> None:
    _progress.update(kw)


# ── scheduling ───────────────────────────────────────────────────────────────

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def schedule_enabled() -> bool:
    return os.environ.get("TOP50_SCHEDULE", "true").strip().lower() not in {"0", "false", "no"}


def run_day() -> int:
    """0 = Monday."""
    day = (os.environ.get("TOP50_RUN_DAY", "") or "mon").strip().lower()[:3]
    return DAYS.index(day) if day in DAYS else 0


def run_time() -> time:
    try:
        return time.fromisoformat(os.environ.get("TOP50_RUN_TIME", "") or "08:00")
    except ValueError:
        return time(8, 0)


def schedule_label() -> str:
    return f"every {DAYS[run_day()].capitalize()} at {run_time().strftime('%H:%M')} ET"


def due(now_et: datetime, last_run_date: Optional[str]) -> bool:
    """Run on the scheduled weekday after run_time(), unless that day's run already succeeded."""
    if now_et.weekday() != run_day() or now_et.time() < run_time():
        return False
    return last_run_date != now_et.date().isoformat()


# ── data ─────────────────────────────────────────────────────────────────────

def _load_data(prev_members: List[str]) -> tuple:
    """({sym: {'quote', 'fh', 'screened', 'quote_stale', 'fh_date'}}, gaps)."""
    reason = finnhub.disabled_reason()
    if reason:
        raise RuntimeError(reason)

    _set(stage="screener", done=0, total=0)
    screened = screener.run()
    symbols = sorted(set(screened) | set(prev_members))
    cached = store.load_fundamentals(symbols)
    gaps = {"finnhub_failed_used_cache": 0, "finnhub_missing": 0, "members_screened_out": 0}

    data: Dict[str, dict] = {}
    for sym in symbols:
        if sym in screened:
            store.save_fundamentals(sym, info=screened[sym])
            data[sym] = {"quote": screened[sym], "screened": True, "quote_stale": False}
        elif (cached.get(sym) or {}).get("info"):
            gaps["members_screened_out"] += 1
            data[sym] = {"quote": cached[sym]["info"], "screened": False, "quote_stale": True}

    fresh_after = datetime.utcnow() - timedelta(hours=finnhub.CACHE_HOURS)
    todo = [s for s in data if not ((cached.get(s) or {}).get("statements")
                                    and (cached[s].get("statements_at") or datetime.min) > fresh_after)]
    _set(stage="finnhub", done=0, total=len(todo))
    fetched = finnhub.fetch_many(todo, on_progress=lambda i, n: _set(done=i, total=n))
    for sym, d in data.items():
        fh = fetched.get(sym)
        if fh:
            store.save_fundamentals(sym, statements=fh)
            d["fh"], d["fh_date"] = fh, datetime.utcnow()
        elif (cached.get(sym) or {}).get("statements"):
            if sym in fetched:
                gaps["finnhub_failed_used_cache"] += 1
            d["fh"], d["fh_date"] = cached[sym]["statements"], cached[sym].get("statements_at")
        else:
            gaps["finnhub_missing"] += 1
            d["fh"], d["fh_date"] = None, None
    return data, gaps


# ── evaluation ───────────────────────────────────────────────────────────────

def evaluate(data: Dict[str, dict], now: Optional[datetime] = None) -> Dict[str, dict]:
    """Metrics, filter status and reference score for each symbol."""
    evals: Dict[str, dict] = {}
    for sym, d in data.items():
        q = d["quote"]
        theme = themes.by_id(q["theme_id"]) if q.get("theme_id") else themes.theme_for(q.get("industry"))
        m = scoring.compute_metrics(q, d.get("fh"), now)
        status, blocking, near = scoring.classify(m, theme)
        if not d.get("screened"):
            status, blocking, near = "fail", [SCREENED_OUT] + blocking, []
        evals[sym] = {"metrics": m, "theme_id": theme["id"] if theme else None,
                      "theme_name": theme["name"] if theme else None,
                      "status": status, "failures": blocking, "near_miss": near,
                      "info_stale": d.get("quote_stale", False), "price_date": m.get("price_date"),
                      "profile_date": d["fh_date"].strftime("%Y-%m-%d") if d.get("fh_date") else None}

    peers: Dict[str, List[float]] = {}
    for e in evals.values():
        ev = e["metrics"].get("ev_ebitda")
        if e["theme_id"] and ev and 0 < ev < 200:
            peers.setdefault(e["theme_id"], []).append(ev)
    medians = {t: statistics.median(v) for t, v in peers.items() if len(v) >= 3}

    for e in evals.values():
        if e["theme_id"]:
            e["score"] = scoring.score(e["metrics"], themes.by_id(e["theme_id"]), medians.get(e["theme_id"]))
            e["peer_ev_ebitda"] = medians.get(e["theme_id"])
        else:
            e["score"] = None
    return evals


def _summary(evals, members, tiers, gaps, baseline) -> dict:
    by_theme: Dict[str, int] = {}
    caps = {"large": 0, "mid": 0, "small": 0, "unknown": 0}
    for s in members:
        by_theme[evals[s]["theme_id"]] = by_theme.get(evals[s]["theme_id"], 0) + 1
        caps[scoring.cap_bucket(evals[s]["metrics"].get("market_cap"))] += 1
    tier_counts: Dict[str, int] = {}
    for t in tiers.values():
        tier_counts[t] = tier_counts.get(t, 0) + 1
    price_dates = sorted({e.get("price_date") for e in evals.values() if e.get("price_date")})
    return {
        "data_source": DATA_SOURCE, "universe": len(screener.universe()),
        "screened": sum(1 for e in evals.values() if SCREENED_OUT not in e["failures"]),
        "passed": sum(1 for e in evals.values() if e.get("status") == "pass"),
        "near_miss": sum(1 for e in evals.values() if e.get("status") == "near_miss"),
        "near_miss_listed": sum(1 for s in members if evals[s].get("status") == "near_miss"),
        "list_size": len(members), "baseline": baseline,
        "price_date": price_dates[-1] if price_dates else None,
        "by_theme": by_theme, "cap_mix": caps, "tiers": tier_counts,
        "data_gaps": {**gaps,
                      "members_without_5y_cagr": sum(1 for s in members
                                                     if evals[s]["metrics"].get("rev_cagr_5y") is None)},
    }


# ── the run ──────────────────────────────────────────────────────────────────

def _ai_pick(evals: Dict[str, dict], prev_members: List[str], prev_evals: Dict[str, dict],
             run_date: str, run_id: Optional[int] = None) -> dict:
    """Claude's list, validated. {'off'|'error': why} when it can't run; the caller falls back."""
    reason = ai_pick.disabled_reason()
    if reason:
        return {"off": reason}
    used = store.ai_runs_on(run_date)
    if used >= ai_pick.max_runs_per_day():
        return {"off": f"daily limit reached ({used} AI runs today, TOP50_AI_MAX_RUNS_PER_DAY)"}
    candidates = ai_pick.choose_candidates(evals, prev_members)
    if not candidates:
        return {"off": "no candidates passed the filters"}
    prev_ai = {s: (prev_evals.get(s) or {}).get("ai") for s in prev_members}
    facts = [ai_pick.candidate_facts(s, evals[s], prev_ai.get(s)) for s in candidates]
    prev_list = [{"symbol": s, "tier": (prev_ai.get(s) or {}).get("tier")} for s in prev_members]
    _set(stage="Claude review", done=0, total=len(candidates))
    if run_id is not None:
        store.mark_ai_attempt(run_id)
    try:
        out, usage = ai_pick.call(ai_pick.user_message(run_date, facts, prev_list))
    except Exception as exc:
        logger.warning("Top 50 AI pick failed: %s: %s", type(exc).__name__, exc)
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}
    v = ai_pick.validate(out, candidates, evals, prev_members)
    v.update(usage=usage, candidates=len(candidates))
    return v


def run(trigger: str = "manual", now: Optional[datetime] = None, use_ai: bool = True) -> dict:
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "detail": "a refresh is already running"}
    now = now or datetime.now(timezone.utc)
    run_date = now.astimezone(ET).date().isoformat()
    run_id = store.run_start(run_date, trigger)
    _set(running=True, run_id=run_id, stage="starting", done=0, total=0, started_at=now.isoformat())
    try:
        prev_run = store.last_run("ok")
        prev_members = [m["symbol"] for m in store.members(prev_run["id"])] if prev_run else []
        prev_evals = store.evals(prev_run["id"]) if prev_run else {}
        prev_ranks = store.ranks(prev_run["id"]) if prev_run else {}
        prev_summary = (prev_run or {}).get("summary") or {}

        data, gaps = _load_data(prev_members)
        _set(stage="scoring")
        evals = evaluate(data, now)

        picked = selection.select(evals, prev_members)  # numbers-based ranks, kept for reference
        ai = (_ai_pick(evals, prev_members, prev_evals, run_date, run_id) if use_ai
              else {"off": "off for this run"})
        mode = "ai" if ai.get("members") else "numbers"
        # No alerts on the first run, or when the method or data source changed since the
        # last list: differences would come from the switch, not from the companies.
        baseline = (prev_run is None or prev_summary.get("mode", "numbers") != mode
                    or prev_summary.get("data_source") != DATA_SOURCE)

        if mode == "ai":
            members, tiers = ai["members"], ai["tiers"]
            for sym, a in ai["analysis"].items():
                evals[sym]["ai"] = a
            changes = [] if baseline else ai_pick.changes(prev_members, ai, evals, prev_evals,
                                                          picked["ranks"], prev_ranks)
        else:
            members = picked["members"]
            tiers = selection.assign_tiers(members, evals)
            changes = [] if baseline else selection.diff(prev_members, members, evals, prev_evals,
                                                         picked["ranks"], prev_ranks, picked["cap_blocked"])
        store.save_results(run_id, run_date, evals, picked["ranks"], members, tiers, changes)
        summary = _summary(evals, members, tiers, gaps, baseline=baseline)
        summary.update(mode=mode,
                       ai={k: v for k, v in ai.items() if k not in ("members", "tiers", "analysis", "exit_reasons")})
        if "usage" in ai or "error" in ai:
            summary["ai_attempted"] = True  # keeps the attempt counted after the summary is rewritten
        summary["entered"] = sum(1 for c in changes if c["change"] == "entered")
        summary["exited"] = sum(1 for c in changes if c["change"] == "exited")
        store.run_finish(run_id, status="ok", summary=summary)
        logger.info("Top 50 run %s (%s): %d passed, %d near-miss, %d entered, %d exited", run_id, mode,
                    summary["passed"], summary["near_miss"], summary["entered"], summary["exited"])
        _set(stage="labels")
        from api.top50 import labels  # new members get their 52-week label straight away
        summary["labels"] = labels.run().get("status")
        return {"status": "ok", "run_id": run_id, "summary": summary}
    except Exception as exc:
        logger.exception("Top 50 run failed")
        store.run_finish(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        return {"status": "failed", "run_id": run_id, "error": str(exc)}
    finally:
        _set(running=False, stage="idle")
        _lock.release()
