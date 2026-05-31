from __future__ import annotations

from decimal import Decimal

import pytest
import requests
from fastapi.testclient import TestClient

from api.main import app
from stock_finder.providers.tradier_provider import TradierTradingProvider


@pytest.fixture(autouse=True)
def isolate_risk_storage(monkeypatch):
    monkeypatch.setattr(
        "api.risk.risk_control_get",
        lambda name: {"name": name, "enabled": False, "reason": "", "updated_at": None},
    )
    monkeypatch.setattr("api.risk.journal_count_since", lambda *args, **kwargs: 0)
    monkeypatch.setattr("api.risk.journal_last_symbol_event", lambda *args, **kwargs: None)
    monkeypatch.setattr("api.risk.journal_recent", lambda limit=25: [])
    monkeypatch.setattr("api.main.journal_add", lambda **kwargs: {"id": 1, **kwargs})
    monkeypatch.setattr("api.main.journal_recent", lambda limit=25: [])
    monkeypatch.setattr(
        "api.main.risk_control_set",
        lambda name, enabled, reason="": {
            "name": name,
            "enabled": enabled,
            "reason": reason,
            "updated_at": None,
        },
    )
    monkeypatch.setattr(
        "api.main._quote_for_symbol",
        lambda symbol: {"symbol": symbol, "bid": 49.99, "ask": 50.00, "volume": 2_000_000},
    )


class DummyTradingProvider:
    def __init__(self) -> None:
        self.calls = []
        self.cancel_calls = []
        self.change_calls = []

    def place_equity_limit_order(self, **kwargs):
        self.calls.append(kwargs)
        return {"order": {"status": "ok", "id": 123}}

    def fetch_orders(self):
        return {
            "orders": {
                "order": {
                    "id": 123,
                    "symbol": "AAPL",
                    "side": "buy",
                    "quantity": 10,
                    "price": 50,
                    "status": "ok",
                }
            }
        }

    def fetch_order(self, order_id):
        return {"order": {"id": order_id, "symbol": "AAPL", "status": "open"}}

    def cancel_order(self, order_id):
        self.cancel_calls.append(order_id)
        return {"order": {"id": order_id, "status": "pending_cancel"}}

    def change_order(self, order_id, **kwargs):
        self.change_calls.append((order_id, kwargs))
        return {"order": {"id": order_id, "status": "ok", **kwargs}}

    def fetch_balances(self):
        return {
            "balances": {
                "market_value": 1234.56,
                "open_pl": 12.34,
                "option_long_value": 0,
                "option_short_value": 0,
                "total_cash": 500,
                "total_equity": 1734.56,
                "close_pl": 5.67,
                "account_type": "margin",
                "pending_orders_count": 1,
            }
        }

    def fetch_positions(self):
        return {"positions": "null"}


class EmptyOrdersProvider:
    def fetch_orders(self):
        return {"orders": "null"}


def test_equity_order_enforces_max_quantity():
    client = TestClient(app)

    response = client.post(
        "/orders/equity",
        json={
            "symbol": "AAPL",
            "side": "buy",
            "quantity": 11,
            "price": "49.99",
        },
    )

    assert response.status_code == 422


def test_equity_order_enforces_max_price():
    client = TestClient(app)

    response = client.post(
        "/orders/equity",
        json={
            "symbol": "AAPL",
            "side": "buy",
            "quantity": 10,
            "price": "50.01",
        },
    )

    assert response.status_code == 422


