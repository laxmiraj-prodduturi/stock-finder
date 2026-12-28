"""Stock rankings: order, and what is reported as changed."""
from sqlalchemy.orm import Session

from api import rankings as r


def metrics(good):
    base = {"momentum": good, "trend": good, "operating_return": good, "cash_return": good,
            "cash_backing": good, "growth": good, "earnings_yield": good, "cash_yield": good}
    return base


def test_best_numbers_rank_first_and_thin_data_is_left_out():
    rows = r.rank({"LOW": metrics(1.0), "HIGH": metrics(3.0), "MID": metrics(2.0), "THIN": {"momentum": 9.0}})
    assert [x["symbol"] for x in rows] == ["HIGH", "MID", "LOW"] and rows[0]["value"] == 100


def test_shows_what_changed():
    r.init()
    with Session(r.database.engine) as s:
        s.query(r.RankStore).delete()
        s.commit()
    names = [f"S{i:02d}" for i in range(12)]
    snap = lambda day, order: {"date": day, "rows": [{"symbol": n, "rank": i + 1} for i, n in enumerate(order)]}  # noqa: E731
    r._put("day:2026-12-24", snap("2026-12-24", names))
    r._put("day:2026-12-28", snap("2026-12-28", ["S11"] + names[:11]))
    out = r.summary()
    assert out["entered"] == ["S11"] and out["left"] == ["S09"]
    assert out["rows"][0]["change"] == 11 and out["rows"][1]["change"] == -1
    assert out["rows"][1]["days_in_top"] == 2 and out["climbers"][0]["symbol"] == "S11"
    with Session(r.database.engine) as s:
        s.query(r.RankStore).delete()
        s.commit()
