"""
Trade research: inputs → Claude research → sizing in code → reviewable proposal → optional order.

Inputs gathered in code
  - candidates: Top 50 stocks whose latest 52-week label is Strong Buy or Buy
  - account: settled cash, total value and holdings from Tradier (the account the app
    trades through); live quotes with their timestamps
  - holdings to review: owned stocks whose label is Sell or Strong Sell
  - the investor's horizon, risk tolerance and restrictions (from the tab)

Position sizing is never left to the model:
  budget = settled cash × 10%   (no margin, no unsettled proceeds, no total account value)
  shares = floor(budget / proposed limit price)

Orders are placed only from a proposal, only for its exact ticker, side, whole-share count
and limit price. In live mode only when the person presses the button. In paper mode the daily
automatic run (auto_run, 10:00–15:30 ET) also places its own proposal's paper orders.

Engines: rules (default, $0, rules.py) or claude (research.py, paid). Same proposal shape.

Paper by default (paper.py: a simulated $25,000 cash account for the test period). Real orders
go to Tradier only when TRADE_RESEARCH_MODE=live is set deliberately.
"""
from __future__ import annotations

import logging
import math
import os
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from api.trade_research import paper, research, rules, store

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
BUDGET_SHARE = 0.10
BUY_LABELS = ("strong_buy", "buy")
REVIEW_LABELS = ("sell", "strong_sell")
PROPOSAL_MAX_AGE = timedelta(hours=48)
MAX_PRICE_DRIFT = 0.05     # price moved more than 5% since the proposal → research again
LIMIT_ABOVE_PRICE = 0.03   # a buy limit more than 3% above the current price is flagged

_lock = threading.Lock()
_progress: dict = {"running": False}


def progress() -> dict:
    return dict(_progress)


def max_candidates() -> int:
    """Strongest N Strong Buy / Buy stocks by Top 50 score are researched (default 5): cost control."""
    try:
        return max(1, int(os.environ.get("TRADE_RESEARCH_MAX_CANDIDATES", "") or 5))
    except ValueError:
        return 5


ENGINES = ("rules", "claude")
AUTO_START, AUTO_END = (10, 0), (15, 30)   # ET window for the daily automatic paper run


def engine(requested: Optional[str] = None) -> str:
    """rules ($0, no AI; the default) | claude (research with web search, paid).
    TRADE_RESEARCH_ENGINE sets the default; a run may ask for the other one."""
    e = (requested or os.environ.get("TRADE_RESEARCH_ENGINE", "") or "rules").strip().lower()
    return e if e in ENGINES else "rules"


def auto_enabled() -> bool:
    """The daily automatic run: paper mode only, on unless TRADE_RESEARCH_AUTO=false."""
    return paper.mode() == "paper" and os.environ.get("TRADE_RESEARCH_AUTO", "true").strip().lower() not in {
        "0", "false", "no"}


def max_runs_per_day() -> int:
    try:
        return max(0, int(os.environ.get("TRADE_RESEARCH_MAX_RUNS_PER_DAY", "") or 3))
    except ValueError:
        return 3


# ── broker ───────────────────────────────────────────────────────────────────

def _trading():
    from stock_finder.providers.tradier_provider import TradierTradingProvider
    return TradierTradingProvider()


def _quotes(symbols: List[str]) -> Dict[str, dict]:
    from stock_finder.providers.tradier_provider import TradierMarketProvider
    if not symbols:
        return {}
    raw = TradierMarketProvider().fetch_batch_quotes(symbols)
    out = {}
    for sym, q in raw.items():
        price = q.get("last") or q.get("close") or q.get("prevclose")
        ts = q.get("trade_date")
        out[sym] = {"price": float(price) if price else None, "bid": q.get("bid"), "ask": q.get("ask"),
                    "as_of": (datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat() if ts else None)}
    return out


def broker_mode() -> str:
    """paper (default) | live | sandbox."""
    if paper.mode() == "paper":
        return "paper"
    base = (os.environ.get("TRADIER_TRADING_BASE_URL") or "https://sandbox.tradier.com").lower()
    return "sandbox" if "sandbox" in base else "live"