def test_equity_order_sends_capped_limit_order(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    client = TestClient(app)

    response = client.post(
        "/orders/equity",
        json={
            "symbol": "aapl",
            "side": "buy",
            "quantity": 10,
            "price": "50.00",
            "duration": "day",
            "preview": True,
            "tag": "test-order",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["symbol"] == "AAPL"
    assert body["type"] == "limit"
    assert body["tradier"] == {"order": {"status": "ok", "id": 123}}
    assert provider.calls == [
        {
            "symbol": "AAPL",
            "side": "buy",
            "quantity": 10,
            "price": Decimal("50.00"),
            "duration": "day",
            "preview": True,
            "tag": "test-order",
        }
    ]


def test_equity_order_rejected_when_kill_switch_enabled(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    monkeypatch.setattr(
        "api.risk.risk_control_get",
        lambda name: {"name": name, "enabled": True, "reason": "test halt", "updated_at": None},
    )
    client = TestClient(app)

    response = client.post(
        "/orders/equity",
        json={
            "symbol": "AAPL",
            "side": "buy",
            "quantity": 1,
            "price": "10.00",
            "preview": True,
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"]["risk"]["allowed"] is False
    assert "Kill switch is enabled: test halt" in response.json()["detail"]["risk"]["reasons"]
    assert provider.calls == []


def test_list_equity_orders_normalizes_single_order(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    client = TestClient(app)

    response = client.get("/orders/equity")

    assert response.status_code == 200
    assert response.json()["orders"] == [
        {
            "id": 123,
            "symbol": "AAPL",
            "side": "buy",
            "quantity": 10,
            "price": 50,
            "status": "ok",
        }
    ]


def test_list_equity_orders_handles_tradier_null_string(monkeypatch):
    monkeypatch.setattr("api.main._trading_provider", lambda: EmptyOrdersProvider())
    client = TestClient(app)

    response = client.get("/orders/equity")

    assert response.status_code == 200
    assert response.json()["orders"] == []


def test_get_equity_order(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    client = TestClient(app)

    response = client.get("/orders/equity/123")

    assert response.status_code == 200
    assert response.json()["order"] == {"id": 123, "symbol": "AAPL", "status": "open"}


def test_cancel_equity_order(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    client = TestClient(app)

    response = client.delete("/orders/equity/123")

    assert response.status_code == 200
    assert provider.cancel_calls == [123]
    assert response.json()["tradier"] == {"order": {"id": 123, "status": "pending_cancel"}}


def test_change_equity_order(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    client = TestClient(app)

    response = client.put(
        "/orders/equity/123",
        json={"type": "limit", "duration": "gtc", "price": "49.50", "tag": "move"},
    )

    assert response.status_code == 200
    assert provider.change_calls == [
        (
            123,
            {
                "order_type": "limit",
                "duration": "gtc",
                "price": Decimal("49.50"),
                "tag": "move",
            },
        )
    ]


def test_change_equity_order_enforces_max_price(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    client = TestClient(app)

    response = client.put(
        "/orders/equity/123",
        json={"type": "limit", "duration": "day", "price": "50.01"},
    )

    assert response.status_code == 422
    assert provider.change_calls == []


def test_portfolio_handles_empty_tradier_positions(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    client = TestClient(app)

    response = client.get("/portfolio")

    assert response.status_code == 200
    body = response.json()
    assert body["stocks"] == []
    assert body["options"] == []
    assert body["summary"]["marketValue"] == 1234.56
    assert body["summary"]["nav"] == 1734.56
    assert body["summary"]["pendingOrdersCount"] == 1


def test_risk_status(monkeypatch):
    provider = DummyTradingProvider()
    monkeypatch.setattr("api.main._trading_provider", lambda: provider)
    client = TestClient(app)

    response = client.get("/risk/status")

    assert response.status_code == 200
    body = response.json()
    assert body["kill_switch"]["enabled"] is False
    assert body["daily_pnl"] == 5.67
    assert body["open_orders"] == 0
    assert body["trades_today"] == 0


def test_tradier_trading_provider_discovers_account_id(monkeypatch):
    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "profile": {
                    "account": [
                        {"account_number": "ABC123", "status": "active"},
                    ]
                }
            }

    provider = TradierTradingProvider(
        api_key="token",
        account_id="",
        base_url="https://sandbox.tradier.com",
    )
    calls = []

    def fake_get(url, timeout):
        calls.append((url, timeout))
        return FakeResponse()

    monkeypatch.setattr(provider._session, "get", fake_get)

    assert provider._account_id_or_discover() == "ABC123"
    assert provider._account_id_or_discover() == "ABC123"
    assert calls == [("https://sandbox.tradier.com/v1/user/profile", 10)]


def test_tradier_fault_explains_token_base_url_mismatch():
    class FakeResponse:
        status_code = 401

    provider = TradierTradingProvider(api_key="token", account_id="")
    body = {
        "fault": {
            "faultstring": "Invalid API call as no apiproduct match found",
            "detail": {
                "errorcode": "keymanagement.service.InvalidAPICallAsNoApiProductMatchFound",
            },
        },
    }

    with pytest.raises(requests.HTTPError) as exc_info:
        provider._raise_for_error(body, FakeResponse())

    assert "token/base URL mismatch" in str(exc_info.value)
    assert "TRADIER_TRADING_BASE_URL=https://api.tradier.com" in str(exc_info.value)
