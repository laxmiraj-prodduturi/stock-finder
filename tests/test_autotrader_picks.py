"""AutoPilot 'daily_picks' strategy: order-time re-check, fixed exits, journaling, paper guard."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

import api.autotrader as at
from api.autotrader import AutoTrader


class Broker:
    def __init__(self):
        self.limit_orders, self.market_orders, self.oco_orders = [], [], []
        self.orders = {}

    def place_equity_limit_order(self, *, symbol, side, quantity, price, duration, preview, tag):
        oid = f"o{len(self.limit_orders) + 1}"
        self.limit_orders.append((symbol, side, quantity, price))
        self.orders[oid] = {"id": oid, "status": "open", "avg_fill_price": None}
        return {"order": {"id": oid}}

    def place_market_order(self, *, symbol, side, quantity, tag=None):
        self.market_orders.append((symbol, side, quantity))
        return {"order": {"id": "m1"}}

    def place_oco_exit(self, *, symbol, side, quantity, profit_price, stop_price,
                       duration="day", tag=None):
        self.oco_orders.append((symbol, side, quantity, profit_price, stop_price, tag))
        oid = f"x{len(self.oco_orders)}"
        self.orders[oid] = {"id": oid, "status": "open", "tag": tag, "type": "limit"}
        return {"order": {"id": oid}}

    def fetch_orders(self):
        return {"orders": {"order": list(self.orders.values())}} if self.orders else {"orders": "null"}

    def fetch_balances(self):
        return {"balances": {"close_pl": 0}}

    def fetch_positions(self):
        return {"positions": "null"}

    def cancel_order(self, oid):
        if oid in self.orders:
            self.orders[oid]["status"] = "canceled"
        return {}


class Market:
    def __init__(self, bid=10.39, ask=10.40, last=10.40):
        self.q = {"bid": bid, "ask": ask, "last": last}

    def fetch_premarket_snapshot(self, symbol):
        return dict(self.q)


def pick(symbol="ACME", direction="long", price=10.40, atr=1.0, state="setup_detected"):
    sgn = 1 if direction == "long" else -1
    return {
        "symbol": symbol, "atr": atr, "rvol": 2.5, "avg_volume": 5e6,
        "setup": {"state": state, "setup": "orb_breakout", "trigger": 10.2, "direction": direction},
        "plan": {"setup_state": state, "direction": direction, "entry_price": price,
                 "max_entry": round(price + sgn * 0.1 * atr, 2) if state == "setup_detected" else None,
                 "stop_price": round(price - sgn * 0.25 * atr, 2), "target_price": round(price + sgn * 0.5 * atr, 2),
                 "stop_loss": 0.25 * atr, "target_gain": 0.5 * atr, "quantity": 200, "entry_type": "limit"},
    }


SECTORS: dict = {}
REGIME = SimpleNamespace(stand_down=False, vix=15.0)


@pytest.fixture
def env(monkeypatch):
    journal = []
    monkeypatch.setattr(at, "journal_add", lambda **kw: journal.append(kw))
    monkeypatch.setattr(at, "auto_position_create", lambda **kw: None)
    monkeypatch.setattr(at, "auto_position_list", lambda status=None: [])
    monkeypatch.setattr(at, "auto_position_set_fill", lambda *a, **k: None)
    monkeypatch.setattr(at, "auto_position_close", lambda *a, **k: None)
    monkeypatch.setattr(at, "auto_position_update_execution", lambda *a, **k: None)
    monkeypatch.setattr(at, "validate_order", lambda **kw: {"allowed": True, "reasons": []})
    # No network in tests: sector lookups and the VIX gate are stubbed
    monkeypatch.setattr(at, "_fetch_symbol_meta", lambda sym: {"sector": SECTORS.get(sym)})
    monkeypatch.setattr(at.MarketRegime, "get_regime", lambda self: REGIME)
    monkeypatch.delenv("AUTOPILOT_PICKS_ALLOW_SHORTS", raising=False)
    monkeypatch.delenv("AUTOPILOT_PICKS_MAX_PER_SECTOR", raising=False)
    SECTORS.clear()
    REGIME.stand_down, REGIME.vix = False, 15.0
    return journal


def trader(snapshot, market=None, broker=None):
    return AutoTrader(scanner=None, market_provider=market or Market(), trading_provider=broker or Broker(),
                      symbols=["DAILY_PICKS"], paper_mode=True, strategy="daily_picks",
                      picks_snapshot=lambda: snapshot, last_entry_time=time(23, 59))


def snap(*picks, phase="open"):
    return {"snapshot_at": "2026-11-11T11:00:00-05:00", "phase": phase, "setups": list(picks),
            "watchlist": [], "universe": {"source": "alpaca"}, "warnings": []}


def test_enters_detected_setup_with_plan_size(env):
    b = Broker()
    t = trader(snap(pick()), broker=b)
    t._picks_cycle()
    assert b.limit_orders == [("ACME", "buy", 200, Decimal("10.4"))]
    entry = next(iter(t._pending_entries.values()))
    assert entry["exit_plan"] == {"stop_d": Decimal("0.25"), "target_d": Decimal("0.5")}
    cand = [j for j in env if j["event_type"] == "pick_candidate"]
    assert cand and cand[0]["status"] == "entered" and cand[0]["payload"]["setup"]["setup"] == "orb_breakout"


def test_refuses_to_chase_past_the_plan_limit(env):
    b = Broker()
    t = trader(snap(pick()), market=Market(bid=10.55, ask=10.56), broker=b)  # max_entry is 10.50
    t._picks_cycle()
    assert b.limit_orders == []
    assert "no-chase" in t._last_picks["decisions"][0]["reasons"][0]


def test_refuses_when_already_through_the_stop(env):
    b = Broker()
    t = trader(snap(pick()), market=Market(bid=10.10, ask=10.11), broker=b)  # stop is 10.15
    t._picks_cycle()
    assert b.limit_orders == [] and "through the plan stop" in t._last_picks["decisions"][0]["reasons"][0]


def test_refuses_wide_spread(env):
    b = Broker()
    t = trader(snap(pick()), market=Market(bid=10.30, ask=10.40), broker=b)
    t._picks_cycle()
    assert b.limit_orders == [] and "spread" in t._last_picks["decisions"][0]["reasons"][0]


def test_ignores_non_detected_states_and_closed_market(env):
    b = Broker()
    t = trader(snap(pick(state="forming")), broker=b)
    t._picks_cycle()
    t2 = trader(snap(pick(), phase="premarket"), broker=b)
    t2._picks_cycle()
    assert b.limit_orders == []


def test_each_setup_is_journaled_once(env):
    b = Broker()
    t = trader(snap(pick()), market=Market(bid=10.55, ask=10.56), broker=b)
    t._picks_cycle()
    t._picks_cycle()
    assert len([j for j in env if j["event_type"] == "pick_candidate"]) == 1


def test_fill_gets_broker_oco_stop_and_target_and_reconciles_actual_fill(env):
    b, m = Broker(), Market()
    t = trader(snap(pick()), market=m, broker=b)
    t._picks_cycle()
    oid = next(iter(t._pending_entries))
    b.orders[oid].update(status="filled", avg_fill_price="10.42")
    t._check_fills_and_place_exits()
    ts = t._trailing_stops["ACME"]
    assert ts["trail"] is None
    assert ts["stop_level"] == Decimal("10.17") and ts["target"] == Decimal("10.92")

    assert b.oco_orders[0][:5] == (
        "ACME", "sell", 200, Decimal("10.92"), Decimal("10.17")
    )
    exit_order = b.orders["x1"]
    exit_order.update(status="filled", avg_fill_price="10.93", exec_quantity=200)
    t._reconcile_exits()
    assert "ACME" not in t._trailing_stops
    exits = [j for j in env if j["event_type"] == "auto_exit_filled"]
    assert exits[-1]["payload"]["reason"] == "target"


def test_no_new_entries_after_last_entry_time(env):
    b = Broker()
    t = trader(snap(pick()), broker=b)
    t._last_entry_time = time(0, 0)
    t._picks_cycle()
    assert b.limit_orders == []


def test_daily_picks_strategy_needs_a_snapshot_function():
    with pytest.raises(ValueError):
        AutoTrader(scanner=None, market_provider=Market(), trading_provider=Broker(), symbols=["X"],
                   strategy="daily_picks")


def test_live_daily_picks_is_blocked_by_default(monkeypatch):
    from fastapi.testclient import TestClient
    import api.main as m
    monkeypatch.delenv("AUTOPILOT_PICKS_ALLOW_LIVE", raising=False)
    monkeypatch.setattr(m, "_autotrader", None)
    r = TestClient(m.app).post("/auto/session/start", json={"strategy": "daily_picks", "paper_mode": False})
    assert r.status_code == 403 and "paper-only" in r.json()["detail"]


def test_partial_fill_cancels_remainder_then_protects_only_executed_quantity(env):
    b = Broker()
    t = trader(snap(pick()), broker=b)
    t._picks_cycle()
    oid = next(iter(t._pending_entries))
    b.orders[oid].update(
        status="partially_filled", avg_fill_price="10.41",
        exec_quantity=30, remaining_quantity=170,
    )

    t._check_fills_and_place_exits()  # requests cancellation
    assert oid in t._pending_entries
    t._check_fills_and_place_exits()  # observes canceled-with-fill and protects it

    assert oid not in t._pending_entries
    assert b.oco_orders[0][2] == 30
    assert t._trailing_stops["ACME"]["quantity"] == 30


def test_failed_exit_submission_keeps_position_tracked_and_halts_entries(env):
    class FailingExitBroker(Broker):
        def place_market_order(self, **kwargs):
            raise RuntimeError("broker unavailable")

    b = FailingExitBroker()
    t = trader(snap(), broker=b)
    ts = {
        "entry_price": Decimal("10"), "watermark": Decimal("10"),
        "stop_level": Decimal("9.50"), "initial_stop": Decimal("9.50"),
        "side": "buy", "quantity": 20, "entry_order_id": "entry-1",
        "trail": Decimal("0.40"), "target": None,
    }
    t._trailing_stops["ACME"] = ts

    t._exit_trailing_stop("ACME", ts, Decimal("9.49"))

    assert "ACME" in t._trailing_stops
    assert t._execution_halted is True


def test_exit_is_not_closed_until_broker_reports_fill(env):
    b = Broker()
    t = trader(snap(), broker=b)
    ts = {
        "entry_price": Decimal("10"), "watermark": Decimal("10"),
        "stop_level": Decimal("9.50"), "initial_stop": Decimal("9.50"),
        "side": "buy", "quantity": 20, "entry_order_id": "entry-1",
        "trail": Decimal("0.40"), "target": None,
    }
    t._trailing_stops["ACME"] = ts

    t._exit_trailing_stop("ACME", ts, Decimal("9.49"))
    assert "ACME" in t._trailing_stops
    assert t._pending_exits

    b.orders["m1"] = {
        "id": "m1", "status": "filled", "avg_fill_price": "9.47",
        "exec_quantity": 20, "type": "market",
    }
    t._reconcile_exits()
    assert "ACME" not in t._trailing_stops
    assert not t._pending_exits


def test_restart_preserves_daily_pick_stop_and_target_distances(env, monkeypatch):
    row = {
        "entry_order_id": "o1", "symbol": "ACME", "side": "buy", "quantity": 200,
        "fill_price": None, "stop_price": "10.15", "profit_target": "10.90",
        "strategy": "daily_picks", "status": "pending_fill",
    }
    monkeypatch.setattr(
        at, "auto_position_list",
        lambda status=None: [row] if status == "pending_fill" else [],
    )
    b = Broker()
    b.orders["o1"] = {
        "id": "o1", "status": "filled", "price": "10.40",
        "avg_fill_price": "10.50", "exec_quantity": 200,
    }
    t = trader(snap(), broker=b)

    t._reconcile_pending()
    t._check_fills_and_place_exits()

    assert b.oco_orders[0][3] == Decimal("11.00")
    assert b.oco_orders[0][4] == Decimal("10.25")


def _unprotected(entry="e1"):
    return {
        "entry_price": Decimal("10"), "watermark": Decimal("10"),
        "stop_level": Decimal("9.50"), "initial_stop": Decimal("9.50"),
        "side": "buy", "quantity": 20, "entry_order_id": entry,
        "trail": None, "target": None, "broker_protected": False,
    }


class TimeoutExitBroker(Broker):
    """place_market_order raises, but the order may or may not have reached the broker."""
    def __init__(self, accepted=False):
        super().__init__()
        self.accepted, self.attempts = accepted, []

    def place_market_order(self, *, symbol, side, quantity, tag=None):
        self.attempts.append(tag)
        if self.accepted:
            self.orders[f"m{len(self.attempts)}"] = {
                "id": f"m{len(self.attempts)}", "status": "open", "tag": tag, "type": "market",
            }
        raise TimeoutError("read timeout")


def test_uncertain_exit_is_never_resent_by_the_stop_check(env):
    b = TimeoutExitBroker()
    t = trader(snap(), market=Market(bid=9.40, ask=9.41, last=9.40), broker=b)
    t._trailing_stops["ACME"] = _unprotected()
    for _ in range(3):
        t._update_trailing_stops()
    assert len(b.attempts) == 1
    assert t._trailing_stops["ACME"]["exit_uncertain"] and t._execution_halted


def test_uncertain_exit_found_at_broker_is_tracked_not_resent(env):
    b = TimeoutExitBroker(accepted=True)
    t = trader(snap(), market=Market(bid=9.40, ask=9.41, last=9.40), broker=b)
    t._trailing_stops["ACME"] = _unprotected()
    t._update_trailing_stops()
    t._reconcile_exits()
    assert len(b.attempts) == 1
    assert "m1" in t._pending_exits and t._trailing_stops["ACME"]["exit_submitted"]
    b.orders["m1"].update(status="filled", avg_fill_price="9.39", exec_quantity=20)
    t._reconcile_exits()
    assert "ACME" not in t._trailing_stops and not t._pending_exits


def test_uncertain_exit_missing_after_grace_is_retried_with_new_tag_then_gives_up(env):
    b = TimeoutExitBroker()
    t = trader(snap(), market=Market(bid=9.40, ask=9.41, last=9.40), broker=b)
    t._trailing_stops["ACME"] = _unprotected()
    t._update_trailing_stops()
    for _ in range(5):
        t._reconcile_exits()  # within the grace period: no retry
    assert len(b.attempts) == 1
    for _ in range(5):
        t._trailing_stops["ACME"]["exit_attempted_at"] -= timedelta(seconds=at.UNCERTAIN_EXIT_GRACE_SECONDS)
        t._reconcile_exits()
    assert len(b.attempts) == at.MAX_EXIT_ATTEMPTS
    assert len(set(b.attempts)) == at.MAX_EXIT_ATTEMPTS  # each attempt is findable by its own tag
    assert t._trailing_stops["ACME"]["exit_gave_up"]


def test_flatten_skips_uncertain_exit_and_marks_its_own_failure_uncertain(env, monkeypatch):
    b = TimeoutExitBroker()
    b.fetch_positions = lambda: {"positions": {"position": [{"symbol": "ACME", "quantity": 20}]}}
    t = trader(snap(), broker=b)
    t._trailing_stops["ACME"] = _unprotected()
    assert t._flatten_all_sync("eod_flat") is False
    assert len(b.attempts) == 1 and t._trailing_stops["ACME"]["exit_uncertain"]
    assert t._flatten_all_sync("eod_flat") is False
    assert len(b.attempts) == 1  # the retry waits for the tag lookup


def test_exit_without_fill_price_stays_tracked(env):
    b = Broker()
    t = trader(snap(), broker=b)
    t._trailing_stops["ACME"] = _unprotected()
    t._exit_trailing_stop("ACME", t._trailing_stops["ACME"], Decimal("9.49"))
    b.orders["m1"] = {"id": "m1", "status": "canceled", "exec_quantity": 20, "type": "market"}
    t._reconcile_exits()
    assert "m1" in t._pending_exits and "ACME" in t._trailing_stops and t._execution_halted


def test_attention_rows_restore_hands_off_and_resolve_clears_halt(env, monkeypatch):
    rows = {"attention": [{
        "entry_order_id": "e9", "symbol": "ACME", "side": "buy", "quantity": 20,
        "filled_quantity": 20, "exited_quantity": 0, "fill_price": "10", "stop_price": "9.5",
    }]}
    monkeypatch.setattr(at, "auto_position_list", lambda status=None: rows.get(status, []))
    b = Broker()
    t = trader(snap(), market=Market(bid=9.0, ask=9.01, last=9.0), broker=b)
    t._restore_attention_positions()
    t._update_trailing_stops()  # price is far through the stop
    assert b.market_orders == [] and t._execution_halted
    assert t._day_pnl() == Decimal("-20.0")

    rows["attention"] = []  # the endpoint closes the DB row first
    assert t.resolve_attention("e9")["execution_halted"] is False
    assert "ACME" not in t._trailing_stops


def test_resolve_endpoint_requires_confirm_and_closes_row(monkeypatch):
    from fastapi.testclient import TestClient
    import api.main as m
    closed = []
    monkeypatch.setattr(m, "_autotrader", None)
    monkeypatch.setattr(m, "auto_position_list", lambda status=None: [{"entry_order_id": "e9", "symbol": "ACME"}])
    monkeypatch.setattr(m, "auto_position_close", lambda oid, reason: closed.append((oid, reason)))
    monkeypatch.setattr(m, "journal_add", lambda **kw: None)
    c = TestClient(m.app)
    assert c.post("/auto/positions/e9/resolve", json={}).status_code == 400
    assert c.post("/auto/positions/nope/resolve", json={"confirm": True}).status_code == 404
    r = c.post("/auto/positions/e9/resolve", json={"confirm": True})
    assert r.status_code == 200 and closed == [("e9", "manual_resolved")]


# ── Safeguards ───────────────────────────────────────────────────────────────

def short_pick(gap=-4.0):
    p = pick(direction="short", price=10.40)
    p["gap_pct"] = gap
    return p


def test_short_setups_are_off_by_default(env):
    b = Broker()
    t = trader(snap(short_pick()), broker=b)
    t._picks_cycle()
    assert b.limit_orders == []
    assert "short setups are off" in t._last_picks["decisions"][0]["reasons"][0]
    cand = [j for j in env if j["event_type"] == "pick_candidate"][0]
    assert cand["status"] == "skipped" and "short setups are off" in cand["reasons"][0]


def test_shorts_when_enabled_skip_likely_ssr(env, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_PICKS_ALLOW_SHORTS", "true")
    b = Broker()
    t = trader(snap(short_pick(gap=-12.0)), market=Market(bid=10.40, ask=10.41), broker=b)
    t._picks_cycle()
    assert b.limit_orders == [] and "short-sale restriction" in t._last_picks["decisions"][0]["reasons"][0]
    t2 = trader(snap(short_pick(gap=-4.0)), market=Market(bid=10.40, ask=10.41), broker=b)
    t2._picks_cycle()
    assert b.limit_orders and b.limit_orders[0][1] == "sell_short"


def test_market_stand_down_blocks_entries(env):
    REGIME.stand_down, REGIME.vix = True, 38.0
    b = Broker()
    t = trader(snap(pick()), broker=b)
    t._picks_cycle()
    assert b.limit_orders == [] and "stand-down (VIX 38.0)" in t._last_picks["decisions"][0]["reasons"][0]


def test_regime_outage_does_not_block(env, monkeypatch):
    def boom(self):
        raise RuntimeError("vix down")
    monkeypatch.setattr(at.MarketRegime, "get_regime", boom)
    b = Broker()
    trader(snap(pick()), broker=b)._picks_cycle()
    assert len(b.limit_orders) == 1


def test_sector_limit(env):
    SECTORS.update({"AAA": "Technology", "BBB": "Technology", "ACME": "Technology", "ZZZ": "Energy"})
    b = Broker()
    t = trader(snap(pick(), pick(symbol="ZZZ")), broker=b)
    t._trailing_stops["AAA"] = {"side": "buy"}
    t._pending_entries["p1"] = {"symbol": "BBB"}
    t._picks_cycle()
    decisions = {d["symbol"]: d for d in t._last_picks["decisions"]}
    assert "already 2 position(s) in Technology (AAA, BBB)" in decisions["ACME"]["reasons"][0]
    assert decisions["ZZZ"]["decision"] == "entered"


# ── No penny stocks ──────────────────────────────────────────────────────────

def test_penny_stock_is_skipped_before_ordering(env):
    b = Broker()
    p = pick(price=4.20, atr=0.4)
    t = trader(snap(p), market=Market(bid=4.19, ask=4.20), broker=b)
    t._picks_cycle()
    assert b.limit_orders == [] and "no penny stocks" in t._last_picks["decisions"][0]["reasons"][0]


def test_hard_floor_refuses_any_entry_and_config_can_only_raise_it(env, monkeypatch):
    b = Broker()
    t = trader(snap(), broker=b)
    assert t._place_entry("ACME", "buy", Decimal("4.99"), Decimal("4.80"), quantity=10) is None
    assert b.limit_orders == []
    monkeypatch.setenv("AUTOPILOT_MIN_PRICE", "1")
    assert at.min_entry_price() == Decimal("5")
    monkeypatch.setenv("AUTOPILOT_MIN_PRICE", "10")
    assert t._place_entry("ACME", "buy", Decimal("8"), Decimal("7.5"), quantity=10) is None
    assert t._place_entry("ACME", "buy", Decimal("12"), Decimal("11.5"), quantity=10)
    assert len(b.limit_orders) == 1


def test_oversized_plan_is_capped_at_max_position_size(env, monkeypatch):
    # $50 risk on a tight stop wanted 333 shares; cap at the 200 limit instead of skipping
    monkeypatch.setenv("RISK_MAX_POSITION_SIZE", "200")
    p = pick()
    p["plan"]["quantity"] = 333
    b = Broker()
    t = trader(snap(p), broker=b)
    t._picks_cycle()
    assert b.limit_orders == [("ACME", "buy", 200, Decimal("10.4"))]
    assert t._last_picks["decisions"][0]["decision"] == "entered"


def test_risk_check_gets_held_symbols(env, monkeypatch):
    seen = {}
    monkeypatch.setattr(at, "validate_order", lambda **kw: seen.update(kw) or {"allowed": True, "reasons": []})
    t = trader(snap(pick()))
    t._trailing_stops["BABA"] = {"entry_order_id": "e1"}
    t._picks_cycle()
    assert seen["held_symbols"] == {"BABA"} and "held_positions" not in seen
