from decimal import Decimal

from api.risk import RiskConfig, validate_order


def test_validate_order_rejects_missing_market_data(monkeypatch):
    monkeypatch.setattr(
        "api.risk.risk_control_get",
        lambda name: {"name": name, "enabled": False, "reason": "", "updated_at": None},
    )
    monkeypatch.setattr("api.risk.journal_count_since", lambda *args, **kwargs: 0)
    monkeypatch.setattr("api.risk.journal_last_symbol_event", lambda *args, **kwargs: None)

    result = validate_order(
        symbol="AAPL",
        side="buy",
        quantity=1,
        price=Decimal("50.00"),
        quote={},
        orders_response={"orders": "null"},
        portfolio_payload={"summary": {"todayPL": 0}, "stocks": []},
        config=RiskConfig(min_volume=1),
    )

    assert result["allowed"] is False
    assert "Valid bid/ask quote is required for risk validation" in result["reasons"]
    assert "Valid volume is required for risk validation" in result["reasons"]


def _allow_all(monkeypatch, seen_event_types=None):
    monkeypatch.setattr(
        "api.risk.risk_control_get",
        lambda name: {"name": name, "enabled": False, "reason": "", "updated_at": None},
    )

    def count(event_type, *a, **kw):
        if seen_event_types is not None:
            seen_event_types.append(event_type)
        return 0

    monkeypatch.setattr("api.risk.journal_count_since", count)
    monkeypatch.setattr("api.risk.journal_last_symbol_event", lambda *a, **kw: None)


def _validate(**kw):
    return validate_order(
        symbol="AAPL",
        side="buy",
        quantity=1,
        price=Decimal("50.00"),
        quote={"bid": 49.99, "ask": 50.00, "volume": 5_000_000},
        orders_response={"orders": "null"},
        portfolio_payload={"summary": {"todayPL": 0}, "stocks": []},
        config=RiskConfig(max_concurrent_trades=2),
        **kw,
    )


def test_held_positions_count_toward_concurrency_limit(monkeypatch):
    _allow_all(monkeypatch)
    assert _validate(held_positions=1)["allowed"] is True
    result = _validate(held_positions=2)
    assert result["allowed"] is False
    assert any("max concurrent trades" in r for r in result["reasons"])


def test_daily_trade_limit_counts_autopilot_entries(monkeypatch):
    seen: list = []
    _allow_all(monkeypatch, seen)
    _validate()
    assert "auto_entry_order" in seen[0]
