"""/picks/daily end to end over fake Alpaca, Tradier, bars and news providers."""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest
import requests
from fastapi.testclient import TestClient

import api.main as main_mod
from api import daily_picks as dp
from api import news, picks_service, universe

ET = dp.ET
NOW = datetime(2026, 11, 11, 10, 0, 30, tzinfo=ET)        # Wednesday, 10:00 bar still forming
PRE = datetime(2026, 11, 11, 8, 45, tzinfo=ET)


# ── Fakes ────────────────────────────────────────────────────────────────────

class TradierMarketProvider:  # name matters: build_snapshot checks for Tradier-grade quotes
    def __init__(self, quotes):
        self.quotes = quotes

    def fetch_batch_quotes(self, symbols):
        return {s: dict(self.quotes[s]) for s in symbols if s in self.quotes}


class FakeAlpaca:
    def __init__(self, updated, fail_status=None, gaps=None):
        self.updated, self.fail_status, self.gaps = updated, fail_status, gaps or {}

    def _maybe_fail(self):
        if self.fail_status:
            resp = requests.Response()
            resp.status_code = self.fail_status
            raise requests.HTTPError(f"{self.fail_status} for url https://example/?secret=x", response=resp)

    def most_actives(self, by="volume", top=100):
        self._maybe_fail()
        return [{"symbol": "SETUP"}, {"symbol": "WATCH"}, {"symbol": "SOXL"}], self.updated

    def movers(self, top=50):
        self._maybe_fail()
        return [{"symbol": "NOQUOTE"}], [], self.updated

    def snapshots(self, symbols, feed="iex"):
        return {s: {"latestTrade": {"t": "2026-11-11T13:40:00.1Z", "p": p},
                    "dailyBar": {"t": "2026-11-10T05:00:00Z", "c": 50.0}} for s, p in self.gaps.items()
                if s in symbols}


def quote(sym, last, now, type_="stock"):
    return {"symbol": sym, "type": type_, "description": f"{sym} Corp", "last": last, "bid": last - 0.01,
            "ask": last, "volume": 2e6, "prevclose": 50.0, "trade_date": now.timestamp() * 1000}


def daily_frame(now):
    idx = pd.bdate_range(end=(now - timedelta(days=1)).date(), periods=40)
    return pd.DataFrame({"Open": 50.0, "High": 51.0, "Low": 49.0, "Close": 50.0, "Volume": 5e6}, index=idx)


def intraday_frame(now, today_closes, today_vols, prior_vol=10_000.0):
    frames = []
    for d in pd.bdate_range(end=(now - timedelta(days=1)).date(), periods=14):
        idx = pd.date_range(f"{d.date()} 09:30", f"{d.date()} 15:55", freq="5min")
        frames.append(pd.DataFrame({"Open": 50.0, "High": 50.05, "Low": 49.95, "Close": 50.0,
                                    "Volume": prior_vol}, index=idx))
    idx = pd.date_range(f"{now.date()} 09:30", periods=len(today_closes), freq="5min")
    c = np.asarray(today_closes, dtype=float)
    frames.append(pd.DataFrame({"Open": c, "High": c + 0.05, "Low": c - 0.05, "Close": c,
                                "Volume": today_vols}, index=idx))
    return pd.concat(frames)


@pytest.fixture
def wire(monkeypatch):
    """Patch the data layer; returns a function to run /picks/daily at a fixed time."""
    def run(now, alpaca, quotes, intraday=None, news_ok=True, params="max_picks=5"):
        class FixedDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now

        monkeypatch.setattr(picks_service, "datetime", FixedDT)
        monkeypatch.setattr(main_mod, "_market_provider", lambda: TradierMarketProvider(quotes))
        monkeypatch.setattr(main_mod, "_alpaca", lambda: alpaca)
        monkeypatch.setattr(picks_service, "daily_bars", lambda syms, n, ph: {s: daily_frame(now) for s in syms})
        monkeypatch.setattr(picks_service, "intraday_bars", lambda syms, n: {s: f for s, f in (intraday or {}).items()
                                                                             if s in syms})
        monkeypatch.setattr(picks_service, "_flag_earnings", lambda picks: None)
        monkeypatch.setattr(universe, "scan_symbols", lambda extra: sorted(set(extra) | {"GAPPER"}))
        if news_ok:
            monkeypatch.setattr(news, "headline_providers", lambda a: [
                ("benzinga", lambda s, since: [{"title": f"{s} beats Q3 earnings", "url": f"u/{s}",
                                                "published": "2026-11-11T12:00:00Z", "catalysts": ["earnings"]}])])
            monkeypatch.setenv("SEC_USER_AGENT", "test-app test@example.org")
            monkeypatch.setattr(news, "edgar", lambda: (_ for _ in ()).throw(requests.ConnectionError("down")))
        else:
            monkeypatch.setattr(news, "headline_providers", lambda a: [
                ("finnhub", lambda s, since: (_ for _ in ()).throw(RuntimeError("401")))])
            monkeypatch.delenv("SEC_USER_AGENT", raising=False)
        r = TestClient(main_mod.app).get(f"/picks/daily?{params}")
        assert r.status_code == 200, r.text
        return r.json()
    return run


