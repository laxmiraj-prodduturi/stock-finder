"""
Paper-trading results for AutoPilot's Daily Picks strategy, in R.

R = a trade's realized P&L divided by the dollars it risked (plan stop
distance × shares). It makes trades of different sizes comparable, and it is
the unit the backtests in research/ report.

The report joins two journal events:
  pick_candidate (status "entered", order_id = entry order) → the plan and risk
  auto_exit_filled (payload.entry_order_id)                 → the realized P&L

It answers: how many trades, how they did (weekly and overall), how much the
filters blocked, and whether the go-live bar is met yet.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

_ET = ZoneInfo("America/New_York")

# Go-live bar (see the paper-trading plan)
MIN_TRADES = 100
MIN_TRADING_DAYS = 30
COST_HAIRCUT_R = 0.05        # paper fills ignore slippage and partial fills
TARGET_AVG_R = 0.10          # average R per trade after the haircut

# Skip reasons → stable categories (reason text carries prices and symbols)
_SKIP_CATEGORIES = [
    ("short setups are off", "shorts off"),
    ("short-sale restriction", "short-sale restriction likely"),
    ("market stand-down", "market stand-down (VIX)"),
    ("position(s) in", "sector limit"),
    ("no penny stocks", "below price floor"),
    ("no-chase", "price ran past the entry limit"),
    ("through the plan stop", "already through the stop"),
    ("spread", "spread too wide"),
    ("breached max loss", "daily loss limit"),
    ("loss cooldown", "loss cooldown"),
    ("already holding", "already holding"),
    ("entry already pending", "entry already pending"),
    ("no live bid/ask", "no live quote"),
    ("broker state unavailable", "broker unavailable"),
    ("order placement failed", "order placement failed"),
]


def skip_category(reason: str) -> str:
    text = (reason or "").lower()
    for needle, label in _SKIP_CATEGORIES:
        if needle in text:
            return label
    # Unknown (e.g. risk-check text): drop numbers so repeats group together
    return re.sub(r"[-+]?\$?\d[\d.,]*", "#", reason or "other").strip()[:80] or "other"


def _et(iso: Optional[str]) -> Optional[datetime]:
    if not iso:
        return None
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:          # journal timestamps are naive UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_ET)


def _float(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _stats(rs: List[float], pnls: List[float]) -> dict:
    n = len(rs)
    if not n:
        return {"trades": 0}
    avg = sum(rs) / n
    std = math.sqrt(sum((r - avg) ** 2 for r in rs) / (n - 1)) if n > 1 else None
    peak = cum = dd = 0.0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    return {
        "trades": n,
        "wins": sum(1 for r in rs if r > 0),
        "win_rate": round(sum(1 for r in rs if r > 0) / n, 3),
        "avg_r": round(avg, 3),
        "avg_r_after_costs": round(avg - COST_HAIRCUT_R, 3),
        # ± one standard error of the average: the "luck" band around avg_r
        "avg_r_stderr": round(std / math.sqrt(n), 3) if std is not None else None,
        "total_r": round(sum(rs), 2),
        "total_pnl": round(sum(pnls), 2),
        "max_drawdown_r": round(dd, 2),
        "best_r": round(max(rs), 2),
        "worst_r": round(min(rs), 2),
    }


def _match_entry(cands: List[dict], exit_ev: dict) -> Optional[dict]:
    """The entry an exit closed: same symbol, the latest one logged before the exit."""
    sym = str(exit_ev.get("symbol") or "").upper()
    exit_at = _et(exit_ev.get("created_at"))
    best = None
    for c in cands:
        if str(c.get("symbol") or "").upper() != sym:
            continue
        at = _et(c.get("created_at"))
        if exit_at and at and at > exit_at:
            continue
        if best is None or (at and _et(best.get("created_at")) and at > _et(best.get("created_at"))):
            best = c
    return best


def compute(candidates: List[dict], exits: List[dict], now: datetime) -> dict:
    """Pure function over journal rows (see module docstring)."""
    # Paper order IDs repeated across sessions before 2026-11-17 (PAPER-000001 every day), so
    # an ID alone can point at another day's plan: keep every entry and match on symbol + time.
    entered: Dict[str, List[dict]] = defaultdict(list)
    skips: Counter = Counter()
    days, non_alpaca_days = set(), set()
    for ev in candidates:
        payload = ev.get("payload") or {}
        if payload.get("paper_mode") is False:
            continue  # live trades are not part of the paper record
        day = _et(ev.get("created_at"))
        if day:
            days.add(day.date())
            if payload.get("universe") not in (None, "alpaca"):
                non_alpaca_days.add(day.date())
        if ev.get("status") == "entered" and ev.get("order_id"):
            entered[str(ev["order_id"])].append(ev)
        elif ev.get("status") in ("skipped", "failed"):
            for reason in (ev.get("reasons") or ["unknown"])[:1]:
                skips[skip_category(reason)] += 1

    trades = []
    for ev in exits:
        payload = ev.get("payload") or {}
        cand = _match_entry(entered.get(str(payload.get("entry_order_id") or ""), []), ev)
        if cand is None:
            continue  # not a Daily Picks paper trade (e.g. the scalp strategy)
        pnl = _float(payload.get("realized_pnl"))
        qty = _float(ev.get("quantity"))
        stop_loss = _float(((cand.get("payload") or {}).get("plan") or {}).get("stop_loss"))
        if pnl is None or not qty or not stop_loss:
            continue
        exited_at = _et(ev.get("created_at"))
        trades.append({
            "symbol": ev.get("symbol"),
            "exited_at": exited_at.isoformat(timespec="minutes") if exited_at else None,
            "week": exited_at.date() - timedelta(days=exited_at.weekday()) if exited_at else None,
            "reason": payload.get("reason") or "unknown",
            "pnl": pnl,
            "r": pnl / (stop_loss * qty),
            "setup": ((cand.get("payload") or {}).get("setup") or {}).get("setup"),
        })
    trades.sort(key=lambda t: t["exited_at"] or "")
    closed_ids = {str((e.get("payload") or {}).get("entry_order_id") or "") for e in exits}

    weekly = []
    by_week: Dict = defaultdict(list)
    for t in trades:
        by_week[t["week"]].append(t)
    for week in sorted(w for w in by_week if w):
        ts = by_week[week]
        weekly.append({"week_of": week.isoformat(), **_stats([t["r"] for t in ts], [t["pnl"] for t in ts])})

    def grouped(key):
        out = {}
        groups: Dict = defaultdict(list)
        for t in trades:
            groups[t[key] or "unknown"].append(t)
        for k, ts in sorted(groups.items()):
            s = _stats([t["r"] for t in ts], [t["pnl"] for t in ts])
            out[k] = {"trades": s["trades"], "avg_r": s["avg_r"], "win_rate": s["win_rate"]}
        return out

    overall = _stats([t["r"] for t in trades], [t["pnl"] for t in trades])
    n, trading_days = overall["trades"], len(days)
    if n < MIN_TRADES or trading_days < MIN_TRADING_DAYS:
        verdict = "collecting"
        detail = (f"{n}/{MIN_TRADES} trades and {trading_days}/{MIN_TRADING_DAYS} trading days so far. "
                  "Too early to judge: keep paper trading.")
    elif overall["avg_r_after_costs"] >= TARGET_AVG_R:
        verdict = "meets_bar"
        detail = (f"Average {overall['avg_r_after_costs']:+.2f}R per trade after a {COST_HAIRCUT_R}R cost "
                  f"haircut meets the +{TARGET_AVG_R}R bar. Check the drawdown, then consider small live size.")
    else:
        verdict = "below_bar"
        detail = (f"Average {overall['avg_r_after_costs']:+.2f}R per trade after costs is below the "
                  f"+{TARGET_AVG_R}R bar. Don't go live with this strategy as is.")

    return {
        "generated_at": now.astimezone(_ET).isoformat(timespec="seconds"),
        "verdict": verdict,
        "verdict_detail": detail,
        "bar": {"min_trades": MIN_TRADES, "min_trading_days": MIN_TRADING_DAYS,
                "cost_haircut_r": COST_HAIRCUT_R, "target_avg_r": TARGET_AVG_R},
        "overall": overall,
        "trading_days": trading_days,
        "non_alpaca_days": sorted(d.isoformat() for d in non_alpaca_days),
        "entries_without_exit": len([oid for oid in entered if oid not in closed_ids]),  # still open, or never filled
        "weekly": weekly,
        "by_exit_reason": grouped("reason"),
        "by_setup": grouped("setup"),
        "skips": dict(skips.most_common()),
        "recent_trades": [{**{k: v for k, v in t.items() if k != "week"}, "r": round(t["r"], 2)}
                          for t in trades[-20:]][::-1],
    }


def build(weeks: int = 12, now: Optional[datetime] = None) -> dict:
    from api.database import journal_events_of_types

    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(weeks=weeks)).astimezone(timezone.utc).replace(tzinfo=None)
    candidates = journal_events_of_types("pick_candidate", since)
    exits = journal_events_of_types("auto_exit_filled", since)
    report = compute(candidates, exits, now)
    report["weeks"] = weeks
    return report
