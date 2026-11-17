from decimal import Decimal

from api.paper_broker import PaperBroker


class FakeMarket:
    def __init__(self, quotes):
        self.quotes = quotes

    def fetch_batch_quotes(self, symbols):
        return {symbol: self.quotes[symbol] for symbol in symbols}


def test_preview_limit_order_does_not_create_open_order():
    broker = PaperBroker()

    response = broker.place_equity_limit_order(
        symbol="AAPL",
        side="buy",
        quantity=1,
        price=Decimal("50.00"),
        preview=True,
    )

    assert response["order"]["status"] == "preview"
    assert broker.fetch_orders() == {"orders": "null"}


def test_paper_broker_tracks_short_entry_and_cover_pnl():
    broker = PaperBroker(starting_cash=25_000)

    broker.place_equity_limit_order(
        symbol="XYZ",
        side="sell_short",
        quantity=10,
        price=Decimal("20.00"),
    )
    broker.tick(FakeMarket({"XYZ": {"last": 20, "bid": 20, "ask": 20.10}}))

    position = broker.fetch_positions()["positions"]["position"]
    assert position["quantity"] == -10
    assert position["average_price"] == 20.0

    broker.place_equity_limit_order(
        symbol="XYZ",
        side="buy_to_cover",
        quantity=10,
        price=Decimal("19.00"),
    )
    broker.tick(FakeMarket({"XYZ": {"last": 19, "bid": 18.95, "ask": 19}}))

    assert broker.fetch_positions() == {"positions": "null"}
    stats = broker.paper_stats()
    assert stats["realized_pnl"] == 10.0
    assert stats["wins"] == 1
    assert stats["losses"] == 0


def test_order_ids_do_not_repeat_across_broker_instances(monkeypatch):
    # auto_position.entry_order_id is UNIQUE across days; a fresh broker each
    # session used to restart at PAPER-000001 and collide with old rows.
    import api.paper_broker as pb
    from datetime import datetime, timezone

    stamps = iter([datetime(2026, 11, 16, 14, 15, tzinfo=timezone.utc),
                   datetime(2026, 11, 17, 14, 15, tzinfo=timezone.utc)])

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(stamps)

    monkeypatch.setattr(pb, "datetime", FakeDatetime)
    first, second = PaperBroker(), PaperBroker()
    monkeypatch.setattr(pb, "datetime", datetime)

    def place(broker):
        resp = broker.place_equity_limit_order(
            symbol="AAPL", side="buy", quantity=1, price=Decimal("50.00"))
        return resp["order"]["id"]

    a, b = place(first), place(second)
    assert a != b
    assert a.startswith("PAPER-") and len(a) <= 64
