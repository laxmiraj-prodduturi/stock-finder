"""AutoTrader safety behavior: flatten scope, restart recovery, daily EOD, daily loss."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

import api.autotrader as at
from api.autotrader import AutoTrader


class FakeBroker:
    """Holds positions keyed by symbol (signed qty) and records market orders."""

    def __init__(self, positions: dict[str, int]):
        self.positions = positions
        self.market_orders: list[tuple[str, str, int]] = []
        self.orders: list[dict] = []

    def fetch_positions(self):
        rows = [{"symbol": s, "quantity": q} for s, q in self.positions.items() if q]
        if not rows:
            return {"positions": "null"}
        return {"positions": {"position": rows if len(rows) > 1 else rows[0]}}

    def place_market_order(self, *, symbol, side, quantity, tag=None):
        self.market_orders.append((symbol, side, quantity))
        oid = f"m{len(self.market_orders)}"
        self.orders.append({"id": oid, "status": "filled", "symbol": symbol,
                            "side": side, "quantity": quantity, "exec_quantity": quantity,
                            "avg_fill_price": 100, "type": "market", "tag": tag})
        return {"order": {"id": oid}}

    def fetch_orders(self):
        return {"orders": {"order": list(self.orders)}} if self.orders else {"orders": "null"}

    def cancel_order(self, order_id):
        for order in self.orders:
            if str(order.get("id")) == str(order_id) and order.get("status") in {"open", "pending", "partially_filled"}:
                order["status"] = "canceled"
        return {"order": {"id": order_id, "status": "canceled"}}

    def place_oco_exit(self, *, symbol, side, quantity, profit_price, stop_price,
                       duration="day", tag=None):
        oid = f"oco{len(self.orders) + 1}"
        self.orders.append({"id": oid, "status": "open", "symbol": symbol,
                            "side": side, "quantity": quantity, "tag": tag})
        return {"order": {"id": oid}}


class FakeMarket:
    def fetch_premarket_snapshot(self, symbol):
        return {"bid": 99.9, "ask": 100.1, "last": 100.0}


@pytest.fixture
def db(monkeypatch):
    """In-memory stand-ins for the DB helpers AutoTrader calls."""
    state = {
        "active": [], "pending": [], "protection_pending": [],
        "exit_pending": [], "attention": [], "closed": [], "journal": [],
    }

    def auto_position_list(status=None):
        return {
            "active": state["active"], "pending_fill": state["pending"],
            "protection_pending": state["protection_pending"],
            "exit_pending": state["exit_pending"], "attention": state["attention"],
        }.get(status, [])

    def auto_position_close(oid, *, reason):
        state["closed"].append((oid, reason))
        state["active"] = [p for p in state["active"] if p["entry_order_id"] != oid]

    monkeypatch.setattr(at, "auto_position_list", auto_position_list)
    monkeypatch.setattr(at, "auto_position_close", auto_position_close)
    monkeypatch.setattr(at, "auto_position_cancel", lambda oid: None)
    monkeypatch.setattr(at, "auto_position_update_execution", lambda *a, **kw: None)
    monkeypatch.setattr(at, "auto_position_set_fill", lambda *a, **kw: None)
    monkeypatch.setattr(at, "journal_add", lambda **kw: state["journal"].append(kw))
    monkeypatch.setattr(at, "journal_events_since", lambda *a, **kw: [])
    monkeypatch.setattr(at, "paper_trade_close_all_open", lambda *a, **kw: 0)
    monkeypatch.setattr(at, "paper_session_close", lambda *a, **kw: None)
    return state


def make_trader(broker, **kw):
    return AutoTrader(
        scanner=None,
        market_provider=FakeMarket(),
        trading_provider=broker,
        symbols=["NVDA"],
        paper_mode=False,
        **kw,
    )


def _ts(side="buy", qty=100, entry="100", oid="e1"):
    e = Decimal(entry)
    return {"entry_price": e, "watermark": e, "stop_level": e - 1, "initial_stop": e - 1,
            "side": side, "quantity": qty, "entry_order_id": oid}


def test_flatten_only_closes_autopilot_positions(db):
    # AAPL and MSFT are the user's own holdings; only NVDA was opened by AutoPilot.
    broker = FakeBroker({"AAPL": 50, "MSFT": -10, "NVDA": 100})
    trader = make_trader(broker)
    trader._trailing_stops["NVDA"] = _ts()

    trader._flatten_all_sync("eod_flat")

    assert broker.market_orders == [("NVDA", "sell", 100)]


def test_flatten_never_sells_more_than_broker_holds(db):
    broker = FakeBroker({"NVDA": 40})
    trader = make_trader(broker)
    trader._trailing_stops["NVDA"] = _ts(qty=100)

    trader._flatten_all_sync("manual_stop")

    assert broker.market_orders == [("NVDA", "sell", 40)]


def test_flatten_skips_position_no_longer_held(db):
    broker = FakeBroker({"AAPL": 50})
    trader = make_trader(broker)
    trader._trailing_stops["NVDA"] = _ts()

    trader._flatten_all_sync("eod_flat")

    assert broker.market_orders == []


def test_restart_restores_trailing_stop_for_held_position(db):
    db["active"] = [
        {"entry_order_id": "e1", "symbol": "NVDA", "side": "buy", "quantity": 100,
         "fill_price": "100.00", "stop_price": "99.50"},
        {"entry_order_id": "e2", "symbol": "TSLA", "side": "buy", "quantity": 100,
         "fill_price": "200.00", "stop_price": "199.50"},
    ]
    broker = FakeBroker({"NVDA": 100})  # TSLA was already closed
    trader = make_trader(broker)

    trader._restore_active_positions()

    assert set(trader._trailing_stops) == {"NVDA"}
    assert trader._trailing_stops["NVDA"]["stop_level"] == Decimal("99.50")
    assert db["closed"] == [("e2", "not_held_at_start")]


def test_restart_keeps_db_rows_when_broker_unreachable(db):
    db["active"] = [{"entry_order_id": "e1", "symbol": "NVDA", "side": "buy", "quantity": 100,
                     "fill_price": "100", "stop_price": "99.5"}]
    broker = FakeBroker({})
    broker.fetch_positions = lambda: (_ for _ in ()).throw(RuntimeError("down"))
    trader = make_trader(broker)

    trader._restore_active_positions()

    assert db["closed"] == []


def test_eod_flatten_runs_again_on_the_next_day(db, monkeypatch):
    broker = FakeBroker({"NVDA": 100})
    trader = make_trader(broker, session_end=time(0, 0))  # always past session end
    trader._eod_flattened_on = date.today() - timedelta(days=1)
    trader._trailing_stops["NVDA"] = _ts()

    asyncio.run(trader._eod_check())

    assert broker.market_orders == [("NVDA", "sell", 100)]
    assert trader._eod_flattened_on == datetime.now(at._ET).date()


def test_day_pnl_includes_unrealized_losses(db):
    trader = make_trader(FakeBroker({}))
    trader._record_realized(Decimal("-100"))
    ts = _ts()
    ts["last"] = Decimal("98.50")  # 1.50 x 100 shares underwater
    trader._trailing_stops["NVDA"] = ts

    assert trader._day_pnl() == Decimal("-250")


def test_flatten_cancels_oco_then_submits_exactly_one_market_exit(db):
    broker = FakeBroker({"NVDA": 100})
    broker.orders.append({"id": "oco1", "status": "open", "tag": "exit:e1"})
    trader = make_trader(broker)
    ts = _ts()
    ts.update(broker_protected=True, exit_tag="exit:e1", protection_order_id="oco1")
    trader._trailing_stops["NVDA"] = ts

    trader._flatten_all_sync("eod_flat")
    trader._flatten_all_sync("eod_flat")

    assert broker.market_orders == [("NVDA", "sell", 100)]


def test_rejected_oco_submits_only_one_emergency_exit(db):
    broker = FakeBroker({"NVDA": 100})
    broker.orders.append({"id": "oco1", "status": "rejected", "tag": "exit:e1"})
    trader = make_trader(broker)
    ts = _ts()
    ts.update(
        broker_protected=True, exit_tag="exit:e1", protection_order_id="oco1",
        protection_submitted_at=datetime.now(at.timezone.utc) - timedelta(minutes=1),
        protection_confirmed=False,
    )
    trader._trailing_stops["NVDA"] = ts

    trader._reconcile_exits()
    trader._reconcile_exits()
    trader._reconcile_exits()

    assert broker.market_orders == [("NVDA", "sell", 100)]


def test_stale_entry_does_not_block_flattening_existing_position(db):
    class StubbornCancelBroker(FakeBroker):
        def cancel_order(self, order_id):
            if order_id == "entry2":
                return {"order": {"id": order_id, "status": "pending_cancel"}}
            return super().cancel_order(order_id)

    broker = StubbornCancelBroker({"NVDA": 100})
    broker.orders.append({"id": "entry2", "status": "open", "exec_quantity": 0})
    broker.orders.append({"id": "oco1", "status": "open", "tag": "exit:e1"})
    trader = make_trader(broker)
    ts = _ts()
    ts.update(broker_protected=True, exit_tag="exit:e1", protection_order_id="oco1")
    trader._trailing_stops["NVDA"] = ts
    trader._pending_entries["entry2"] = {
        "symbol": "TSLA", "side": "buy", "quantity": 10,
        "entry_price": Decimal("200"), "initial_stop": Decimal("199"),
        "placed_at": datetime.now(at.timezone.utc), "cancel_requested": False,
    }

    complete = trader._flatten_all_sync("eod_flat")

    assert complete is False
    assert broker.market_orders == [("NVDA", "sell", 100)]
    assert "entry2" in trader._pending_entries


def test_broker_protected_position_updates_unrealized_daily_loss(db):
    trader = make_trader(FakeBroker({"NVDA": 100}))
    trader._market.fetch_premarket_snapshot = lambda symbol: {
        "bid": 98.49, "ask": 98.51, "last": 98.50,
    }
    ts = _ts()
    ts["broker_protected"] = True
    trader._trailing_stops["NVDA"] = ts

    trader._update_trailing_stops()

    assert trader._day_pnl() == Decimal("-150.0")


def test_restart_seeds_realized_pnl_from_confirmed_exit_event(db, monkeypatch):
    monkeypatch.setattr(
        at, "journal_events_since",
        lambda event, status, start: [
            {"payload": {"realized_pnl": "-125.50"}}
        ] if (event, status) == ("auto_exit_filled", "filled") else [],
    )
    trader = make_trader(FakeBroker({}))

    trader._seed_realized_today()

    assert trader._day_pnl() == Decimal("-125.50")


def test_restart_restores_protection_pending_position(db):
    db["protection_pending"] = [{
        "entry_order_id": "e1", "symbol": "NVDA", "side": "buy", "quantity": 100,
        "filled_quantity": 100, "fill_price": "100", "stop_price": "99.5",
        "profit_target": "100.5", "strategy": "scalp", "status": "protection_pending",
        "exit_tag": "exit:e1", "exit_order_id": "oco1",
    }]
    broker = FakeBroker({"NVDA": 100})
    broker.orders.append({"id": "oco1", "status": "open", "tag": "exit:e1"})
    trader = make_trader(broker)

    trader._restore_active_positions()

    assert trader._trailing_stops["NVDA"]["protection_confirmed"] is False
    assert trader._owned_positions()["NVDA"] == ("buy", 100)


def test_oco_partial_then_full_fill_does_not_double_count_pnl(db):
    broker = FakeBroker({"NVDA": 100})
    order = {
        "id": "oco1", "status": "partially_filled", "tag": "exit:e1",
        "type": "limit", "exec_quantity": 40, "avg_fill_price": 101,
    }
    broker.orders.append(order)
    trader = make_trader(broker)
    ts = _ts()
    ts.update(broker_protected=True, exit_tag="exit:e1", protection_order_id="oco1")
    trader._trailing_stops["NVDA"] = ts

    trader._reconcile_exits()
    order.update(status="filled", exec_quantity=100, avg_fill_price=102)
    trader._reconcile_exits()

    event = next(e for e in db["journal"] if e["event_type"] == "auto_exit_filled")
    assert event["payload"]["realized_pnl"] == "200.00"


def test_slow_missing_oco_never_submits_speculative_second_exit(db):
    broker = FakeBroker({"NVDA": 100})
    broker.fetch_order = lambda order_id: {"order": {}}
    trader = make_trader(broker, monitor_interval=5)
    ts = _ts()
    ts.update(
        broker_protected=True, exit_tag="exit:e1", protection_order_id="oco-missing",
        protection_submitted_at=datetime.now(at.timezone.utc) - timedelta(minutes=1),
    )
    trader._trailing_stops["NVDA"] = ts

    trader._reconcile_exits()
    trader._reconcile_exits()

    assert broker.market_orders == []
    assert trader._execution_halted is True


def test_restart_partial_then_filled_exit_does_not_double_count_pnl(db):
    db["exit_pending"] = [{
        "entry_order_id": "e1", "exit_order_id": "m1", "symbol": "NVDA",
        "side": "buy", "quantity": 100, "filled_quantity": 100,
        "exited_quantity": 40, "partial_exit_pnl": "40", "fill_price": "100",
        "close_reason": "eod_flat",
    }]
    broker = FakeBroker({})
    broker.orders.append({
        "id": "m1", "status": "filled", "type": "market",
        "exec_quantity": 100, "avg_fill_price": 102,
    })
    trader = make_trader(broker)

    trader._restore_pending_exits()

    event = next(e for e in db["journal"] if e["event_type"] == "auto_exit_filled")
    assert event["payload"]["realized_pnl"] == "200.00"


def test_new_trading_day_reopens_entry_gate_and_clears_reconciled_transient_halt(db):
    trader = make_trader(FakeBroker({}))
    trader._gate_date = datetime.now(at._ET).date() - timedelta(days=1)
    trader._accepting_entries = False
    trader._flattening = True
    trader._execution_halted = True

    trader._refresh_daily_gate()

    assert trader._accepting_entries is True
    assert trader._flattening is False
    assert trader._execution_halted is False