def account() -> dict:
    """Settled cash, total value and holdings: the paper account, or Tradier in live mode."""
    if paper.mode() == "paper":
        return paper.account()
    p = _trading()
    bal = (p.fetch_balances() or {}).get("balances") or {}
    raw = (p.fetch_positions() or {}).get("positions") or {}
    raw = raw.get("position", []) if isinstance(raw, dict) else raw
    raw = [raw] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    acct_type = bal.get("account_type")
    if acct_type == "cash":
        settled = float((bal.get("cash") or {}).get("cash_available") or 0)
        note = "Tradier cash account: cash_available (settled cash)"
        unsettled = float((bal.get("cash") or {}).get("unsettled_funds") or 0)
    else:
        settled = max(0.0, float(bal.get("total_cash") or 0))
        note = (f"Tradier {acct_type or 'margin'} account: total cash balance. Margin buying power and "
                "unsettled proceeds are not used.")
        unsettled = None
    holdings = []
    syms = [h.get("symbol") for h in raw if h.get("symbol")]
    quotes = _quotes(syms)
    for h in raw:
        sym = h.get("symbol")
        if not sym or len(sym) > 6:  # skip options
            continue
        qty = float(h.get("quantity") or 0)
        price = (quotes.get(sym) or {}).get("price")
        holdings.append({"symbol": sym, "quantity": qty, "cost_basis": float(h.get("cost_basis") or 0),
                         "price": price, "value": round(qty * price, 2) if price else None})
    return {"settled_cash": round(settled, 2), "settled_cash_note": note, "unsettled_funds": unsettled,
            "total_value": float(bal.get("total_equity") or 0) or None, "account_type": acct_type,
            "holdings": holdings, "broker_mode": broker_mode(),
            "as_of": datetime.now(timezone.utc).isoformat()}


# ── candidates ───────────────────────────────────────────────────────────────

def label_rows() -> Tuple[Optional[str], List[dict]]:
    from api.top50 import labels
    lab = labels.latest()
    return lab["label_date"], lab["rows"]


def candidates(limit: Optional[int] = None) -> Tuple[List[dict], dict]:
    """Strong Buy / Buy stocks from the Top 50, with the list's facts, and the rating meaning.
    Only the strongest `limit` (default TRADE_RESEARCH_MAX_CANDIDATES) are returned."""
    from api.top50 import store as top50
    label_date, rows = label_rows()
    run = top50.last_run("ok")
    picks = [r for r in rows if r["label"] in BUY_LABELS and r.get("on_list")]
    evals = top50.evals(run["id"], [r["symbol"] for r in picks]) if run and picks else {}
    out = []
    for r in picks:
        e = evals.get(r["symbol"]) or {}
        m, ai = e.get("metrics") or {}, e.get("ai") or {}
        out.append({
            "symbol": r["symbol"], "name": r.get("name"), "rating": r["label"].replace("_", " ").title(),
            "rating_reason": r["reason"], "theme": r.get("theme"), "tier": r.get("tier"),
            "close": r.get("price"), "high_52w": r.get("high_52w"), "drawdown": r.get("drawdown"),
            "top50_score": ai.get("total") or (e.get("score") or {}).get("total"),
            "top50_thesis": ai.get("thesis"), "top50_thesis_breaker": ai.get("thesis_breaker"),
            "fundamentals": {k: m.get(k) for k in ("rev_cagr", "rev_cagr_5y", "roic_avg", "roe_avg", "op_margin",
                                                   "fcf_margin", "debt_to_equity", "pe", "forward_pe", "peg",
                                                   "ev_ebitda", "market_cap", "latest_fy")},
        })
    meaning = {
        "assigned_by": "This app's own rules, not an analyst. Step 1: the Top 50 list (Yahoo screener + Finnhub "
                       "fundamentals + data filters + a Claude review) chooses quality long-term holdings. Step 2: a "
                       "52-week label from daily prices: Strong Buy = 30–45% below the 52-week high, back above the "
                       "20-day average and EV/EBITDA at or below its theme median; Buy = 25–45% below the high "
                       "without all of those.",
        "label_date": label_date, "top50_list_date": run["run_date"] if run else None,
    }
    # Strong Buys first, then the highest Top 50 score; only the top N go to research
    out.sort(key=lambda c: (c["rating"] != "Strong Buy", -(c["top50_score"] or 0)))
    n = max_candidates() if limit is None else limit
    meaning["candidates_considered"] = (f"{min(len(out), n)} of {len(out)} Strong Buy / Buy stocks: "
                                        "Strong Buys first, then by Top 50 score")
    meaning["candidates_left_out"] = [c["symbol"] for c in out[n:]]
    return out[:n], meaning


