"""Point-in-time rules for backtest fundamentals: nothing filed later may be seen."""
from research import fundamentals as f


def test_known_at_hides_later_filings_and_restatements():
    rows = [["2018-12-31", "2019-02-15", 100, 0],
            ["2019-12-31", "2020-02-15", 120, 0],
            ["2018-12-31", "2020-02-15", 90, 0]]          # restated in the next year's filing
    assert f.known_at(rows, "2019-02-15") == []           # filed that day: not yet usable
    assert f.known_at(rows, "2020-01-01") == [("2018-12-31", 100)]
    assert f.known_at(rows, "2020-03-01") == [("2019-12-31", 120), ("2018-12-31", 90)]
    assert f.known_at(rows, "2022-01-01") == []           # too old to count as current


def test_known_at_prefers_the_better_tag():
    rows = [["2019-12-31", "2020-02-15", 5, 1], ["2019-12-31", "2020-02-15", 7, 0]]
    assert f.known_at(rows, "2020-03-01") == [("2019-12-31", 7)]


def test_slim_keeps_only_full_year_figures():
    def fact(start, val):
        return {"start": start, "end": "2019-12-31", "filed": "2020-02-15", "val": val}
    facts = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [fact("2019-01-01", 40), fact("2019-10-01", 9)]}}}}}
    assert f.slim(facts)["net_income"] == [["2019-12-31", "2020-02-15", 40, 0]]


def test_cik_comes_from_the_row_of_its_ticker():
    text = "{|\n! Symbol !! CIK\n|-\n| {{NyseSymbol|MMM}} || 3M || 0000066740\n|-\n| ABT || Abbott || 0000001800\n|}"
    assert f.ciks_in_table(text) == {"MMM": "0000066740", "ABT": "0000001800"}


def test_a_thin_month_uses_the_one_before():
    from research.fundamentals import fill_thin_months
    full = {f"S{i}": str(i) for i in range(450)}
    out = fill_thin_months({"2019-02": {"A": "1"}, "2019-01": full})
    assert out["2019-02"] == full
