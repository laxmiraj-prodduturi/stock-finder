"""Daily paper auto-start: trading days only, once a day, early closes, paper only."""
from datetime import date, datetime, time

from api import autopilot_schedule as s
from api.daily_picks import ET

REG = (time(9, 30), time(16, 0))
EARLY = (time(9, 30), time(13, 0))


def at(h, m, day=date(2026, 11, 11)):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ET)


def test_starts_paper_daily_picks_at_915_on_trading_days():
    action, params = s.decide(at(9, 15), REG, running=False, ours_running=False, started_on=None)
    assert action == "start" and params["strategy"] == "daily_picks" and params["paper_mode"] is True
    assert params["session_end"] == "15:55" and params["last_entry"] == "15:00"
    assert s.decide(at(9, 10), REG, running=False, ours_running=False, started_on=None) is None


def test_no_start_on_holidays_or_twice_a_day_or_over_a_manual_session():
    assert s.decide(at(10, 0), None, running=False, ours_running=False, started_on=None) is None
    assert s.decide(at(10, 0), REG, running=False, ours_running=False, started_on=date(2026, 11, 11)) is None
    assert s.decide(at(10, 0), REG, running=True, ours_running=False, started_on=None) is None


def test_stops_its_own_session_after_the_close_only():
    assert s.decide(at(16, 10), REG, running=True, ours_running=True, started_on=date(2026, 11, 11)) == ("stop", {})
    assert s.decide(at(16, 10), REG, running=True, ours_running=False, started_on=None) is None
    assert s.decide(at(16, 30), REG, running=False, ours_running=False, started_on=None) is None


def test_early_close_moves_flatten_and_last_entry():
    _, params = s.decide(at(9, 20), EARLY, running=False, ours_running=False, started_on=None)
    assert params["session_end"] == "12:55" and params["last_entry"] == "12:00"
    assert s.decide(at(13, 10), EARLY, running=True, ours_running=True, started_on=None) == ("stop", {})


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("AUTOPILOT_AUTOSTART", raising=False)
    assert not s.enabled()
    monkeypatch.setenv("AUTOPILOT_AUTOSTART", "true")
    assert s.enabled()
