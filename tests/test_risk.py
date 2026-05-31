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
