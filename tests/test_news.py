"""News chain: SEC 8-K catalysts, headline provider fallback, catalyst summary."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from api import news

SINCE = datetime(2026, 11, 10, 0, 0, tzinfo=timezone.utc)

SUBMISSIONS = {"filings": {"recent": {
    "form":               ["8-K", "10-Q", "8-K", "8-K"],
    "acceptanceDateTime": ["2026-11-10T21:05:12.000Z", "2026-11-10T21:30:00.000Z",
                           "2026-09-22T20:17:00.000Z", "2026-11-11T12:00:00.000Z"],
    "items":              ["2.02,9.01", "", "1.01,3.02,9.01", "5.02"],
    "accessionNumber":    ["0001-26-000001", "0001-26-000002", "0001-26-000003", "0001-26-000004"],
    "primaryDocument":    ["ex99.htm", "q.htm", "a.htm", "b.htm"],
}}}


def test_edgar_current_reports_parse_items_and_window():
    out = news.parse_current_reports(SUBMISSIONS, 1234, SINCE)
    assert [f["catalysts"] for f in out] == [["executive change"], ["earnings"]]  # newest first, 10-Q and old 8-K dropped
    earnings = out[1]
    assert earnings["items"] == ["2.02", "9.01"] and earnings["source"] == "sec"
    assert earnings["title"] == "8-K: earnings"
    assert earnings["url"] == "https://www.sec.gov/Archives/edgar/data/1234/000126000001/ex99.htm"
    assert earnings["published"] == "2026-11-10T21:05:12Z"


def test_edgar_window_upper_bound_for_backtests():
    out = news.parse_current_reports(SUBMISSIONS, 1, SINCE, until=datetime(2026, 11, 11, tzinfo=timezone.utc))
    assert [f["catalysts"] for f in out] == [["earnings"]]


def test_first_headlines_falls_through_failures_and_empties():
    calls = []

    def boom(s, since):
        calls.append("boom")
        raise RuntimeError("401")

    def empty(s, since):
        calls.append("empty")
        return []

    def good(s, since):
        calls.append("good")
        return [{"title": "x"}]

    items, name = news.first_headlines("AAA", SINCE, [("a", boom), ("b", empty), ("c", good), ("d", good)])
    assert name == "c" and items == [{"title": "x"}] and calls == ["boom", "empty", "good"]
    assert news.first_headlines("AAA", SINCE, [("a", empty)]) == ([], None)


def test_provider_order_follows_configured_keys(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "k")
    monkeypatch.setenv("TAVILY_API_KEY", "t")
    assert [n for n, _ in news.headline_providers(alpaca=object())] == ["finnhub", "benzinga", "yahoo", "tavily"]
    monkeypatch.delenv("FINNHUB_API_KEY")
    monkeypatch.delenv("TAVILY_API_KEY")
    assert [n for n, _ in news.headline_providers(alpaca=None)] == ["yahoo"]


def test_finnhub_parsing(monkeypatch):
    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return [
                {"datetime": 1794330000, "headline": "Acme Q3 earnings beat", "url": "u1", "source": "Reuters"},
                {"datetime": 1700000000, "headline": "Old story", "url": "u2", "source": "X"},
            ]
    monkeypatch.setattr(news.requests, "get", lambda *a, **k: Resp())
    items = news.finnhub_news("ACME", SINCE, key="k")
    assert [i["title"] for i in items] == ["Acme Q3 earnings beat"]
    assert items[0]["source"] == "reuters" and items[0]["catalysts"] == ["earnings"]


def test_summarize_separates_verified_from_keyword_tags():
    pick = {"filings": [{"catalysts": ["earnings"]}],
            "news": [{"catalysts": ["analyst"]}, {"catalysts": ["earnings"]}]}
    news.summarize(pick)
    assert pick["verified_catalysts"] == ["earnings"]
    assert pick["catalysts"] == ["analyst", "earnings"]


@pytest.mark.parametrize("now,hours", [
    (datetime(2026, 11, 11, 10, tzinfo=timezone.utc), 36),   # Wednesday
    (datetime(2026, 11, 9, 10, tzinfo=timezone.utc), 84),    # Monday: reach back to Friday
])
def test_news_window(now, hours):
    assert (now - news.default_since(now)).total_seconds() == hours * 3600


def test_finnhub_key_never_in_url_or_logs(monkeypatch, caplog):
    seen = {}

    class Resp:
        status_code = 401

        def raise_for_status(self):
            import requests
            err = requests.HTTPError("401 Client Error for url: https://finnhub.io/...")
            err.response = self
            raise err

    def fake_get(url, **kw):
        seen.update(kw)
        return Resp()
    monkeypatch.setattr(news.requests, "get", fake_get)
    monkeypatch.setenv("FINNHUB_API_KEY", "SECRET123")
    providers = [p for p in news.headline_providers(alpaca=None) if p[0] == "finnhub"]
    with caplog.at_level("INFO"):
        assert news.first_headlines("ACME", SINCE, providers) == ([], None)
    assert "SECRET123" not in str(seen.get("params")) and seen["headers"]["X-Finnhub-Token"] == "SECRET123"
    assert "SECRET123" not in caplog.text and "HTTP 401" in caplog.text


@pytest.mark.parametrize("desc,expected", [
    ("The Coca-Cola Company", ["coca cola"]),
    ("Applied Digital Corp", ["applied digital"]),
    ("CoreWeave Inc Class A Common Stock", ["coreweave"]),
    (None, []),
])
def test_company_keywords(desc, expected):
    assert news.company_keywords(desc) == expected


def test_direct_relevance_requires_naming_the_company_or_a_sole_tag():
    names = news.company_keywords("CoreWeave Inc")
    assert news.is_direct({"title": "CoreWeave Posts Upbeat Q3"}, "CRWV", names)
    assert news.is_direct({"title": "Shares of CRWV jump"}, "CRWV", names)
    assert news.is_direct({"title": "Q3 beat", "tagged_symbols": 1}, "CRWV", names)
    assert not news.is_direct({"title": "Nebius Q3 Preview", "tagged_symbols": 2}, "CRWV", names)
    assert not news.is_direct({"title": "Why Micron Stock Popped Today"}, "CRWV", names)  # Finnhub: no tags


def test_merged_headlines_rank_direct_items_first_and_dedupe():
    def a(s, since):
        return [{"title": "Why Micron Stock Popped Today", "url": "u1", "published": "2026-11-11T16:00:00Z",
                 "catalysts": []},
                {"title": "CoreWeave Q3 earnings beat", "url": "u2", "published": "2026-11-11T12:00:00Z",
                 "catalysts": ["earnings"]}]

    def b(s, since):
        return [{"title": "CoreWeave Q3 Earnings Beat!", "url": "u3", "published": "2026-11-11T12:01:00Z",
                 "catalysts": ["earnings"], "tagged_symbols": 1}]  # same headline, different URL → duplicate

    items, used = news.merged_headlines("CRWV", SINCE, [("finnhub", a), ("benzinga", b)], company="CoreWeave Inc")
    assert [i["url"] for i in items] == ["u2", "u1"]
    assert items[0]["direct"] and not items[1]["direct"]
    assert used == ["finnhub"]