# ── message, sizing ──────────────────────────────────────────────────────────

def user_message(params: dict, cands: List[dict], meaning: dict, acct: dict, quotes: Dict[str, dict],
                 reviews: List[dict], now: datetime) -> str:
    import json
    budget = round(acct["settled_cash"] * BUDGET_SHARE, 2)
    lines = [
        f"Research date: {now.astimezone(ET).strftime('%Y-%m-%d %H:%M')} ET.",
        f"What the ratings mean: {json.dumps(meaning)}",
        f"Investment horizon: {params['horizon']}. Risk tolerance: {params['risk']}. "
        f"Restrictions: {params.get('restrictions') or 'none'}.",
        f"Available settled cash: ${acct['settled_cash']:,.2f} ({acct['settled_cash_note']}). "
        f"Investment budget (10%): ${budget:,.2f}. Total portfolio value: "
        + (f"${acct['total_value']:,.2f}." if acct.get("total_value") else "not reported."),
        "Current holdings (symbol, shares, market value): "
        + (json.dumps([[h["symbol"], h["quantity"], h["value"]] for h in acct["holdings"]]) or "none"),
        "Current prices (Tradier, with timestamps): " + json.dumps(quotes),
        f"CANDIDATES ({len(cands)}):",
        *[json.dumps(c, default=str) for c in cands],
    ]
    if reviews:
        lines += ["HOLDINGS TO REVIEW (labelled Sell / Strong Sell by the app):",
                  *[json.dumps(r, default=str) for r in reviews]]
    else:
        lines.append("HOLDINGS TO REVIEW: none. Return an empty sell_reviews list.")
    return "\n".join(lines)


def weighted(scores: dict) -> float:
    return round(sum(max(0.0, min(10.0, float(scores.get(k) or 0))) / 10 * w
                     for k, w in research.WEIGHTS.items()), 1)


