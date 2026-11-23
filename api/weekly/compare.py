"""
Comparison lists for each week's research run, made on the trading server when a run arrives:

  local    the research machine's picks (the open-source model), as received
  claude   Claude (WEEKLY_CLAUDE_MODEL, default Sonnet 5.5) given exactly the same fact sheets,
           market text and instructions (research.REVIEW_SYSTEM / RANK_SYSTEM), one review per
           stock and then the ranking, checked by the same code (validate_review / validate_rank)
  numbers  no model at all: the best WEEKLY_MAX_PICKS by the code's numbers score, at most 2 per theme

All three use the same plan rules (plan.levels from each stock's close and ATR), so the scorecard
compares stock selection only. A market stand-down week (VIX) has no lists to compare.

Settings (env): WEEKLY_COMPARE (default true where picks are received and ANTHROPIC_API_KEY is set),
WEEKLY_CLAUDE_MODEL, WEEKLY_CLAUDE_EFFORT (default medium).
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
from typing import Dict, List, Optional, Tuple

from api.weekly import plan, research, store

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-sonnet-5-5"
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}
SOURCES = ("local", "claude", "numbers")


def claude_enabled() -> bool:
    if os.environ.get("WEEKLY_COMPARE", "true").strip().lower() in {"0", "false", "no"}:
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def model() -> str:
    return os.environ.get("WEEKLY_CLAUDE_MODEL", "").strip() or DEFAULT_MODEL


def _effort() -> str:
    e = os.environ.get("WEEKLY_CLAUDE_EFFORT", "").strip().lower()
    return e if e in {"low", "medium", "high", "xhigh", "max"} else "medium"


def strict_schema(schema: dict) -> dict:
    """The research schemas, made acceptable to structured outputs: no numeric or array-size
    constraints (the validators clamp those), and additionalProperties false on every object."""
    s = copy.deepcopy(schema)

    def walk(node):
        if isinstance(node, dict):
            for k in ("minimum", "maximum", "maxItems", "minItems", "description"):
                node.pop(k, None)
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node.setdefault("required", list(node.get("properties", {})))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(s)
    return s


REVIEW_STRICT = strict_schema(research.REVIEW_SCHEMA)
RANK_STRICT = strict_schema(research.RANK_SCHEMA)

_client = None


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(timeout=300.0, max_retries=2)
    return _client


def claude_json(system: str, user: str, schema: dict) -> Tuple[dict, dict]:
    """(parsed JSON, usage) from one Claude call with a JSON-schema output."""
    client, mdl = _get_client(), model()
    kwargs = dict(model=mdl, max_tokens=16000, system=system,
                  messages=[{"role": "user", "content": user}],
                  output_config={"effort": _effort(), "format": {"type": "json_schema", "schema": schema}})
    if mdl.startswith(("claude-opus-5", "claude-fable-5", "claude-sonnet-5-5")):
        # on a safety decline, the API re-runs the request on a fallback model
        response = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
    else:
        response = client.messages.create(**kwargs)
    if response.stop_reason in ("refusal", "max_tokens"):
        raise RuntimeError(f"Claude stopped: {response.stop_reason}")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        raise RuntimeError("no text in Claude's reply")
    u = response.usage
    tin, tout = (u.input_tokens or 0), (u.output_tokens or 0)
    pin, pout = PRICES.get(mdl, PRICES[DEFAULT_MODEL])
    return json.loads(text), {"calls": 1, "input_tokens": tin, "output_tokens": tout,
                              "cost_usd": tin / 1e6 * pin + tout / 1e6 * pout}


def _add(total: dict, u: dict) -> None:
    for k, v in u.items():
        total[k] = total.get(k, 0) + v


# ── the three lists ──────────────────────────────────────────────────────────

def with_levels(chosen: List[dict], cands: List[dict]) -> List[dict]:
    """Picks with the same plan levels as the research machine uses (close and ATR)."""
    by_sym = {c["symbol"]: c for c in cands}
    out = []
    for p in chosen:
        c = by_sym.get(p["symbol"])
        lv = plan.levels((c or {}).get("tech", {}).get("close"), (c or {}).get("tech", {}).get("atr14")) if c else None
        if lv:
            out.append({"rank": len(out) + 1, "symbol": p["symbol"], "name": c.get("name"), "theme": c.get("theme"),
                        "why": p.get("why", ""), **lv})
    return out


def numbers_list(cands: List[dict], n: int) -> List[dict]:
    order = sorted(cands, key=lambda c: -(c.get("tech_score") or 0))
    ranked = research.validate_rank({"picks": [{"symbol": c["symbol"], "why": f"numbers score {c.get('tech_score')}"}
                                               for c in order]}, cands, n)
    return with_levels(ranked["picks"], cands)


def claude_list(cands: List[dict], market_text: str, week: str, n: int) -> Tuple[List[dict], dict]:
    usage: Dict[str, float] = {}
    reviewed = []
    for c in cands:
        if not c.get("sheet"):
            continue
        user = (f"Trading week starting {week}.\nMARKET: {market_text}\n\n{c['sheet']}\n\n"
                f"Give your verdict on {c['symbol']} for a long swing trade this week.")
        try:
            raw, u = claude_json(research.REVIEW_SYSTEM, user, REVIEW_STRICT)
            _add(usage, u)
            review = research.validate_review(raw)
        except Exception as exc:
            logger.warning("weekly compare: Claude review failed for %s: %s", c["symbol"], exc)
            review = {**research.validate_review({}), "notes": f"review failed: {type(exc).__name__}"}
        reviewed.append({**c, "review": review})
    kept = [c for c in reviewed if c["review"]["verdict"] == "candidate"]
    if kept:
        user = (f"Trading week starting {week}.\nMARKET: {market_text}\n\nCANDIDATES:\n"
                + "\n".join(research.rank_text(c) for c in kept) + f"\n\nChoose up to {n}.")
        raw, u = claude_json(research.RANK_SYSTEM.format(n=n), user, RANK_STRICT)
        _add(usage, u)
        ranked = research.validate_rank(raw, kept, n)
    else:
        ranked = {"market_note": "", "picks": [], "notes": ["no stock passed Claude's review"]}
    picks = with_levels(ranked["picks"], cands)
    reviews = {c["symbol"]: {k: c["review"][k] for k in ("verdict", "setup", "conviction", "news_read", "thesis", "risks")}
               for c in reviewed}
    usage["cost_usd"] = round(usage.get("cost_usd", 0), 4)
    return picks, {"model": model(), "effort": _effort(), "usage": usage, "market_note": ranked.get("market_note"),
                   "notes": ranked.get("notes"), "reviews": reviews,
                   "kept": [c["symbol"] for c in kept]}


def build(run_id: int) -> dict:
    """Make and store the three lists for a received run. Safe to rerun."""
    run = store.get(run_id)
    if not run:
        return {"status": "missing"}
    week, cands, market = run["week_of"], run["candidates"] or [], run["market"] or {}
    n = research.max_picks()
    stand_down = bool(market.get("stand_down")) or "market stand-down (VIX)" in (market.get("notes") or [])
    store.save_list(run_id, week, "local", status="ready", picks=run["picks"],
                    detail={"model": run.get("model"), "market_note": market.get("note")})
    if stand_down:
        why = f"market stand-down (VIX {market.get('vix')})"
        for src in ("claude", "numbers"):
            store.save_list(run_id, week, src, status="skipped", detail={"why": why})
        return {"status": "stand_down"}
    store.save_list(run_id, week, "numbers", status="ready", picks=numbers_list(cands, n))
    if not claude_enabled():
        store.save_list(run_id, week, "claude", status="skipped", detail={"why": "ANTHROPIC_API_KEY not set or WEEKLY_COMPARE=false"})
        return {"status": "ok", "claude": "skipped"}
    if not any(c.get("sheet") for c in cands):
        store.save_list(run_id, week, "claude", status="skipped", detail={"why": "the run has no fact sheets (older research machine version)"})
        return {"status": "ok", "claude": "skipped"}
    store.save_list(run_id, week, "claude", status="running")
    try:
        picks, detail = claude_list(cands, market.get("text") or "", week, n)
        store.save_list(run_id, week, "claude", status="ready", picks=picks, detail=detail)
        logger.info("Weekly compare run %s: Claude picked %d (%s, $%.3f)", run_id, len(picks), model(),
                    detail["usage"].get("cost_usd", 0))
        return {"status": "ok", "claude": len(picks)}
    except Exception as exc:
        logger.exception("Weekly compare: Claude list failed")
        store.save_list(run_id, week, "claude", status="failed", error=f"{type(exc).__name__}: {exc}"[:400])
        return {"status": "ok", "claude": "failed"}


def build_and_notify(run_id: int) -> None:
    try:
        build(run_id)
    finally:
        from api.weekly import notify
        notify.picks_email(run_id)


def start(run_id: int) -> None:
    threading.Thread(target=build_and_notify, args=(run_id,), daemon=True, name="weekly-compare").start()


# ── overview (tab and emails) ────────────────────────────────────────────────

def overview(limit: int = 26) -> dict:
    """Per week: each list's status, picks and score; plus totals over weeks with a final score."""
    weeks, totals = [], {s: {"weeks": 0, "trades": 0, "wins": 0, "r_sum": 0.0, "r_n": 0, "sum_return_pct": 0.0}
                         for s in SOURCES}
    for week in store.list_weeks(limit):
        lists = {l["source"]: l for l in store.lists_for_week(week)}
        spy = next((l["score"].get("spy_pct") for l in lists.values() if l.get("score")), None)
        weeks.append({"week_of": week, "spy_pct": spy, "lists": lists})
        for src, l in lists.items():
            sc = l.get("score") or {}
            if l["status"] != "ready" or not sc.get("final"):
                continue
            t = totals[src]
            t["weeks"] += 1
            t["trades"] += sc.get("filled", 0)
            t["wins"] += sc.get("wins", 0)
            t["sum_return_pct"] += sc.get("return_per_pick_pct") or 0
            for tr in sc.get("trades") or []:
                if tr.get("r") is not None:
                    t["r_sum"] += tr["r"]
                    t["r_n"] += 1
    for t in totals.values():
        t["avg_r"] = round(t["r_sum"] / t["r_n"], 3) if t["r_n"] else None
        t["sum_return_pct"] = round(t["sum_return_pct"], 3)
        del t["r_sum"], t["r_n"]
    return {"weeks": weeks, "totals": totals, "claude_model": model() if claude_enabled() else None}
