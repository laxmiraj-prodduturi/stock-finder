"""Research check: veto only, reports stored and reused, never past the budget."""
from datetime import date

from sqlalchemy.orm import Session

from api import dip_paper as d, dip_research as r

TODAY = date(2026, 12, 28)


def fresh(monkeypatch, verdicts, cost=0.3):
    r.init()
    with Session(r.database.engine) as s:
        s.query(r.DipReport).delete()
        s.commit()
    asked = []

    def ask(prompt):
        sym = prompt.split("US stock ")[1].split()[0]
        asked.append(sym)
        if verdicts[sym] is None:
            return None, cost, "boom"
        return {"verdict": verdicts[sym], "summary": "s", "why_it_fell": "w", "in_favour": [], "against": [],
                "sources": [{"title": "ok", "url": "https://x.test"}, {"title": "bad", "url": "javascript:1"}]}, cost, None

    monkeypatch.setattr(r, "_ask", ask)
    return asked


def test_report_is_stored_reused_and_bad_links_dropped(monkeypatch):
    asked = fresh(monkeypatch, {"AAA": "buy"})
    first = r.research("AAA", 30, 70.0, TODAY)
    assert r.research("AAA", 30, 70.0, date(2027, 1, 5))["verdict"] == "buy" and asked == ["AAA"]
    assert [x["title"] for x in first["sources"]] == ["ok"] and r.spent() == 0.3
    r.research("AAA", 30, 70.0, date(2027, 4, 5))
    assert asked == ["AAA", "AAA"]                                    # refreshed after 90 days


def test_stops_at_the_budget_and_counts_failures(monkeypatch):
    asked = fresh(monkeypatch, {"AAA": None, "BBB": "buy", "CCC": "buy"}, cost=0.6)
    monkeypatch.setenv("RESEARCH_BUDGET_USD", "2")
    assert r.research("AAA", 30, 70.0, TODAY) is None and r.spent() == 0.6
    assert r.research("AAA", 30, 70.0, TODAY) is None and asked == ["AAA"]     # once a day
    r.research("BBB", 30, 70.0, TODAY)
    assert r.research("CCC", 30, 70.0, TODAY) is None and asked == ["AAA", "BBB"]


def test_skip_keeps_a_stock_out_and_failure_waits(monkeypatch):
    fresh(monkeypatch, {"AAA": "skip", "BBB": "unclear", "CCC": None})
    state = d.new_account("2026-12-28", 500.0, 50.0)
    state["universe"] = ["AAA", "BBB", "CCC"]
    prices = {"SPY": 500.0, "XLG": 50.0, "AAA": 50.0, "BBB": 60.0, "CCC": 70.0}
    highs = {"AAA": 100.0, "BBB": 100.0, "CCC": 100.0}
    allow, veto = d.review(state, TODAY, prices, highs)
    assert allow == {"BBB"} and veto == {"AAA"}
    s = d.step(state, "2026-12-28", prices, highs, allow=allow, veto=veto)
    assert list(s["positions"]) == ["BBB"]