def open_session_data():
    quotes = {"SETUP": quote("SETUP", 50.40, NOW), "WATCH": quote("WATCH", 50.0, NOW),
              "SOXL": quote("SOXL", 40.0, NOW, type_="etf"), "GAPPER": quote("GAPPER", 55.0, NOW)}
    # SETUP: opening range 49.9–50.2, breakout bar on 3× volume at 9:50 → fresh ORB long
    # WATCH: flat, but heavy volume (higher RVOL, no setup)
    intraday = {
        "SETUP": intraday_frame(NOW, [50.0, 50.1, 50.0, 50.05, 50.4], [15e3, 15e3, 15e3, 15e3, 45e3]),
        "WATCH": intraday_frame(NOW, [50.0, 50.01, 49.99, 50.0, 50.01], [60e3] * 5),
    }
    return quotes, intraday


# ── Scenarios ────────────────────────────────────────────────────────────────

def test_alpaca_discovery_splits_setups_from_watchlist(wire):
    quotes, intraday = open_session_data()
    out = wire(NOW, FakeAlpaca("2026-11-11T14:58:00.123456789Z"), quotes, intraday)
    assert out["phase"] == "open" and out["universe"]["source"] == "alpaca"
    assert [p["symbol"] for p in out["setups"]] == ["SETUP"]
    assert [p["symbol"] for p in out["watchlist"]] == ["WATCH"]
    # Card and plan agree: same direction, same snapshot
    s = out["setups"][0]
    assert s["status"] == "setup_detected" and s["plan"]["direction"] == s["setup"]["direction"] == "long"
    assert s["plan"]["snapshot_at"] == s["snapshot_at"] == out["snapshot_at"]
    # ETF and missing quote were pre-filtered, with reasons
    assert out["universe"]["prefiltered_out"]["not a common stock (etf)"] == 1
    assert out["universe"]["prefiltered_out"]["no quote"] == 1
    # Age is measured from last_updated, not assumed
    assert out["universe"]["age_seconds"] == 150 and out["universe"]["stale"] is False


def test_rvol_ignores_the_forming_bar_at_10_00(wire):
    quotes, intraday = open_session_data()
    out = wire(NOW, FakeAlpaca("2026-11-11T14:58:00Z"), quotes, intraday)
    watch = out["watchlist"][0]
    assert watch["rvol"] == pytest.approx(6.0)   # 5 completed bars × 60k vs 5 × 10k


def test_alpaca_403_falls_back_with_reason(wire, monkeypatch):
    quotes, intraday = open_session_data()
    yahoo = universe.Discovery(source="yahoo")
    yahoo.add("WATCH", "most active")
    monkeypatch.setattr(universe, "from_yahoo", lambda: yahoo)
    out = wire(NOW, FakeAlpaca("x", fail_status=403), quotes, intraday)
    assert out["universe"]["source"] == "yahoo"
    assert out["universe"]["fallback_reasons"] == ["alpaca: HTTPError (HTTP 403)"]
    assert "secret" not in str(out)   # error text (with URLs) never reaches the response


def test_stale_screener_is_flagged(wire):
    quotes, intraday = open_session_data()
    out = wire(NOW, FakeAlpaca("2026-11-11T14:00:00Z"), quotes, intraday)
    assert out["universe"]["stale"] is True and out["universe"]["age_seconds"] == 3630


def test_premarket_overlays_iex_price_into_cards_and_plans(wire):
    quotes = {"GAPPER": quote("GAPPER", 51.0, PRE)}          # Tradier last hasn't moved pre-market
    out = wire(PRE, FakeAlpaca("2026-11-10T20:59:00Z", gaps={"GAPPER": 55.0}), quotes)
    p = out["watchlist"][0]
    assert p["symbol"] == "GAPPER" and p["price"] == 55.0 and p["price_source"] == "iex_premarket"
    assert p["plan"]["pm_price"] == 55.0 and p["status"] == "premarket" and out["setups"] == []
    assert "8:00 ET" in out["universe"]["note"]


def test_news_and_sec_failures_do_not_break_picks(wire):
    quotes, intraday = open_session_data()
    out = wire(NOW, FakeAlpaca("2026-11-11T14:58:00Z"), quotes, intraday, news_ok=False)
    assert out["pick_count"] == 2
    assert out["news_sources"]["filings"] is None and "SEC_USER_AGENT" in out["news_sources"]["filings_unavailable"]
    assert all(p["news"] == [] for p in out["picks"])


def test_sec_error_is_reported_not_raised(wire):
    quotes, intraday = open_session_data()
    out = wire(NOW, FakeAlpaca("2026-11-11T14:58:00Z"), quotes, intraday, news_ok=True)
    assert out["news_sources"]["filings"] is None
    assert "EDGAR error" in out["news_sources"]["filings_unavailable"]
    assert out["setups"][0]["news"][0]["provider"] == "benzinga"
