"""Universe discovery (Alpaca → Yahoo → watchlist), quote pre-filter, news tagging."""
from __future__ import annotations

from datetime import datetime

import pytest

from api import universe
from api.alpaca import news_by_symbol, tag_catalysts
from api.daily_picks import ET

NOW = datetime(2026, 11, 11, 12, 0, tzinfo=ET)
NOW_EPOCH = NOW.timestamp()
WATCHLIST = [{"symbol": "NVDA", "tier": "S", "tier_weight": 4}]


def q(last=50.0, vol=2e6, type_="stock", desc="Some Corp", age_s=5, prevclose=48.0):
    return {"last": last, "volume": vol, "type": type_, "description": desc,
            "bid": last - 0.01, "ask": last, "prevclose": prevclose,
            "trade_date": (NOW_EPOCH - age_s) * 1000}


def disc(*symbols):
    d = universe.Discovery(source="alpaca")
    for s in symbols:
        d.add(s, "top gainer")
    return d


# ── Pre-filter ────────────────────────────────────────────────────────────────

def run(d, quotes, phase="open", **kw):
    return universe.prefilter(d, quotes, phase=phase, max_price=150.0, now_epoch=NOW_EPOCH, **kw)


def test_prefilter_drops_etfs_warrants_and_bad_prices():
    quotes = {
        "GOOD": q(),
        "SOXL": q(type_="etf", desc="Direxion Daily Semiconductor Bull 3X ETF"),
        "GTERW": q(desc="Globa Terra Acquisition Corporation - Warrants"),
        "COPL.WS": q(),
        "PENNY": q(last=2.45),
        "PRICY": q(last=900.0),
    }
    keep, reasons = run(disc(*quotes, "NOQUOTE"), quotes)
    assert keep == ["GOOD"]
    assert reasons["not a common stock (etf)"] == 1
    assert reasons["warrant / unit / right / preferred"] == 2
    assert reasons["price under $5"] == 1 and reasons["price over $150"] == 1
    assert reasons["no quote"] == 1


def test_prefilter_drops_otc_listings():
    quotes = {"LIST": {**q(), "exch": "Q"}, "OTCQ": {**q(), "exch": "V"}, "OTBB": {**q(), "exch": "U"}}
    keep, reasons = run(disc(*quotes), quotes)
    assert keep == ["LIST"] and reasons["OTC listing"] == 2


def test_share_class_symbols_are_kept():
    keep, _ = run(disc("BRK.B"), {"BRK.B": q(last=140.0, desc="Berkshire Hathaway Inc Class B")})
    assert keep == ["BRK.B"]


def test_stale_or_thin_names_dropped_only_while_open():
    quotes = {"HALT": q(age_s=3600), "THIN": q(vol=10_000)}
    keep, reasons = run(disc(*quotes), quotes, phase="open")
    assert keep == [] and reasons["stale last trade (halted?)"] == 1
    assert reasons["thin dollar volume today"] == 1
    keep, _ = run(disc(*quotes), quotes, phase="premarket")
    assert set(keep) == {"HALT", "THIN"}


def test_prefilter_orders_by_activity_and_caps():
    quotes = {f"S{i}": q(vol=1e6 * (i + 6)) for i in range(5)}
    keep, reasons = run(disc(*quotes), quotes, max_candidates=3)
    assert keep == ["S4", "S3", "S2"]
    assert reasons["outside top candidates by activity"] == 2


def test_premarket_orders_by_gap():
    quotes = {"SMALL": q(last=50, prevclose=49.5), "BIG": q(last=60, prevclose=50)}
    keep, _ = run(disc(*quotes), quotes, phase="premarket")
    assert keep == ["BIG", "SMALL"]


# ── Discovery and fallbacks ───────────────────────────────────────────────────

class FakeAlpaca:
    def __init__(self, updated="2026-11-11T17:06:00.113229578Z", fail=False):
        self.updated, self.fail = updated, fail

    def most_actives(self, by="volume", top=100):
        if self.fail:
            raise RuntimeError("403")
        sym = "AAA" if by == "volume" else "BBB"
        return [{"symbol": sym}, {"symbol": "CCC"}], self.updated

    def movers(self, top=50):
        return [{"symbol": "CCC"}], [{"symbol": "DDD"}], self.updated


def test_alpaca_sources_are_merged_per_symbol():
    d = universe.discover(FakeAlpaca(), WATCHLIST, NOW)
    assert d.source == "alpaca" and d.note is None
    assert d.symbols["CCC"] == ["most active (volume)", "most active (trades)", "top gainer"]
    assert d.symbols["DDD"] == ["top loser"]


