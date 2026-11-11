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

    def fetch_positions(self):
        rows = [{"symbol": s, "quantity": q} for s, q in self.positions.items() if q]
        if not rows:
            return {"positions": "null"}
        return {"positions": {"position": rows if len(rows) > 1 else rows[0]}}

    def place_market_order(self, *, symbol, side, quantity, tag=None):
        self.market_orders.append((symbol, side, quantity))
        return {"order": {"id": f"m{len(self.market_orders)}"}}

    def cancel_order(self, order_id):
        return {"order": {"id": order_id, "status": "canceled"}}


class FakeMarket:
    def fetch_premarket_snapshot(self, symbol):
        return {"bid": 99.9, "ask": 100.1, "last": 100.0}


@pytest.fixture
def db(monkeypatch):
    """In-memory stand-ins for the DB helpers AutoTrader calls."""
    state = {"active": [], "pending": [], "closed": [], "journal": []}

    def auto_position_list(status=None):
        return {"active": state["active"], "pending_fill": state["pending"]}.get(status, [])

    def auto_position_close(oid, *, reason):
        state["closed"].append((oid, reason))
        state["active"] = [p for p in state["active"] if p["entry_order_id"] != oid]

    monkeypatch.setattr(at, "auto_position_list", auto_position_list)
    monkeypatch.setattr(at, "auto_position_close", auto_position_close)
    monkeypatch.setattr(at, "auto_position_cancel", lambda oid: None)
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