def size(proposal: dict, acct: dict, quotes: Dict[str, dict], cands: List[dict],
         reviews: List[dict]) -> dict:
    """Validate Claude's proposal against the facts and compute every number for the order."""
    notes: List[str] = []
    allowed = {c["symbol"] for c in cands}
    d = proposal["decision"]
    ticker = (d.get("ticker") or "").upper().strip()
    if d["action"] == "BUY" and ticker not in allowed:
        notes.append(f"Claude chose {ticker or '(blank)'}, which is not a candidate: treated as WAIT.")
        d["action"], d["ticker"] = "WAIT", ""
    for row in proposal.get("comparison", []):
        row["weighted_score"] = weighted(row.get("scores") or {})

    budget = round(acct["settled_cash"] * BUDGET_SHARE, 2)
    out = {"budget": budget, "settled_cash": acct["settled_cash"], "budget_share": BUDGET_SHARE,
           "formula": "shares = floor(settled cash × 10% ÷ limit price)", "notes": notes, "buy": None, "sells": []}
    if d["action"] == "BUY":
        plan = proposal["purchase_plan"]
        limit = round(float(plan.get("limit_price") or 0), 2)
        price = (quotes.get(ticker) or {}).get("price")
        if limit <= 0:
            notes.append("No valid limit price in the proposal: treated as WAIT.")
            d["action"], d["ticker"] = "WAIT", ""
        else:
            shares = math.floor(budget / limit) if budget > 0 else 0
            cost = round(shares * limit, 2)
            held = next((h for h in acct["holdings"] if h["symbol"] == ticker), None)
            held_value = (held or {}).get("value") or 0
            total = acct.get("total_value")
            buy = {"symbol": ticker, "side": "buy", "limit_price": limit, "shares": shares,
                   "estimated_cost": cost, "unspent": round(budget - cost, 2),
                   "cash_after": round(acct["settled_cash"] - cost, 2), "current_price": price,
                   "price_as_of": (quotes.get(ticker) or {}).get("as_of"),
                   "already_owned_shares": (held or {}).get("quantity", 0),
                   "position_pct_after": round((held_value + cost) / total * 100, 2) if total else None}
            if shares == 0:
                notes.append(f"The 10% budget (${budget:,.2f}) is less than one share at ${limit:,.2f}: no order.")
            if price and limit > price * (1 + LIMIT_ABOVE_PRICE):
                notes.append(f"Limit ${limit:,.2f} is more than {LIMIT_ABOVE_PRICE:.0%} above the current "
                             f"price ${price:,.2f}.")
            if price and limit < price * 0.9:
                notes.append(f"Limit ${limit:,.2f} is more than 10% below the current price ${price:,.2f}; "
                             "it may not fill soon.")
            out["buy"] = buy
    held = {h["symbol"]: h for h in acct["holdings"]}
    review_syms = {r["symbol"] for r in reviews}
    for s in proposal.get("sell_reviews", []):
        sym = (s.get("symbol") or "").upper()
        if sym not in review_syms or sym not in held:
            notes.append(f"Ignored a sell review for {sym or '(blank)'}: not a flagged holding.")
            continue
        qty = held[sym]["quantity"]
        frac = 1.0 if s["action"] == "SELL" else (max(0.0, min(1.0, float(s.get("trim_fraction") or 0)))
                                                  if s["action"] == "TRIM" else 0.0)
        shares = int(math.floor(qty * frac))
        out["sells"].append({"symbol": sym, "action": s["action"], "side": "sell", "shares": shares,
                             "held_shares": qty, "limit_price": round(float(s.get("limit_price") or 0), 2),
                             "current_price": (quotes.get(sym) or {}).get("price"), "reasoning": s.get("reasoning")})
    return out


# ── the run ──────────────────────────────────────────────────────────────────

def start(params: dict) -> dict:
    if _progress.get("running"):
        return {"started": False, "detail": "research is already running"}
    if engine(params.get("engine")) == "claude":  # the free rules engine has no key or limit to check
        reason = research.disabled_reason()
        if reason:
            return {"started": False, "detail": reason}
        today = datetime.now(ET).date().isoformat()
        used = store.runs_on(today)
        if used >= max_runs_per_day():
            return {"started": False,
                    "detail": f"daily limit reached ({used} Claude runs today, TRADE_RESEARCH_MAX_RUNS_PER_DAY)"}
    threading.Thread(target=run, args=(params,), daemon=True, name="trade-research").start()
    return {"started": True}


