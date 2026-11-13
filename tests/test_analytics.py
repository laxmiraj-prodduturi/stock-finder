"""Analytics: scan rounds, position marks, pick outcomes from 1-min bars, daily summary, S3 backup."""
from __future__ import annotations

import gzip
import json
import sqlite3
import sys
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from api import analytics as an
from api import database
from api.database import DailySummary, PickOutcome, PositionMark, ScanRound, TradeJournalEvent

ET = ZoneInfo("America/New_York")
DAY = date(2026, 11, 12)


def et(h, m, s=0):
    return datetime(2026, 11, 12, h, m, s, tzinfo=ET)


def bars(start, rows):
    """rows of (high, low, close) as consecutive 1-min bars from start (open = previous close)."""
    out, prev = [], rows[0][2]
    for i, (h, l, c) in enumerate(rows):
        out.append((start + timedelta(minutes=i), prev, h, l, c))
        prev = c
    return out


# ── outcome_from_bars ─────────────────────────────────────────────────────────

def test_long_hits_target_first():
    b = bars(et(10, 1), [(10.1, 9.95, 10.05), (10.3, 10.0, 10.25), (10.6, 10.2, 10.55)])
    o = an.outcome_from_bars("long", et(10, 0, 30), 10.0, 9.75, 10.5, b)
    assert o["first_hit"] == "target" and o["minutes_to_hit"] == 3
    assert o["plan_r"] == 2.0 and o["mfe_r"] == 2.4 and o["mae_r"] == -0.2


def test_bar_that_touches_both_counts_as_stop():
    b = bars(et(10, 1), [(10.6, 9.7, 10.0)])
    o = an.outcome_from_bars("long", et(10, 0, 30), 10.0, 9.75, 10.5, b)
    assert o["first_hit"] == "stop" and o["plan_r"] == -1.0


def test_decision_bar_itself_is_ignored():
    # The 10:00 bar hit the stop, but the decision was made inside it
    b = bars(et(10, 0), [(10.0, 9.0, 9.9), (10.1, 9.9, 10.05)])
    o = an.outcome_from_bars("long", et(10, 0, 30), 10.0, 9.75, 10.5, b)
    assert o["bars"] == 1 and o["first_hit"] == "neither" and o["plan_r"] == o["r_close"] == 0.2


def test_short_direction_and_horizons():
    rows = [(10.0, 9.9, 9.95)] * 70             # drifts down a little, never hits
    o = an.outcome_from_bars("short", et(10, 0, 10), 10.0, 10.5, 9.0, bars(et(10, 1), rows))
    assert o["first_hit"] == "neither"
    assert o["price_15m"] == o["price_30m"] == o["price_60m"] == 9.95
    assert o["r_30m"] == 0.1 and o["mfe_r"] == 0.2 and o["mae_r"] == 0.0


def test_horizon_past_the_last_bar_is_left_empty():
    o = an.outcome_from_bars("long", et(15, 40), 10.0, 9.75, 11.0,
                             bars(et(15, 41), [(10.05, 9.95, 10.0)] * 19))   # to 15:59
    assert o["price_15m"] == 10.0 and o["price_30m"] is None and o["price_60m"] is None


def test_no_bars():
    assert an.outcome_from_bars("long", et(10, 0), 10.0, 9.75, 10.5, [])["first_hit"] == "no_data"


# ── position marks ────────────────────────────────────────────────────────────

def test_position_mark_records_pnl_and_r_once_a_minute():
    ts = {"side": "buy", "entry_price": 94.92, "initial_stop": 94.12, "stop_level": 94.12,
          "target": 96.52, "quantity": 62, "entry_order_id": "PAPER-1"}
    now = datetime(2026, 11, 12, 15, 30, tzinfo=timezone.utc)
    an.record_position_mark("BABA", ts, {"last": 94.60, "bid": 94.52, "ask": 94.60}, now=now)
    an.record_position_mark("BABA", ts, {"last": 94.70, "bid": 94.69, "ask": 94.71},
                            now=now + timedelta(seconds=30))      # throttled
    an.record_position_mark("BABA", ts, {"last": 95.00, "bid": 94.99, "ask": 95.01},
                            now=now + timedelta(seconds=61))
    with Session(database.engine) as s:
        marks = s.execute(select(PositionMark).order_by(PositionMark.id)).scalars().all()
    assert len(marks) == 2
    assert float(marks[0].unrealized_pnl) == -24.80 and float(marks[0].r_multiple) == -0.5
    assert marks[0].entry_order_id == "PAPER-1"


