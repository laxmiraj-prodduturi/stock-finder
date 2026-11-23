"""Research radar: technical events, change detection, the queue, note checks, sync endpoints."""
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from api.radar import store, ta, watch, worker

ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _tables(_isolated_db, monkeypatch):
    store.init()
    from api.weekly import store as wstore
    wstore.init()
    for k in ("RADAR_ENABLED", "WEEKLY_IMPORT_TOKEN", "WEEKLY_PUSH_URL", "WEEKLY_PUSH_TOKEN", "NOTIFY_SMTP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)


def daily(n=260, drift=0.002, seed=3, last_jump=0.0):
    rng = np.random.default_rng(seed)
    c = 100 * np.cumprod(1 + drift + rng.normal(0, 0.01, n))
    c[-1] *= 1 + last_jump
    idx = pd.bdate_range(end="2026-11-20", periods=n)
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.full(n, 3e6)}, index=idx)


def intraday(open_px, n=40, step=0.05, day="2026-11-23"):
    idx = pd.date_range(f"{day} 09:30", periods=n, freq="5min")
    c = open_px + np.arange(n) * step
    return pd.DataFrame({"Open": c, "High": c + 0.1, "Low": c - 0.1, "Close": c, "Volume": np.full(n, 2e5)}, index=idx)


NOW = datetime(2026, 11, 23, 12, 50, tzinfo=ET)


def test_snapshot_has_daily_intraday_and_events():
    d = daily()
    close = float(d["Close"].iloc[-1])
    snap = ta.snapshot(d, intraday(close * 1.04), {"price": close * 1.04 + 2}, NOW)
    assert snap["daily"]["macd"]["hist"] is not None and snap["daily"]["levels"]["support"]
    i = snap["intraday"]
    assert i["gap_pct"] > 3 and i["vwap"] and i["orb"] == "above" and i["trend_5m"] == "up"
    assert {"gap_up_3pct", "above_vwap", "orb_break_up"} <= set(snap["events"])
    assert "TODAY (live)" in ta.text(snap) and "Technical events" in ta.text(snap)


def test_snapshot_without_session_uses_the_quote_and_rejects_short_history():
    d = daily()
    snap = ta.snapshot(d, None, {"price": 50.0}, NOW)
    assert snap["intraday"]["price"] == 50.0 and snap["intraday"]["day_change_pct"] < 0
    assert ta.snapshot(daily(40), None, None, NOW) is None


def test_only_new_trigger_events_count():
    assert ta.new_triggers(["above_vwap", "macd_cross_up"], ["below_vwap", "macd_cross_up", "gap_down_3pct"]) == ["gap_down_3pct"]
    assert ta.new_triggers(None, ["rvol_2x"]) == ["rvol_2x"]


def test_queue_keeps_one_task_per_stock_and_raises_priority():
    assert store.enqueue("AAA", 3, "routine review") is True
    assert store.enqueue("AAA", 1, "news (negative): recall") is False
    store.enqueue("BBB", 2, "pre-market check")
    t = store.next_task()
    assert t["symbol"] == "AAA" and t["priority"] == 1 and len(t["reasons"]) == 2
    store.finish_task(t["id"])
    assert store.next_task()["symbol"] == "BBB"


def test_note_flags_must_fit_the_lists_the_stock_is_on():
    raw = {"stance": "very bullish", "confidence": 42, "flags": ["avoid_today", "thesis_risk", "breakout", "moon"]}
    v = worker.validate(raw, {"top50"})
    assert v["stance"] == "neutral" and v["confidence"] == 10 and v["flags"] == ["breakout", "thesis_risk"]
    assert worker.validate(raw, {"day_pick"})["flags"] == ["avoid_today", "breakout"]


