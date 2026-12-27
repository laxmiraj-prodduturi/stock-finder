"""Buy the Dip paper account: the rules, the 15-stock limit, splits."""
from datetime import date

from sqlalchemy.orm import Session

from api import dip_paper as d

FLAT = {"SPY": 500.0, "XLG": 50.0}


def account(universe):
    state = d.new_account("2026-12-28", 500.0, 50.0)
    state["universe"] = universe
    return state


def test_starts_in_spy_when_nothing_has_fallen():
    s = d.step(account(["AAA"]), "2026-12-28", {**FLAT, "AAA": 90.0}, {"AAA": 100.0})
    assert not s["positions"] and s["spy_shares"] == 99          # 10% off is not enough
    assert 49_900 < s["days"][-1]["value"] <= 50_000


def test_buys_a_dip_from_spy_money_and_sells_at_plus_50():
    s = d.step(account(["AAA"]), "2026-12-28", {**FLAT, "AAA": 100.0}, {"AAA": 100.0})
    s = d.step(s, "2026-12-29", {**FLAT, "AAA": 75.0}, {"AAA": 100.0})
    pos = s["positions"]["AAA"]
    assert pos["shares"] == 44 and s["spy_shares"] < 99 and s["cash"] >= 0     # about 1/15 of $50k
    s = d.step(s, "2026-12-30", {**FLAT, "AAA": 112.0}, {"AAA": 112.0})
    assert "AAA" in s["positions"]                                             # +49%
    s = d.step(s, "2026-12-31", {**FLAT, "AAA": 113.0}, {"AAA": 113.0})
    assert not s["positions"] and s["days"][-1]["value"] > 51_000


def test_never_more_than_15_and_deepest_first():
    names = [f"S{i:02d}" for i in range(20)]
    prices = {**FLAT, **{n: 79.0 - i for i, n in enumerate(names)}}
    s = d.step(account(names), "2026-12-28", prices, {n: 100.0 for n in names})
    assert len(s["positions"]) == 15 and set(s["positions"]) == set(names[5:])
    assert s["cash"] >= 0 and s["spy_shares"] >= 0


def test_rebalances_once_in_a_new_quarter():
    s = d.step(account(["AAA"]), "2026-12-28", {**FLAT, "AAA": 75.0}, {"AAA": 100.0})
    s = d.step(s, "2026-12-29", {**FLAT, "AAA": 100.0}, {"AAA": 100.0})
    assert s["positions"]["AAA"]["shares"] == 44                      # same quarter: left to run
    s = d.step(s, "2027-01-04", {**FLAT, "AAA": 100.0}, {"AAA": 100.0})
    pos = s["positions"]["AAA"]
    assert abs(pos["shares"] * 100.0 - d.value(s, {**FLAT, "AAA": 100.0}) / 15) <= 100    # trimmed
    s = d.step(s, "2027-01-05", {**FLAT, "AAA": 90.0}, {"AAA": 100.0})
    assert s["positions"]["AAA"]["shares"] == pos["shares"]
    trimmed = pos["shares"]
    s = d.step(s, "2027-04-01", {**FLAT, "AAA": 60.0}, {"AAA": 100.0})
    assert s["positions"]["AAA"]["shares"] > trimmed and s["cash"] >= 0              # topped up from SPY
    assert 60.0 < s["positions"]["AAA"]["cost"] < 75.1


def test_one_weekly_note(monkeypatch):
    d.init(), d.selloff.init()
    asked = []
    monkeypatch.setattr(d.ai_notes, "weekly", lambda facts: asked.append(facts) or "Flat week.")
    s = d.step(account(["AAA"]), "2026-12-28", {**FLAT, "AAA": 90.0}, {"AAA": 100.0})
    for day in (date(2026, 12, 28), date(2026, 12, 29)):
        d.add_weekly_note(s, day)
    assert len(asked) == 1 and d.load()["note"]["text"] == "Flat week."


def test_split_adjusts_shares_and_cost_once():
    s = account(["AAA"])
    s["positions"]["AAA"] = {"shares": 10, "cost": 100.0, "last": 100.0, "date": "2026-12-28"}
    for _ in range(2):
        d.apply_splits(s, {"AAA": [("2020-01-01", 4.0), ("2027-01-05", 2.0)]})
    assert s["positions"]["AAA"]["shares"] == 20 and s["positions"]["AAA"]["cost"] == 50.0


def test_saved_account_is_summarised():
    d.init(), d.selloff.init()
    with Session(d.database.engine) as session:
        session.query(d.DipAccount).delete()
        session.commit()
    assert d.summary()["started"] is False
    d.save(d.step(account(["AAA"]), "2026-12-28", {**FLAT, "AAA": 70.0}, {"AAA": 100.0}))
    out = d.summary()
    assert out["positions"][0]["symbol"] == "AAA" and out["xlg_return_pct"] == 0.0
    assert d.run.__doc__