def test_recorders_never_raise(monkeypatch):
    monkeypatch.setattr(an, "_engine", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    an.record_scan_round(strategy="daily_picks", paper_mode=True, snapshot={}, decisions=[],
                         regime=None, duration_ms=1)
    an.record_position_mark("X", {"side": "buy"}, {})


# ── scan rounds from the AutoPilot loop ───────────────────────────────────────

def test_picks_cycle_records_every_round_including_empty_and_closed(monkeypatch):
    import api.autotrader as at
    from tests.test_autotrader_picks import Broker, Market, pick, snap

    monkeypatch.setattr(at, "journal_add", lambda **kw: None)
    monkeypatch.setattr(at, "auto_position_create", lambda **kw: None)
    monkeypatch.setattr(at, "validate_order", lambda **kw: {"allowed": True, "reasons": []})
    monkeypatch.setattr(at, "_fetch_symbol_meta", lambda sym: {"sector": None})
    regime = SimpleNamespace(stand_down=False, vix=15.0, to_dict=lambda: {"bias": "LONG"})
    monkeypatch.setattr(at.MarketRegime, "get_regime", lambda self: regime)
    snaps = iter([snap(pick()), snap(), snap(pick("ZZZ"), phase="closed")])
    t = at.AutoTrader(scanner=None, market_provider=Market(), trading_provider=Broker(),
                      symbols=["DAILY_PICKS"], paper_mode=True, strategy="daily_picks",
                      picks_snapshot=lambda: next(snaps), last_entry_time=time(23, 59))
    for _ in range(3):
        t._picks_cycle()
    with Session(database.engine) as s:
        rounds = s.execute(select(ScanRound).order_by(ScanRound.id)).scalars().all()
    assert [(r.phase, r.setups_count, r.entered) for r in rounds] == [("open", 1, 1), ("open", 0, 0), ("closed", 1, 0)]
    assert json.loads(rounds[0].decisions)[0]["symbol"] == "ACME"
    assert json.loads(rounds[0].regime) == {"bias": "LONG"}


# ── after the close: outcomes + daily summary ─────────────────────────────────

def add_event(at_et, **kw):
    for k in ("reasons", "payload"):
        if k in kw:
            kw[k] = json.dumps(kw[k])
    with Session(database.engine) as s:
        s.add(TradeJournalEvent(created_at=at_et.astimezone(timezone.utc).replace(tzinfo=None), **kw))
        s.commit()


def plan(entry, stop, target, qty=100):
    return {"plan": {"direction": "long", "entry_price": entry, "stop_price": stop, "target_price": target,
                     "stop_loss": round(entry - stop, 4), "quantity": qty}, "setup": {"setup": "orb_breakout"}}


def seed_day():
    add_event(et(9, 15), event_type="auto_session", status="started", payload={"strategy": "daily_picks"})
    add_event(et(10, 5, 30), event_type="pick_candidate", status="entered", symbol="AAA", side="buy",
              order_id="P1", reasons=["limit at snapshot price"], payload=plan(10.0, 9.5, 11.0))
    add_event(et(10, 5, 30), event_type="pick_candidate", status="skipped", symbol="BBB", side="buy",
              reasons=["Open orders + positions (6) reached max concurrent trades 5"], payload=plan(20.0, 19.0, 22.0))
    add_event(et(10, 40), event_type="auto_exit_filled", status="filled", symbol="AAA",
              payload={"entry_order_id": "P1", "reason": "stop", "realized_pnl": "-50.00"})
    with Session(database.engine) as s:
        s.add(ScanRound(trade_date=DAY.isoformat(), phase="open", regime=json.dumps({"bias": "LONG"})))
        s.commit()


def fake_bars(symbol, day):
    if symbol == "AAA":       # falls to the stop
        return bars(et(10, 6), [(10.1, 9.8, 9.9), (9.9, 9.4, 9.5)])
    return bars(et(10, 6), [(20.5, 19.8, 20.4), (22.5, 20.3, 22.2)])   # BBB reaches its target


def test_daily_run_fills_outcomes_and_summary(monkeypatch):
    seed_day()
    monkeypatch.delenv("BACKUP_S3_BUCKET", raising=False)
    result = an.run_daily(DAY, fetch_bars=fake_bars)
    assert result["pick_outcomes"] == 2
    with Session(database.engine) as s:
        outcomes = {o.symbol: o for o in s.execute(select(PickOutcome)).scalars()}
        summary = s.execute(select(DailySummary)).scalar_one()
    assert outcomes["AAA"].first_hit == "stop" and outcomes["AAA"].skip_category is None
    assert outcomes["BBB"].first_hit == "target" and float(outcomes["BBB"].plan_r) == 2.0
    assert outcomes["BBB"].skip_category.startswith("Open orders + positions")
    assert (summary.trades, summary.losses, float(summary.realized_pnl), float(summary.total_r)) == (1, 1, -50.0, -1.0)
    assert (summary.setups_seen, summary.entered, summary.skipped, summary.scan_rounds) == (2, 1, 1, 1)
    assert float(summary.skipped_plan_r) == 2.0
    assert json.loads(summary.regime_open) == {"bias": "LONG"}
    assert json.loads(summary.config) == {"strategy": "daily_picks"}
    assert summary.backup_key is None

    an.run_daily(DAY, fetch_bars=fake_bars)            # rerun replaces, doesn't duplicate
    with Session(database.engine) as s:
        assert len(s.execute(select(PickOutcome)).scalars().all()) == 2
        assert len(s.execute(select(DailySummary)).scalars().all()) == 1


def test_backup_uploads_a_consistent_gzip_copy(monkeypatch, tmp_path):
    seed_day()
    uploads = []

    class FakeS3:
        def upload_file(self, path, bucket, key, ExtraArgs=None):
            with gzip.open(path) as f:
                (tmp_path / "restored.db").write_bytes(f.read())
            uploads.append((bucket, key, ExtraArgs))

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: FakeS3()))
    monkeypatch.setenv("BACKUP_S3_BUCKET", "my-bucket")
    result = an.run_daily(DAY, fetch_bars=fake_bars)
    assert uploads == [("my-bucket", "stockfinder/daily/2026-11-12.db.gz", {"ServerSideEncryption": "AES256"})]
    assert result["summary"]["backup_key"] == "stockfinder/daily/2026-11-12.db.gz"
    assert an.already_done(DAY)
    restored = sqlite3.connect(tmp_path / "restored.db")
    assert restored.execute("select count(*) from trade_journal").fetchone()[0] == 4


def test_backup_failure_is_reported_not_raised(monkeypatch):
    seed_day()

    class BrokenS3:
        def upload_file(self, *a, **k):
            raise PermissionError("AccessDenied")

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: BrokenS3()))
    monkeypatch.setenv("BACKUP_S3_BUCKET", "my-bucket")
    result = an.run_daily(DAY, fetch_bars=fake_bars)
    assert "AccessDenied" in result["backup_error"] and result["summary"]["trades"] == 1
    assert not an.already_done(DAY)


def test_daily_job_due_once_after_close():
    hours = (time(9, 30), time(16, 0))
    assert not an.daily_job_due(et(16, 15), hours, None)
    assert an.daily_job_due(et(16, 20), hours, None)
    assert not an.daily_job_due(et(16, 25), hours, DAY)
    assert not an.daily_job_due(et(16, 25), None, None)                       # holiday
    assert an.daily_job_due(et(13, 20), (time(9, 30), time(13, 0)), None)     # early close
