"""Paper report: R per trade, weekly roll-up, skip categories, go-live verdict."""
from datetime import datetime, timedelta, timezone

import pytest

from api import paper_report as pr

NOW = datetime(2026, 11, 13, 21, 0, tzinfo=timezone.utc)


def cand(oid, day, status="entered", stop_loss=0.25, reasons=None, universe="alpaca", paper=True):
    return {"event_type": "pick_candidate", "status": status, "order_id": oid, "symbol": "ACME",
            "reasons": reasons or [], "created_at": day.replace(tzinfo=None).isoformat(),
            "payload": {"paper_mode": paper, "universe": universe,
                        "plan": {"stop_loss": stop_loss}, "setup": {"setup": "orb_breakout"}}}


def exit_(oid, day, pnl, qty=200, reason="target"):
    return {"event_type": "auto_exit_filled", "status": "filled", "symbol": "ACME", "quantity": str(qty),
            "created_at": (day + timedelta(hours=2)).replace(tzinfo=None).isoformat(),
            "payload": {"entry_order_id": oid, "reason": reason, "realized_pnl": str(pnl)}}


def test_r_is_pnl_over_planned_risk():
    d = datetime(2026, 11, 11, 15, 0, tzinfo=timezone.utc)
    r = pr.compute([cand("o1", d), cand("o2", d)], [exit_("o1", d, 100.0), exit_("o2", d, -50.0, reason="stop")], NOW)
    o = r["overall"]                 # risk = 0.25 × 200 = $50
    assert o["trades"] == 2 and o["avg_r"] == 0.5 and o["avg_r_after_costs"] == 0.45
    assert o["total_pnl"] == 50.0 and o["win_rate"] == 0.5 and o["max_drawdown_r"] == -1.0
    assert r["by_exit_reason"]["stop"]["avg_r"] == -1.0
    assert r["weekly"][0]["week_of"] == "2026-11-09"


def test_skips_group_by_category_and_scalp_or_live_trades_are_ignored():
    d = datetime(2026, 11, 11, 15, 0, tzinfo=timezone.utc)
    cands = [
        cand(None, d, "skipped", reasons=["price 10.55 ran past the no-chase limit 10.50"]),
        cand(None, d, "skipped", reasons=["price 11.02 ran past the no-chase limit 10.90"]),
        cand(None, d, "skipped", reasons=["already 2 position(s) in Technology (AAA, BBB)"]),
        cand("live1", d, paper=False),
    ]
    exits = [exit_("scalp9", d, 30.0), exit_("live1", d, 80.0)]
    r = pr.compute(cands, exits, NOW)
    assert r["skips"] == {"price ran past the entry limit": 2, "sector limit": 1}
    assert r["overall"]["trades"] == 0


def test_verdict_needs_100_trades_and_30_days():
    start = datetime(2026, 9, 1, 15, 0, tzinfo=timezone.utc)
    cands, exits = [], []
    for i in range(120):
        d = start + timedelta(days=i // 3)        # 40 distinct days
        cands.append(cand(f"o{i}", d))
        exits.append(exit_(f"o{i}", d, 50.0 if i % 2 else -25.0))   # +1R / -0.5R
    r = pr.compute(cands, exits, NOW)
    assert r["trading_days"] == 40 and r["verdict"] == "meets_bar"   # avg +0.25R, 0.20 after costs
    assert pr.compute(cands[:50], exits[:50], NOW)["verdict"] == "collecting"
    losing = [exit_(f"o{i}", start + timedelta(days=i // 3), -10.0) for i in range(120)]
    assert pr.compute(cands, losing, NOW)["verdict"] == "below_bar"


def test_non_alpaca_days_are_listed():
    d = datetime(2026, 11, 11, 15, 0, tzinfo=timezone.utc)
    r = pr.compute([cand(None, d, "skipped", reasons=["spread 0.05 too wide"], universe="watchlist")], [], NOW)
    assert r["non_alpaca_days"] == ["2026-11-11"] and r["skips"] == {"spread too wide": 1}


def test_repeated_order_ids_match_their_own_day_and_symbol():
    # Before 2026-11-17 paper IDs restarted at PAPER-000001 each session: the same ID was
    # used on different days (and by entries that failed to record). Each exit must use the
    # plan of its own entry, not the last one logged under that ID.
    d1 = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)
    d2 = datetime(2026, 11, 17, 15, 0, tzinfo=timezone.utc)
    crwv = {**cand("PAPER-000004", d1, stop_loss=1.44), "symbol": "CRWV"}
    snap = {**cand("PAPER-000004", d2, stop_loss=0.09), "symbol": "SNAP"}  # later, other stock, same ID
    ex = {**exit_("PAPER-000004", d1, -48.96, qty=34, reason="stop"), "symbol": "CRWV"}
    r = pr.compute([crwv, snap], [ex], NOW)
    assert r["overall"]["trades"] == 1 and r["recent_trades"][0]["r"] == -1.0
