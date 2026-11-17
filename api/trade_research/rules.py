"""
Rules-only proposals for Trade Research: no Claude, no web search, $0 per run.

The same inputs as the Claude research (Top 50 Strong Buy / Buy candidates, the account,
live quotes, flagged holdings), and the same proposal shape, so sizing, order guards, the
paper account and the Performance page work unchanged:

  BUY   the first candidate in the app's own order (Strong Buys first, then the highest
        Top 50 score) that is not already held and has a live price; limit = that price.
  WAIT  when every candidate is already held, or none has a price.
  SELL  every holding the 52-week labels flag as Sell / Strong Sell, all shares, limit =
        the current price.

It is the baseline the Claude research has to beat on the Performance page: if paying for
research can't do better than these rules, the research isn't worth its cost.
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Set
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
ENGINE = "rules"
LABEL = "Rules (no AI)"


def _pct(v) -> str:
    return f"{float(v) * 100:.0f}%" if v is not None else "N/A"


def propose(cands: List[dict], meaning: dict, acct: dict, quotes: Dict[str, dict], reviews: List[dict],
            now: datetime, open_orders: Optional[Dict[str, Set[str]]] = None) -> dict:
    """open_orders: {"buy": {symbols}, "sell": {symbols}} with an open (unfilled) order, which are
    treated as already bought / already being sold so a second run never doubles them."""
    open_orders = open_orders or {}
    held = {h["symbol"] for h in acct.get("holdings") or []} | set(open_orders.get("buy") or ())
    price_of = lambda s: (quotes.get(s) or {}).get("price")  # noqa: E731
    pick = next((c for c in cands if c["symbol"] not in held and price_of(c["symbol"])), None)
    skipped_held = [c["symbol"] for c in cands if c["symbol"] in held]

    if pick:
        price = round(float(price_of(pick["symbol"])), 2)
        score = pick.get("top50_score")
        decision = {
            "action": "BUY", "ticker": pick["symbol"],
            "summary": (f"Rules: {pick['symbol']} is the highest-ranked Top 50 {pick['rating']} stock not already "
                        f"held ({_pct(pick.get('drawdown'))} below its 52-week high"
                        + (f", Top 50 score {score:.0f}" if score is not None else "") + ")."
                        + (f" Already held or on order, so skipped: {', '.join(skipped_held)}." if skipped_held else "")),
            "what_would_change_it": "Its 52-week label leaving Buy / Strong Buy, or the stock leaving the Top 50.",
        }
        plan = {"entry_low": price, "entry_high": price, "limit_price": price,
                "rationale": "Limit at the current price: the paper order fills when the price is at or below it."}
    else:
        why = ("No Top 50 stock is labelled Strong Buy or Buy." if not cands else
               "Every Strong Buy / Buy stock is already held or on order." if len(skipped_held) == len(cands) else
               "No live price for the candidates not yet held.")
        decision = {"action": "WAIT", "ticker": "", "summary": f"Rules: {why}",
                    "what_would_change_it": "A new Top 50 stock reaching Buy (25% or more below its 52-week high)."}
        plan = {"entry_low": 0.0, "entry_high": 0.0, "limit_price": 0.0, "rationale": ""}

    sells = []
    for r in reviews:
        if r["symbol"] in (open_orders.get("sell") or ()):
            continue  # a sell order is already working
        price = price_of(r["symbol"])
        if price:
            sells.append({"symbol": r["symbol"], "action": "SELL", "trim_fraction": 1.0,
                          "limit_price": round(float(price), 2),
                          "reasoning": f"Rules: labelled {r['label'].replace('_', ' ').title()} ({r.get('reason') or ''})."})

    return {
        "research_timestamp": now.astimezone(ET).strftime("%Y-%m-%d %H:%M ET"),
        "rating_check": meaning.get("assigned_by") or "",
        "decision": decision,
        "comparison": [],
        "thesis": [t for t in [(pick or {}).get("top50_thesis")] if t],
        "valuation": {"horizon": "", "priced_in": "", "scenarios": []},
        "purchase_plan": plan,
        "risks": {"strongest_bear_case": (pick or {}).get("top50_thesis_breaker") or "", "invalidation_triggers": []},
        "monitoring": [],
        "sell_reviews": sells,
        "facts_vs_assumptions": {"verified_facts": [], "estimates": [], "assumptions": []},
        "data_gaps": ["Rules only: no research, scores or valuation. Compare with Claude runs on the Performance tab."],
        "sources": [],
    }