def run(params: dict, now: Optional[datetime] = None) -> dict:
    if not _lock.acquire(blocking=False):
        return {"status": "busy"}
    now = now or datetime.now(timezone.utc)
    pid = None
    _progress.update(running=True, stage="gathering inputs", turn=0)
    try:
        eng = engine(params.get("engine"))
        params = {"horizon": params.get("horizon") or "3–5 years", "risk": params.get("risk") or "moderate",
                  "restrictions": (params.get("restrictions") or "")[:500], "engine": eng,
                  "source": params.get("source") or "manual"}
        # rules look past the research cap: if the top few are held, the next one is the pick
        cands, meaning = candidates(limit=1000 if eng == "rules" else None)
        acct = account()
        _, rows = label_rows()
        owned = {h["symbol"] for h in acct["holdings"]}
        reviews = [{"symbol": r["symbol"], "label": r["label"], "reason": r["reason"], "close": r.get("price")}
                   for r in rows if r["label"] in REVIEW_LABELS and r["symbol"] in owned]
        quotes = _quotes(sorted({c["symbol"] for c in cands} | {r["symbol"] for r in reviews}))
        inputs = {"params": params, "candidates": cands, "rating_meaning": meaning, "account": acct,
                  "quotes": quotes, "reviews": reviews}
        pid = store.start(now.astimezone(ET).date().isoformat(), inputs)
        _progress.update(proposal_id=pid)
        if not cands and not reviews:
            proposal = {"decision": {"action": "WAIT", "ticker": "", "summary":
                                     "No Top 50 stock is labelled Strong Buy or Buy, and no holding needs review.",
                                     "what_would_change_it": "A Top 50 stock falling 25% or more below its 52-week high."}}
            store.finish(pid, status="ready", proposal=proposal, sizing={"notes": [], "buy": None, "sells": []},
                         usage={"est_cost_usd": 0, "engine": eng,
                                "model": rules.LABEL if eng == "rules" else research.model()})
            return {"status": "ready", "id": pid}
        if eng == "rules":
            _progress.update(stage="applying rules")
            open_orders = {"buy": set(), "sell": set()}
            if paper.mode() == "paper":
                for o in paper.orders(500):
                    if o["status"] == "open":
                        open_orders[o["side"]].add(o["symbol"])
            proposal = research.normalize(rules.propose(cands, meaning, acct, quotes, reviews, now, open_orders))
            usage = {"engine": "rules", "model": rules.LABEL, "web_searches": 0, "est_cost_usd": 0}
        else:
            _progress.update(stage="Claude researching (web search)")
            proposal, usage = research.run(user_message(params, cands, meaning, acct, quotes, reviews, now),
                                           on_turn=lambda t: _progress.update(turn=t))
            usage["engine"] = "claude"
        sizing = size(proposal, acct, quotes, cands, reviews)
        store.finish(pid, status="ready", proposal=proposal, sizing=sizing, usage=usage)
        return {"status": "ready", "id": pid}
    except Exception as exc:
        logger.exception("Trade research failed")
        if pid:
            store.finish(pid, status="failed", error=f"{type(exc).__name__}: {exc}"[:500])
        return {"status": "failed", "id": pid, "error": str(exc)}
    finally:
        _progress.update(running=False, stage="idle")
        _lock.release()


# ── daily automatic paper run ────────────────────────────────────────────────

def auto_due(now: Optional[datetime] = None) -> bool:
    """Paper mode, market open, inside 10:00–15:30 ET, and no automatic run yet today."""
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    if not auto_enabled() or not paper._market_open(now):
        return False
    if not (AUTO_START <= (et.hour, et.minute) < AUTO_END):
        return False
    return not store.ran_today(et.date().isoformat(), source="auto")


def auto_run(now: Optional[datetime] = None) -> dict:
    """Run the default engine and place its paper orders (the buy and any flagged sells).
    Never in live mode: auto_enabled() requires paper mode, and this re-checks it."""
    from api.database import journal_add

    if paper.mode() != "paper":
        return {"status": "skipped", "detail": "not paper mode"}
    out = run({"source": "auto"}, now=now)
    if out.get("status") != "ready":
        journal_add(event_type="research_auto", status="failed", reasons=[str(out.get("error") or out)[:300]])
        return out
    p = store.get(out["id"])
    sizing = p.get("sizing") or {}
    placed, refused = [], []
    orders = ([("buy", sizing["buy"])] if sizing.get("buy") and sizing["buy"]["shares"] > 0 else []) + \
             [("sell", s) for s in sizing.get("sells", []) if s["action"] in ("TRIM", "SELL") and s["shares"] > 0]
    for side, o in orders:
        try:
            order(out["id"], o["symbol"], side, preview=False, duration="day")
            placed.append(f"{side} {o['shares']} {o['symbol']} @ {o['limit_price']}")
        except OrderRefused as exc:
            refused.append(f"{side} {o['symbol']}: {exc}")
    journal_add(event_type="research_auto", status="placed" if placed else "no_order",
                payload={"proposal_id": out["id"], "decision": p.get("decision"), "placed": placed,
                         "refused": refused})
    logger.info("Trade Research auto run %s: %s placed=%s refused=%s", out["id"], p.get("decision"), placed, refused)
    return {"status": "ready", "id": out["id"], "decision": p.get("decision"), "placed": placed, "refused": refused}


# ── orders ───────────────────────────────────────────────────────────────────

class OrderRefused(Exception):
    pass


