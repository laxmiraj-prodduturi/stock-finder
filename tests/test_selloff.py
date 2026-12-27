"""Unusual sell-off alerts: the rule, stale quotes, and one email per stock per day."""
from datetime import datetime, timezone

import pandas as pd

from api import selloff
from api.weekly import notify, store

NOW = datetime(2026, 12, 28, 16, 0, tzinfo=timezone.utc)


def test_needs_both_a_real_fall_and_an_unusual_one():
    assert selloff.judge(-0.08, -0.002, 0.02) == 3.9
    assert selloff.judge(-0.03, 0.0, 0.005) is None       # unusual but small
    assert selloff.judge(-0.05, 0.0, 0.03) is None        # big but normal for this stock
    assert selloff.judge(-0.07, -0.05, 0.02) is None      # the whole market fell
    assert selloff.judge(-0.08, 0.0, None) is None


def test_usual_move_ignores_today():
    days = pd.bdate_range("2026-09-01", "2026-12-28")
    stock = pd.Series([100 + (i % 2) for i in range(len(days))], index=days, dtype=float)
    spy = pd.Series(100.0, index=days)
    crashed = stock.copy()
    crashed.iloc[-1] = 50.0
    assert selloff.usual_move(crashed, spy, NOW.date()) == selloff.usual_move(stock, spy, NOW.date())


def test_yesterdays_quote_is_not_todays_move():
    old = {"last": 90, "prevclose": 100, "trade_date": datetime(2026, 12, 24, 18, tzinfo=timezone.utc).timestamp() * 1000}
    assert selloff._move(old, NOW.date()) is None


def test_one_email_per_stock_per_day(monkeypatch):
    store.init(), selloff.init()
    asked = []
    monkeypatch.setattr(selloff.ai_notes, "explain", lambda hit, news: asked.append(hit) or "Guidance was cut.")
    sent = []
    monkeypatch.setattr(selloff, "check", lambda now=None: [{"symbol": "AVGO", "move_pct": -8.0, "spy_pct": -0.2,
                                                             "times_usual": 3.9}])
    monkeypatch.setattr(selloff, "_headlines", lambda s, now: ["Guidance cut"])
    monkeypatch.setattr(notify, "send", lambda subject, body: sent.append((subject, body)) or True)
    assert len(selloff.alert(NOW)) == 1 and selloff.alert(NOW) == []
    assert sent[0][0] == "Sell-off: AVGO -8.0%" and "Guidance cut" in sent[0][1]
    assert len(asked) == 1 and "AI note: Guidance was cut." in sent[0][1]
    assert selloff.recent()[0]["note"] == "Guidance was cut."


def test_at_most_three_ai_notes_a_day(monkeypatch):
    selloff.init()
    asked = []
    monkeypatch.setattr(selloff.ai_notes, "explain", lambda hit, news: asked.append(hit) or "Why.")
    monkeypatch.setattr(selloff, "_headlines", lambda s, now: ["News"])
    for sym in ("AAA", "BBB", "CCC", "DDD", "EEE"):
        selloff.record({"symbol": sym, "move_pct": -9.0}, "2027-03-01", NOW)
    assert len(asked) == 3


def test_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("SELLOFF_ALERTS", raising=False)
    assert not selloff.enabled()
