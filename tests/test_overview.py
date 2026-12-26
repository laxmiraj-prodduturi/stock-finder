"""The Overview endpoint: every part is computed independently, so one failure never blanks the page."""
from api import overview


def test_overview_has_every_part_and_survives_a_failing_one(monkeypatch):
    monkeypatch.setattr(overview, "market", lambda: {"spy": {"close": 690.0, "ret_1w": -1.0}, "vix": 35.0,
                                                     "stand_down": True, "stand_down_at": 30.0})
    monkeypatch.setattr(overview, "recent_trades", lambda: (_ for _ in ()).throw(RuntimeError("broker down")))
    from api import performance
    from api.weekly import store
    performance.init()
    store.init()
    monkeypatch.setattr(performance, "build", lambda: {"trade_research": {"started": True, "totals": {"value": 24990.0}}, "ai_cost": {}})
    out = overview.build()
    assert set(out) >= {"session", "market", "accounts", "recent_trades", "schedule", "system", "live_orders_possible"}
    assert out["market"]["stand_down"] is True
    assert "broker down" in out["recent_trades"]["error"]
    assert out["accounts"]["trade_research"]["value"] == 24990.0
    assert any("Weekly research" in s["what"] for s in out["schedule"])