def test_tick_scores_news_and_queues_changes(monkeypatch):
    d = daily()
    monkeypatch.setattr(watch, "universe", lambda now: {"AAA": {"holding"}, "BBB": {"top50"}})
    monkeypatch.setattr(watch, "quotes", lambda syms: {})
    monkeypatch.setattr(watch, "daily_bars", lambda syms, now: {s: d for s in syms})
    monkeypatch.setattr(watch, "is_open", lambda now: False)
    monkeypatch.setattr(watch, "market_hours", lambda now: None)
    monkeypatch.setattr(watch, "fetch_news", lambda syms, since: [
        {"symbol": "AAA", "title": "AAA cuts guidance", "url": "u1", "published": "2026-11-23T14:00:00Z"},
        {"symbol": "BBB", "title": "BBB opens a store", "url": "u2", "published": "2026-11-23T14:01:00Z"}])
    monkeypatch.setattr(watch.sentiment, "score", lambda items: [
        {"score": -0.9 if "guidance" in i["title"] else 0.1, "label": "negative" if "guidance" in i["title"] else "neutral",
         "engine": "finbert"} for i in items])
    stats = watch.tick(datetime(2026, 11, 22, 20, 0, tzinfo=ET))
    assert stats["headlines"] == 2 and stats["sentiment_engine"] == "finbert"
    t = store.next_task()
    assert t["symbol"] == "AAA" and t["priority"] == 1 and any("guidance" in r for r in t["reasons"])
    assert store.snapshot_get("BBB") is not None
    stats2 = watch.tick(datetime(2026, 11, 22, 20, 15, tzinfo=ET))
    assert stats2["headlines"] == 0                     # the same headlines are not scored twice


def test_worker_writes_a_note_with_code_attached_facts(monkeypatch):
    d = daily()
    store.kv_set("universe", {"AAA": ["holding"]})
    store.snapshot_set("AAA", ta.snapshot(d, None, None, NOW))
    store.save_headlines([{"symbol": "AAA", "title": "AAA cuts guidance", "url": "u", "published": "2099-01-01T00:00:00Z",
                           "score": -0.9, "label": "negative", "engine": "finbert"}])
    store.enqueue("AAA", 1, "news (negative): AAA cuts guidance")
    seen = {}

    def fake(system, user, schema, temperature=0.2):
        seen["user"] = user
        return {"notes": "", "stance": "bearish", "confidence": 7, "summary": "Guidance cut.", "technical_read": "",
                "sentiment_read": "", "flags": ["thesis_risk", "avoid_today"], "risks": ["x"], "watch_for": "y"}, {"seconds": 3}
    monkeypatch.setattr("api.weekly.llm.chat_json", fake)
    res = worker.work_one(NOW)
    assert res["status"] == "done"
    note = store.last_note("AAA")
    assert note["stance"] == "bearish" and note["flags"] == ["thesis_risk"] and note["price"] == d["Close"].iloc[-1].round(2)
    assert note["sentiment"] == -0.9 and note["technical"]["levels"]
    assert "[-0.90]" in seen["user"] and "currently held" in seen["user"]
    assert worker.work_one(NOW) is None


def test_sync_endpoints_need_the_token_and_dedupe(monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import app
    monkeypatch.setenv("WEEKLY_IMPORT_TOKEN", "t" * 32)
    c = TestClient(app)
    H = {"X-Weekly-Token": "t" * 32}
    assert c.get("/radar/universe").status_code == 401
    assert c.get("/radar/universe", headers=H).json() == {"holdings": []}
    note = {"id": 5, "symbol": "AAA", "created_at": "2026-11-23T15:00:00Z", "stance": "bullish", "confidence": 6,
            "flags": [], "segments": ["top50"], "summary": "ok", "headlines": [{"title": "AAA wins", "url": "u", "score": 0.8}]}
    assert c.post("/radar/import", json={"notes": [note]}).status_code == 401
    assert c.post("/radar/import", json={"notes": [note]}, headers=H).json() == {"saved": 1}
    assert c.post("/radar/import", json={"notes": [note]}, headers=H).json() == {"saved": 0}
    ov = c.get("/radar/overview").json()
    assert ov["notes"][0]["symbol"] == "AAA" and ov["notes"][0]["summary"] == "ok"