def _still_active(rec: dict) -> bool:
    """A paper order that expired or was cancelled may be placed again; anything else blocks a repeat."""
    oid = str(rec.get("order_id") or "")
    if rec.get("broker_mode") == "paper" and oid.startswith("paper-"):
        status = next((o["status"] for o in paper.orders(500) if o["id"] == int(oid[6:])), None)
        return status in ("open", "filled", None)
    return True


def order(pid: int, symbol: str, side: str, *, preview: bool, duration: str = "day") -> dict:
    """Preview or place the exact order a proposal describes, after fresh checks."""
    from api.database import journal_add, risk_control_get

    p = store.get(pid)
    if not p or p["status"] != "ready":
        raise OrderRefused("proposal not found or not ready")
    created = datetime.fromisoformat(p["created_at"].rstrip("Z"))
    if datetime.utcnow() - created > PROPOSAL_MAX_AGE:
        raise OrderRefused("this proposal is more than 48 hours old: run the research again")
    sizing = p["sizing"] or {}
    symbol = symbol.upper()
    if side == "buy":
        o = sizing.get("buy")
        if not o or o["symbol"] != symbol or p["decision"] != "BUY":
            raise OrderRefused(f"the proposal does not recommend buying {symbol}")
    else:
        o = next((s for s in sizing.get("sells", []) if s["symbol"] == symbol and s["action"] in ("TRIM", "SELL")),
                 None)
        if not o:
            raise OrderRefused(f"the proposal does not recommend selling {symbol}")
    if o["shares"] < 1 or o["limit_price"] <= 0:
        raise OrderRefused("the proposal has no whole shares or no limit price to order")
    if not preview and any(x.get("symbol") == symbol and x.get("side") == side and not x.get("preview")
                           and _still_active(x) for x in p["orders"]):
        raise OrderRefused("an order for this proposal was already placed")
    ks = risk_control_get("kill_switch")
    if ks["enabled"]:
        raise OrderRefused(f"kill switch is on: {ks.get('reason') or 'manual halt'}")

    # fresh facts
    price = (_quotes([symbol]).get(symbol) or {}).get("price")
    if price and o.get("current_price") and abs(price / o["current_price"] - 1) > MAX_PRICE_DRIFT:
        raise OrderRefused(f"the price moved more than {MAX_PRICE_DRIFT:.0%} since the research "
                           f"({o['current_price']:.2f} → {price:.2f}): run the research again")
    acct = account()
    if side == "buy" and o["estimated_cost"] > acct["settled_cash"]:
        raise OrderRefused(f"settled cash is now ${acct['settled_cash']:,.2f}, less than the order's "
                           f"${o['estimated_cost']:,.2f}")
    if side == "sell":
        held = next((h for h in acct["holdings"] if h["symbol"] == symbol), None)
        if not held or held["quantity"] < o["shares"]:
            raise OrderRefused(f"you hold fewer than {o['shares']} shares of {symbol}")

    if paper.mode() == "paper":
        try:
            response = (paper.preview(symbol, side, int(o["shares"]), o["limit_price"]) if preview else
                        paper.place(symbol, side, int(o["shares"]), o["limit_price"], duration, pid))
        except ValueError as exc:
            raise OrderRefused(str(exc))
    else:
        provider = _trading()
        response = provider.place_equity_limit_order(symbol=symbol, side=side, quantity=int(o["shares"]),
                                                     price=Decimal(str(o["limit_price"])), duration=duration,
                                                     preview=preview, tag=f"research-{pid}")
    order_id = ((response or {}).get("order") or {}).get("id")
    record = {"symbol": symbol, "side": side, "shares": o["shares"], "limit_price": o["limit_price"],
              "duration": duration, "preview": preview, "order_id": order_id, "broker_mode": broker_mode(),
              "at": datetime.now(timezone.utc).isoformat(), "tradier": response}
    journal_add(event_type="research_preview" if preview else "research_order", status="accepted", symbol=symbol,
                side=side, quantity=o["shares"], price=o["limit_price"], order_id=order_id,
                payload={"proposal_id": pid, "duration": duration}, response=response)
    if not preview:
        store.add_order(pid, record)
    return record