def test_previous_session_screener_is_flagged():
    d = universe.discover(FakeAlpaca(updated="2026-11-10T20:59:00.1Z"), WATCHLIST, NOW)
    assert "previous session" in d.note


def test_falls_back_to_yahoo_then_watchlist(monkeypatch):
    yahoo = universe.Discovery(source="yahoo")
    yahoo.add("YYY", "most active")
    monkeypatch.setattr(universe, "from_yahoo", lambda: yahoo)
    d = universe.discover(FakeAlpaca(fail=True), WATCHLIST, NOW)
    assert d.source == "yahoo" and "alpaca: RuntimeError" in d.note

    def boom():
        raise ConnectionError("rate limited")
    monkeypatch.setattr(universe, "from_yahoo", boom)
    d = universe.discover(None, WATCHLIST, NOW)
    assert d.source == "watchlist" and list(d.symbols) == ["NVDA"]


def test_parse_alpaca_nanosecond_timestamps():
    t = universe.parse_utc("2026-11-11T17:06:00.113229578Z")
    assert t is not None and t.hour == 17 and t.minute == 6


# ── News tagging ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("headline,tags", [
    ("CoreWeave's 168% Q3 Revenue Growth Splits Analysts", ["earnings"]),
    ("BMO Capital Adjusts Price Target on Occidental Petroleum to $65", ["analyst"]),
    ("Acme to Acquire Widget Co in $2B Deal", ["m&a"]),
    ("FDA Approves Drug X for Phase 3 Expansion", ["fda/clinical"]),
    ("12 Information Technology Stocks Moving In Wednesday's Session", []),
])
def test_catalyst_tags(headline, tags):
    assert tag_catalysts(headline) == tags


def test_news_grouped_by_tagged_symbol():
    articles = [
        {"headline": "Intel jumps", "symbols": ["CRWV", "INTC"], "created_at": "t1", "url": "u1"},
        {"headline": "CoreWeave Q3 results", "symbols": ["CRWV"], "created_at": "t2", "url": "u2"},
    ]
    out = news_by_symbol(articles, ["CRWV", "INTC"], per_symbol=1)
    assert [n["title"] for n in out["CRWV"]] == ["Intel jumps"]
    assert [n["title"] for n in out["INTC"]] == ["Intel jumps"]
    assert out["CRWV"][0]["tagged_symbols"] == 2


# ── Pre-market gappers ────────────────────────────────────────────────────────

PRE = datetime(2026, 11, 11, 8, 45, tzinfo=ET)


class FakeSnapAlpaca(FakeAlpaca):
    def snapshots(self, symbols, feed="iex"):
        def snap(price, trade_day="2026-11-11", daily_day="2026-11-10", daily_close=100.0):
            return {"latestTrade": {"t": f"{trade_day}T13:40:00.5Z", "p": price},
                    "dailyBar": {"t": f"{daily_day}T05:00:00Z", "c": daily_close},
                    "prevDailyBar": {"t": "2026-11-09T05:00:00Z", "c": 90.0}}
        data = {
            "BIGUP": snap(112.0),                                   # +12%
            "SMALL": snap(101.0),                                   # +1%
            "BIGDN": snap(92.0),                                    # -8%
            "STALE": snap(150.0, trade_day="2026-11-10"),           # no trade today
            "TODAYBAR": snap(99.0, daily_day="2026-11-11", daily_close=95.0),  # ref = prevDailyBar 90 → +10%
        }
        return {s: data[s] for s in symbols if s in data}


def test_premarket_gappers_ranked_by_gap_from_last_close():
    d = universe.premarket_gappers(FakeSnapAlpaca(), ["BIGUP", "SMALL", "BIGDN", "STALE", "TODAYBAR"], PRE, top=3)
    assert list(d.symbols) == ["BIGUP", "TODAYBAR", "BIGDN"]
    assert d.prices["BIGUP"] == 112.0


def test_premarket_discovery_adds_gappers_to_prior_session_lists(monkeypatch):
    monkeypatch.setattr(universe, "scan_symbols", lambda extra: ["BIGUP", "SMALL"] + extra)
    d = universe.discover(FakeSnapAlpaca(updated="2026-11-10T20:59:00Z"), WATCHLIST, PRE)
    assert d.symbols["BIGUP"] == ["pre-market gapper"]
    assert "top gainer (prev session)" in d.symbols["CCC"]
    assert "Pre-market" in d.note
