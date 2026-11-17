"""Trade research: sizing in code, Claude loop handling, order guards. No real Claude, broker or web."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.trade_research import paper, research, router, service, store


@pytest.fixture(autouse=True)
def _tables():
    store.init()
    paper.init()


CANDS = [{"symbol": "NVDA", "rating": "Buy", "drawdown": 0.31}, {"symbol": "ISRG", "rating": "Buy", "drawdown": 0.27}]
ACCT = {"settled_cash": 20000.0, "settled_cash_note": "cash", "total_value": 100000.0, "account_type": "cash",
        "holdings": [{"symbol": "NVDA", "quantity": 10, "value": 1660.0, "cost_basis": 1500.0, "price": 166.0},
                     {"symbol": "EXLS", "quantity": 100, "value": 4310.0, "cost_basis": 3000.0, "price": 43.1}],
        "broker_mode": "sandbox", "unsettled_funds": 0}
QUOTES = {"NVDA": {"price": 166.0, "as_of": "2026-11-13T15:00:00+00:00"},
          "EXLS": {"price": 43.1, "as_of": "2026-11-13T15:00:00+00:00"}}
REVIEWS = [{"symbol": "EXLS", "label": "sell", "reason": "new 52-week high"}]


def proposal(action="BUY", ticker="NVDA", limit=164.0, sells=None):
    s = {k: 7 for k in research.WEIGHTS}
    return {
        "research_timestamp": "2026-11-13 10:30 ET", "rating_check": "app rules",
        "decision": {"action": action, "ticker": ticker, "summary": "x", "what_would_change_it": "y"},
        "comparison": [{"symbol": "NVDA", "scores": s, "score_notes": "", "key_strength": "", "key_risk": "",
                        "data_gaps": ""}],
        "thesis": ["a", "b", "c"],
        "valuation": {"horizon": "3–5 years", "scenarios": [], "priced_in": ""},
        "purchase_plan": {"entry_low": 155, "entry_high": 168, "limit_price": limit, "rationale": ""},
        "risks": {"strongest_bear_case": "", "invalidation_triggers": []}, "monitoring": [],
        "sell_reviews": sells or [], "facts_vs_assumptions": {"verified_facts": [], "estimates": [], "assumptions": []},
        "data_gaps": [], "sources": [],
    }


# ── sizing ───────────────────────────────────────────────────────────────────

def test_sizing_is_ten_percent_of_settled_cash_in_whole_shares():
    sz = service.size(proposal(), ACCT, QUOTES, CANDS, [])
    b = sz["buy"]
    assert sz["budget"] == 2000.0
    assert b["shares"] == 12                     # floor(2000 / 164)
    assert b["estimated_cost"] == 1968.0 and b["unspent"] == 32.0 and b["cash_after"] == 18032.0
    assert b["position_pct_after"] == pytest.approx((1660 + 1968) / 100000 * 100, abs=0.01)  # includes shares owned
    assert b["already_owned_shares"] == 10


def test_weighted_score_uses_prompt_weights():
    assert service.weighted({k: 10 for k in research.WEIGHTS}) == 100
    assert service.weighted({"quality": 10}) == 20
    assert service.weighted({"quality": 99}) == 20  # capped at 10


@pytest.mark.parametrize("kw,note", [
    ({"ticker": "TSLA"}, "not a candidate"),
    ({"limit": 0}, "No valid limit price"),
])
def test_invalid_buy_becomes_wait(kw, note):
    p = proposal(**kw)
    sz = service.size(p, ACCT, QUOTES, CANDS, [])
    assert p["decision"]["action"] == "WAIT" and sz["buy"] is None
    assert any(note in n for n in sz["notes"])


def test_budget_below_one_share_orders_nothing():
    poor = {**ACCT, "settled_cash": 1000.0}
    sz = service.size(proposal(), poor, QUOTES, CANDS, [])
    assert sz["buy"]["shares"] == 0 and any("less than one share" in n for n in sz["notes"])


def test_limit_far_above_price_is_flagged():
    sz = service.size(proposal(limit=180.0), ACCT, QUOTES, CANDS, [])
    assert any("above the current price" in n for n in sz["notes"])


def test_sell_reviews_only_for_flagged_holdings_and_never_more_than_held():
    sells = [{"symbol": "EXLS", "action": "TRIM", "trim_fraction": 0.333, "limit_price": 44.0, "reasoning": "r"},
             {"symbol": "NVDA", "action": "SELL", "trim_fraction": 1, "limit_price": 170.0, "reasoning": "r"}]
    sz = service.size(proposal(sells=sells), ACCT, QUOTES, CANDS, REVIEWS)
    assert [s["symbol"] for s in sz["sells"]] == ["EXLS"]
    assert sz["sells"][0]["shares"] == 33
    assert any("Ignored a sell review for NVDA" in n for n in sz["notes"])


# ── Claude loop ──────────────────────────────────────────────────────────────

def _resp(stop, blocks):
    usage = SimpleNamespace(input_tokens=1000, output_tokens=200, server_tool_use=SimpleNamespace(web_search_requests=2))
    return SimpleNamespace(stop_reason=stop, content=blocks, usage=usage, model="claude-opus-5-5")


class FakeStream:
    def __init__(self, r): self.r = r
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get_final_message(self): return self.r


class FakeClient:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})
        return FakeStream(self.responses.pop(0))


def test_loop_resumes_paused_turn_then_takes_the_proposal(monkeypatch):
    text = SimpleNamespace(type="text", text="searching")
    tool = SimpleNamespace(type="tool_use", name="submit_proposal", input=proposal())
    fake = FakeClient([_resp("pause_turn", [text]), _resp("tool_use", [tool])])
    monkeypatch.setattr(research, "_get_client", lambda: fake)
    out, usage = research.run("go")
    assert out["decision"]["ticker"] == "NVDA"
    assert usage["turns"] == 2 and usage["web_searches"] == 4 and usage["est_cost_usd"] > 0
    second = fake.calls[1]["messages"]
    assert second[-1]["role"] == "assistant"  # paused turn sent back as is, no extra user message
    assert fake.calls[0]["fallbacks"] == "default" and any(t["type"] == "web_search_20260209" for t in fake.calls[0]["tools"])


def test_loop_reminds_once_then_fails(monkeypatch):
    text = SimpleNamespace(type="text", text="done")
    fake = FakeClient([_resp("end_turn", [text]), _resp("end_turn", [text])])
    monkeypatch.setattr(research, "_get_client", lambda: fake)
    with pytest.raises(RuntimeError, match="without a proposal"):
        research.run("go")
    assert "submit_proposal" in fake.calls[1]["messages"][-1]["content"]


def test_loop_raises_on_refusal(monkeypatch):
    monkeypatch.setattr(research, "_get_client", lambda: FakeClient([_resp("refusal", [])]))
    with pytest.raises(RuntimeError, match="refusal"):
        research.run("go")


def test_tool_input_without_a_decision_is_rejected(monkeypatch):
    tool = SimpleNamespace(type="tool_use", name="submit_proposal", input={"thesis": ["a"]})
    monkeypatch.setattr(research, "_get_client", lambda: FakeClient([_resp("tool_use", [tool])]))
    with pytest.raises(ValueError, match="valid decision"):
        research.run("go")


def test_submit_tool_is_not_strict():
    # A strict grammar this large is refused by the API ("compiled grammar is too large")
    assert "strict" not in research.SUBMIT_TOOL


def test_normalize_repairs_a_loose_proposal():
    raw = {"decision": {"action": "buy", "ticker": "nvda"},
           "comparison": [{"symbol": "nvda", "scores": {"quality": "8", "valuation": 14}}, "junk"],
           "purchase_plan": {"limit_price": "$164.50"}, "thesis": "one reason",
           "sell_reviews": [{"symbol": "exls", "action": "dump"}], "sources": [{"title": "no url"}]}
    p = research.normalize(raw)
    assert p["decision"] == {"action": "BUY", "ticker": "NVDA", "summary": "", "what_would_change_it": ""}
    assert p["comparison"][0]["scores"]["quality"] == 8 and p["comparison"][0]["scores"]["valuation"] == 10
    assert p["purchase_plan"]["limit_price"] == 164.5 and p["thesis"] == ["one reason"]
    assert p["sell_reviews"][0]["action"] == "HOLD"   # unknown action falls back to the safe one
    assert p["sources"] == [] and p["risks"]["invalidation_triggers"] == []


# ── run + orders ─────────────────────────────────────────────────────────────

@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("TRADE_RESEARCH_MODE", "live")  # these tests exercise the broker path
    monkeypatch.setenv("TRADE_RESEARCH_ENGINE", "claude")  # these tests exercise the Claude path
    monkeypatch.setattr(service, "candidates",
                        lambda limit=None: (CANDS, {"assigned_by": "app", "label_date": "2026-11-12"}))
    monkeypatch.setattr(service, "account", lambda: ACCT)
    monkeypatch.setattr(service, "label_rows", lambda: ("2026-11-12", [{"symbol": "EXLS", "label": "sell",
                                                                         "reason": "new high", "price": 43.1}]))
    monkeypatch.setattr(service, "_quotes", lambda syms: {s: QUOTES[s] for s in syms if s in QUOTES})
    sent = {}
    monkeypatch.setattr(research, "run", lambda msg, on_turn=None: (sent.setdefault("msg", msg) and None) or (
        proposal(sells=[{"symbol": "EXLS", "action": "SELL", "trim_fraction": 1, "limit_price": 44.0, "reasoning": "r"}]),
        {"model": "claude-opus-5-5", "est_cost_usd": 1.2, "web_searches": 9}))
    orders = []

    class FakeProvider:
        def place_equity_limit_order(self, **kw):
            orders.append(kw)
            return {"order": {"id": 777, "status": "ok"}}
    monkeypatch.setattr(service, "_trading", lambda: FakeProvider())
    return {"sent": sent, "orders": orders}


def test_research_run_stores_a_sized_proposal(world):
    out = service.run({"horizon": "3–5 years", "risk": "moderate"})
    p = store.get(out["id"])
    assert p["status"] == "ready" and p["decision"] == "BUY" and p["ticker"] == "NVDA"
    assert p["sizing"]["buy"]["shares"] == 12 and p["sizing"]["sells"][0]["shares"] == 100
    msg = world["sent"]["msg"]
    assert "Investment budget (10%): $2,000.00" in msg and "HOLDINGS TO REVIEW" in msg and "EXLS" in msg


def test_order_sends_exactly_the_proposal(world):
    pid = service.run({})["id"]
    rec = service.order(pid, "NVDA", "buy", preview=True)
    sent = world["orders"][-1]
    assert sent["symbol"] == "NVDA" and sent["side"] == "buy" and sent["quantity"] == 12
    assert str(sent["price"]) == "164.0" and sent["preview"] is True and rec["order_id"] == 777
    service.order(pid, "NVDA", "buy", preview=False)
    assert store.get(pid)["orders"][0]["order_id"] == 777
    with pytest.raises(service.OrderRefused, match="already placed"):
        service.order(pid, "NVDA", "buy", preview=False)


def test_order_guards(world, monkeypatch):
    pid = service.run({})["id"]
    with pytest.raises(service.OrderRefused, match="does not recommend buying ISRG"):
        service.order(pid, "ISRG", "buy", preview=True)
    with pytest.raises(service.OrderRefused, match="does not recommend selling NVDA"):
        service.order(pid, "NVDA", "sell", preview=True)
    # price moved more than 5%
    monkeypatch.setattr(service, "_quotes", lambda syms: {"NVDA": {"price": 180.0}})
    with pytest.raises(service.OrderRefused, match="price moved"):
        service.order(pid, "NVDA", "buy", preview=True)
    monkeypatch.setattr(service, "_quotes", lambda syms: {s: QUOTES[s] for s in syms if s in QUOTES})
    # cash spent elsewhere
    monkeypatch.setattr(service, "account", lambda: {**ACCT, "settled_cash": 500.0})
    with pytest.raises(service.OrderRefused, match="settled cash is now"):
        service.order(pid, "NVDA", "buy", preview=True)
    monkeypatch.setattr(service, "account", lambda: ACCT)
    # kill switch
    from api.database import risk_control_set
    risk_control_set("kill_switch", True, "test halt")
    with pytest.raises(service.OrderRefused, match="kill switch"):
        service.order(pid, "NVDA", "buy", preview=True)
    risk_control_set("kill_switch", False)
    # stale proposal
    from sqlalchemy import update
    from api import database
    with database.engine.begin() as c:
        c.execute(update(store.TradeProposal).values(created_at=datetime.utcnow() - timedelta(days=3)))
    with pytest.raises(service.OrderRefused, match="48 hours"):
        service.order(pid, "NVDA", "buy", preview=True)
    assert world["orders"] == []  # nothing reached the broker


def test_sell_order_for_flagged_holding(world):
    pid = service.run({})["id"]
    service.order(pid, "EXLS", "sell", preview=True)
    assert world["orders"][-1]["side"] == "sell" and world["orders"][-1]["quantity"] == 100


def test_daily_run_limit(world, monkeypatch):
    monkeypatch.setenv("TRADE_RESEARCH_MAX_RUNS_PER_DAY", "1")
    service.run({})
    assert "daily limit" in service.start({})["detail"]


def test_failed_runs_count_toward_daily_limit(world, monkeypatch):
    # a run that fails mid-research has already paid for Claude; it must not be retried forever
    monkeypatch.setenv("TRADE_RESEARCH_MAX_RUNS_PER_DAY", "2")

    def boom(msg, on_turn=None):
        raise RuntimeError("model stopped: max_tokens")
    monkeypatch.setattr(research, "run", boom)
    assert service.run({})["status"] == "failed"
    assert service.run({})["status"] == "failed"
    assert "daily limit" in service.start({})["detail"]


def test_endpoints(world):
    pid = service.run({})["id"]
    app = FastAPI()
    app.include_router(router.router)
    c = TestClient(app)
    assert c.get("/trade-research/inputs").json()["budget"] == 2000.0
    assert c.get(f"/trade-research/proposals/{pid}").json()["ticker"] == "NVDA"
    r = c.post(f"/trade-research/proposals/{pid}/order", json={"symbol": "ISRG", "side": "buy"})
    assert r.status_code == 400 and "does not recommend" in r.json()["detail"]



# ── paper account ────────────────────────────────────────────────────────────

from datetime import date, timezone

MON_11AM = datetime(2026, 11, 16, 16, 0, tzinfo=timezone.utc)   # Monday 11:00 ET, market open


@pytest.fixture
def market(monkeypatch):
    prices = {"SPY": 600.0, "NVDA": 166.0}
    monkeypatch.delenv("TRADE_RESEARCH_MODE", raising=False)
    monkeypatch.setattr(paper, "_quotes", lambda syms: {s: {"price": prices[s]} for s in syms if s in prices})
    monkeypatch.setattr(paper, "_market_open", lambda now=None: True)
    monkeypatch.setattr(paper, "_today", lambda: date(2026, 11, 16))
    monkeypatch.setattr(paper, "_next_trading_day", lambda d: d + timedelta(days=1))
    return prices


def test_paper_is_the_default_mode(monkeypatch):
    monkeypatch.delenv("TRADE_RESEARCH_MODE", raising=False)
    assert paper.mode() == "paper" and service.broker_mode() == "paper"
    monkeypatch.setenv("TRADE_RESEARCH_MODE", "live")
    assert paper.mode() == "live"


def test_paper_account_opens_with_25000_and_spy_baseline(market):
    a = paper.account()
    assert a["settled_cash"] == 25000 and a["total_value"] == 25000 and a["holdings"] == []
    assert a["scorecard"]["spy_start"] == 600.0 and a["scorecard"]["test_days"] == 60 and a["scorecard"]["day"] == 1


def test_paper_buy_fills_only_when_price_reaches_limit(market):
    r = paper.place("NVDA", "buy", 10, 160.0, "gtc", 1, now=MON_11AM)   # price 166 > limit 160: waits
    assert r["order"]["status"] == "open"
    assert paper.account()["settled_cash"] == 25000 - 1600              # cash reserved for the open buy
    market["NVDA"] = 159.0
    assert paper.check_fills(MON_11AM)["filled"] == 1
    a = paper.account()
    assert a["holdings"][0]["quantity"] == 10 and a["holdings"][0]["avg_cost"] == 159.0
    assert a["settled_cash"] == 25000 - 1590


def test_paper_day_order_expires_next_day(market):
    paper.place("NVDA", "buy", 10, 150.0, "day", 1, now=MON_11AM)
    tue = MON_11AM + timedelta(days=1)
    assert paper.check_fills(tue)["expired"] == 1
    assert paper.orders()[0]["status"] == "expired" and paper.account()["settled_cash"] == 25000


def test_paper_sale_proceeds_settle_next_trading_day(market, monkeypatch):
    paper.place("NVDA", "buy", 10, 170.0, "day", 1, now=MON_11AM)        # fills at 166
    market["NVDA"] = 180.0
    paper.place("NVDA", "sell", 10, 175.0, "day", 1, now=MON_11AM)       # fills at 180
    a = paper.account()
    assert a["holdings"] == [] and a["total_value"] == 25000 - 1660 + 1800
    assert a["settled_cash"] == 25000 - 1660                            # proceeds not settled yet
    monkeypatch.setattr(paper, "_today", lambda: date(2026, 11, 17))
    assert paper.account()["settled_cash"] == 25000 + 140


def test_paper_refuses_more_than_settled_cash(market):
    with pytest.raises(ValueError, match="settled paper cash"):
        paper.place("NVDA", "buy", 200, 166.0, "day", 1, now=MON_11AM)


def test_paper_scorecard_compares_with_spy(market):
    paper.place("NVDA", "buy", 100, 170.0, "day", 1, now=MON_11AM)       # 16,600 at 166
    market["NVDA"], market["SPY"] = 182.6, 612.0                        # +10% vs SPY +2%
    sc = paper.account()["scorecard"]
    assert sc["return_pct"] == pytest.approx(6.64, abs=0.01) and sc["spy_return_pct"] == 2.0


def test_research_order_in_paper_mode_never_calls_the_broker(world, market, monkeypatch):
    monkeypatch.delenv("TRADE_RESEARCH_MODE", raising=False)
    monkeypatch.setattr(service, "account", paper.account)
    pid = service.run({})["id"]  # sized on the fixture's account; NVDA 12 sh @ 164
    pv = service.order(pid, "NVDA", "buy", preview=True)
    assert pv["broker_mode"] == "paper" and pv["tradier"]["order"]["would_fill_now"] is False
    rec = service.order(pid, "NVDA", "buy", preview=False)
    assert rec["order_id"].startswith("paper-") and world["orders"] == []  # Tradier never called
    with pytest.raises(service.OrderRefused, match="already placed"):
        service.order(pid, "NVDA", "buy", preview=False)
    paper.cancel(int(rec["order_id"][6:]))                              # cancelled → may place again
    assert service.order(pid, "NVDA", "buy", preview=False)["order_id"].startswith("paper-")



def test_cost_controls(monkeypatch):
    monkeypatch.delenv("TRADE_RESEARCH_MODEL", raising=False)
    assert research.model() == "claude-sonnet-5-5"
    tools = {t["name"]: t for t in research._tools()}
    assert tools["web_search"]["max_uses"] == 8
    assert tools["web_fetch"]["max_uses"] == 4 and tools["web_fetch"]["max_content_tokens"] == 6000


def test_only_top_candidates_are_researched(monkeypatch):
    from api.top50 import store as top50
    rows = [{"symbol": f"S{i}", "label": "buy", "on_list": True, "reason": "r"} for i in range(8)]
    rows[7]["label"] = "strong_buy"
    monkeypatch.setattr(service, "label_rows", lambda: ("2026-11-12", rows))
    monkeypatch.setattr(top50, "last_run", lambda status="ok": {"id": 1, "run_date": "2026-11-09"})
    monkeypatch.setattr(top50, "evals", lambda rid, syms: {s: {"ai": {"total": int(s[1:]) * 10}} for s in syms})
    cands, meaning = service.candidates()
    assert [c["symbol"] for c in cands] == ["S7", "S6", "S5", "S4", "S3"]  # strong buy first, then score
    assert meaning["candidates_left_out"] == ["S2", "S1", "S0"]



# ── rules engine ($0, no AI) and the daily automatic paper run ──────────────

@pytest.fixture
def rules_world(world, market, monkeypatch):
    """Paper account, rules engine, NVDA held already, ISRG next in line."""
    monkeypatch.delenv("TRADE_RESEARCH_ENGINE", raising=False)
    monkeypatch.delenv("TRADE_RESEARCH_MODE", raising=False)
    monkeypatch.setattr(service, "account", paper.account)
    monkeypatch.setattr(service, "label_rows", lambda: ("2026-11-12", []))
    market.update(ISRG=500.0)
    monkeypatch.setattr(service, "_quotes", lambda syms: {s: {"price": market[s]} for s in syms if s in market})

    def no_claude(*a, **k):
        raise AssertionError("the rules engine must never call Claude")
    monkeypatch.setattr(research, "run", no_claude)
    return market


def test_rules_is_the_default_engine(monkeypatch):
    monkeypatch.delenv("TRADE_RESEARCH_ENGINE", raising=False)
    assert service.engine() == "rules" and service.engine("claude") == "claude" and service.engine("bogus") == "rules"


def test_rules_buys_the_first_candidate_not_held(rules_world):
    paper.place("NVDA", "buy", 1, 170.0, "gtc", None, now=MON_11AM)  # NVDA now held
    out = service.run({})
    p = store.get(out["id"])
    assert p["status"] == "ready" and p["decision"] == "BUY" and p["ticker"] == "ISRG"
    buy = p["sizing"]["buy"]
    assert buy["limit_price"] == 500.0 and buy["shares"] == math.floor(p["sizing"]["budget"] / 500.0)
    assert "NVDA" in p["proposal"]["decision"]["summary"]                  # says why NVDA was skipped
    assert p["usage"]["engine"] == "rules" and p["usage"]["est_cost_usd"] == 0


def test_rules_skips_stocks_with_an_open_order(rules_world):
    rules_world.update(NVDA=170.0)                                         # above the limit: stays open
    paper.place("NVDA", "buy", 1, 160.0, "day", None, now=MON_11AM)
    assert paper.orders()[0]["status"] == "open"
    p = store.get(service.run({})["id"])
    assert p["ticker"] == "ISRG" and "on order" in p["proposal"]["decision"]["summary"]


def test_rules_waits_when_everything_is_held(rules_world):
    paper.place("NVDA", "buy", 1, 170.0, "gtc", None, now=MON_11AM)
    paper.place("ISRG", "buy", 1, 510.0, "gtc", None, now=MON_11AM)
    p = store.get(service.run({})["id"])
    assert p["decision"] == "WAIT" and "already held or on order" in p["proposal"]["decision"]["summary"]


def test_rules_runs_skip_claude_key_and_limit(rules_world, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("TRADE_RESEARCH_MAX_RUNS_PER_DAY", "0")
    for _ in range(3):
        service.run({})
    today = datetime.now(service.ET).date().isoformat()
    assert store.runs_on(today) == 0                                       # rules runs never use the Claude limit
    assert service.start({"engine": "claude"})["started"] is False          # Claude still needs its key
    assert "detail" in service.start({"engine": "claude"})


def test_auto_run_places_the_paper_order_once_a_day(rules_world, world, monkeypatch):
    monkeypatch.setattr(paper, "_market_open", lambda now=None: True)
    assert service.auto_due(MON_11AM)
    out = service.auto_run(MON_11AM)
    assert out["decision"] == "BUY" and out["placed"] and out["placed"][0].startswith("buy ")
    assert [o["symbol"] for o in paper.orders()] == ["NVDA"] and world["orders"] == []  # Tradier never called
    assert not service.auto_due(MON_11AM)                                  # once a day


def test_auto_run_never_in_live_mode_or_outside_hours(rules_world, monkeypatch):
    monkeypatch.setattr(paper, "_market_open", lambda now=None: True)
    assert not service.auto_due(datetime(2026, 11, 16, 14, 45, tzinfo=timezone.utc))   # 9:45 ET, too early
    monkeypatch.setenv("TRADE_RESEARCH_AUTO", "false")
    assert not service.auto_due(MON_11AM)
    monkeypatch.delenv("TRADE_RESEARCH_AUTO")
    monkeypatch.setenv("TRADE_RESEARCH_MODE", "live")
    assert not service.auto_due(MON_11AM)
    assert service.auto_run(MON_11AM)["status"] == "skipped"
