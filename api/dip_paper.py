"""
Buy the Dip paper account: simulated money only, no orders are ever sent.

  universe  the 50 most valuable of the candidate companies, re-picked each quarter
  buy       at least 20% below the 52-week high, deepest first, 1/15 of the account each,
            at most 15 stocks
  sell      up 50% on the purchase price
  rebalance once a quarter, every stock held is reset to 1/15 of the account
  idle      money not in a dip stock sits in SPY
  compare   the same $50,000 held in SPY, and in XLG (the top-50 fund), from the same day

Runs once each trading day after 10:00 ET when DIP_PAPER=true. Prices only: dividends are
left out of the account and both comparisons. Costs: 7 basis points per trade.
research/dip50_backtest.py tested these rules on 2017-2026: they trailed SPY.
With DIP_RESEARCH=true a second account follows the same rules but leaves out what the
research check (api/dip_research.py) says to skip, to show whether the check helps.
Once a week a short AI note describes the account (api/ai_notes.py); it decides nothing.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import date, datetime, time, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from sqlalchemy import Column, Integer, Text
from sqlalchemy.orm import Session

from api import ai_notes, database, dip_research, selloff
from api.database import Base

logger = logging.getLogger(__name__)
router = APIRouter(tags=["dip"])
ET = ZoneInfo("America/New_York")

START_CASH = 50_000.0
MAX_POSITIONS = 15
DIP = 0.20
GAIN = 0.50
UNIVERSE_SIZE = 50
COST = 0.0007
RUN_AFTER = time(10, 0)
# the 80 largest S&P 500 companies, December 2026: the pool the top 50 is picked from
CANDIDATES = ("AAPL NVDA MSFT GOOG AMZN META TSLA AVGO LLY BRK.B MU WMT JPM AMD XOM V JNJ MA ABBV PLTR CVX COST CSCO "
              "KO ORCL PG MRK UNH INTC BAC HD PM GE AMAT PANW LRCX DELL MS CAT TXN RTX GS TMO CRWD NFLX AMGN WFC IBM "
              "LIN GEV C AXP ANET GILD KLAC ADI APH DIS CRM VZ BLK PEP COP ABT MCD DE UNP NEE QCOM PFE MRVL WELL TMUS "
              "SNDK DHR ACN TJX SCHW ISRG STX").split()


class DipAccount(Base):
    __tablename__ = "dip_account"
    id   = Column(Integer, primary_key=True)
    data = Column(Text, nullable=False)          # the whole account as JSON


def init() -> None:
    Base.metadata.create_all(database.engine, tables=[DipAccount.__table__])


RULES_ONLY, RESEARCHED = 1, 2                     # row ids of the two accounts


def load(account: int = RULES_ONLY) -> Optional[dict]:
    with Session(database.engine) as s:
        row = s.get(DipAccount, account)
        return json.loads(row.data) if row else None


def save(state: dict, account: int = RULES_ONLY) -> None:
    with Session(database.engine) as s:
        row = s.get(DipAccount, account) or DipAccount(id=account)
        row.data = json.dumps(state)
        s.add(row)
        s.commit()


def enabled() -> bool:
    return os.environ.get("DIP_PAPER", "").strip().lower() in {"1", "true", "yes"}


# ── the rules (pure) ─────────────────────────────────────────────────────────

def new_account(today: str, spy: float, xlg: float) -> dict:
    return {"started": today, "cash": START_CASH, "spy_shares": 0, "positions": {}, "trades": [], "days": [],
            "universe": [], "universe_quarter": None, "start": {"SPY": spy, "XLG": xlg}, "last_run": None}


def value(state: dict, prices: Dict[str, float]) -> float:
    stocks = sum(p["shares"] * prices.get(s, p["last"]) for s, p in state["positions"].items())
    return state["cash"] + state["spy_shares"] * prices["SPY"] + stocks


def _trade(state, today, side, symbol, shares, price, why):
    state["trades"].append({"date": today, "side": side, "symbol": symbol, "shares": shares,
                            "price": round(price, 2), "why": why})


def quarter_of(day: str) -> str:
    return f"{day[:4]}Q{(int(day[5:7]) - 1) // 3 + 1}"


def _raise_cash(state, today, amount, spy, why) -> None:
    """Sells just enough SPY (as far as there is any) to have `amount` in cash."""
    short = amount - state["cash"]
    if short > 0 and state["spy_shares"]:
        need = min(state["spy_shares"], int(short / (spy * (1 - COST))) + 1)
        state["spy_shares"] -= need
        state["cash"] += need * spy * (1 - COST)
        _trade(state, today, "sell", "SPY", need, spy, why)


def rebalance(state: dict, today: str, prices: Dict[str, float], veto=frozenset()) -> None:
    """Every stock held back to 1/MAX_POSITIONS of the account: trims first, then top-ups."""
    target = value(state, prices) / MAX_POSITIONS
    held = [(s, p) for s, p in state["positions"].items() if s in prices]
    for sym, pos in held:
        shares = int((pos["shares"] * prices[sym] - target) // prices[sym])
        if shares > 0:
            pos["shares"] -= shares
            state["cash"] += shares * prices[sym] * (1 - COST)
            _trade(state, today, "sell", sym, shares, prices[sym], "quarterly rebalance")
    for sym, pos in held:
        price = prices[sym] * (1 + COST)
        shares = int((target - pos["shares"] * prices[sym]) // price)
        if shares <= 0 or sym in veto:
            continue
        _raise_cash(state, today, shares * price, prices["SPY"], f"to top up {sym}")
        shares = min(shares, int(state["cash"] // price))
        if shares > 0:
            pos["cost"] = (pos["shares"] * pos["cost"] + shares * price) / (pos["shares"] + shares)
            pos["shares"] += shares
            state["cash"] -= shares * price
            _trade(state, today, "buy", sym, shares, prices[sym], "quarterly rebalance")


def step(state: dict, today: str, prices: Dict[str, float], highs: Dict[str, float],
         allow=None, veto=frozenset()) -> dict:
    """One trading day. `highs` are 52-week highs from closed sessions; `prices` are live.
    For the researched account: only stocks in `allow` are newly bought, and `veto` is not topped up."""
    for sym, pos in list(state["positions"].items()):
        price = prices.get(sym)
        if price is None:
            continue
        pos["last"] = price
        if price >= pos["cost"] * (1 + GAIN):
            state["cash"] += pos["shares"] * price * (1 - COST)
            _trade(state, today, "sell", sym, pos["shares"], price, f"up {price / pos['cost'] - 1:.0%}")
            del state["positions"][sym]
    quarter = quarter_of(today)
    if state.setdefault("rebalanced", quarter_of(state["started"])) != quarter:
        rebalance(state, today, prices, veto)
        state["rebalanced"] = quarter
    total = value(state, prices)
    spy = prices["SPY"]
    fallen = sorted((prices[s] / highs[s], s) for s in state["universe"]
                    if s in prices and s in highs and s not in state["positions"] and prices[s] <= (1 - DIP) * highs[s]
                    and (allow is None or s in allow))
    for ratio, sym in fallen:
        if len(state["positions"]) >= MAX_POSITIONS:
            break
        budget = min(total / MAX_POSITIONS, state["cash"] + state["spy_shares"] * spy * (1 - COST))
        price = prices[sym] * (1 + COST)
        shares = int(budget // price)
        if not shares or budget < total / MAX_POSITIONS / 2:
            continue
        _raise_cash(state, today, shares * price, spy, f"to buy {sym}")
        state["cash"] -= shares * price
        state["positions"][sym] = {"shares": shares, "cost": price, "date": today, "last": prices[sym]}
        _trade(state, today, "buy", sym, shares, prices[sym], f"{1 - ratio:.0%} below its 52-week high")
    idle = int(state["cash"] // (spy * (1 + COST)))
    if idle:
        state["spy_shares"] += idle
        state["cash"] -= idle * spy * (1 + COST)
        _trade(state, today, "buy", "SPY", idle, spy, "idle cash")
    start = state["start"]
    state["days"] = [d for d in state["days"] if d["date"] != today] + [{
        "date": today, "value": round(value(state, prices), 2),
        "spy": round(START_CASH * spy / start["SPY"], 2), "xlg": round(START_CASH * prices["XLG"] / start["XLG"], 2)}]
    state["spy_price"] = spy
    # how far SPY and each company are below their 52-week highs, for the page
    state["spy_below"] = round((1 - spy / highs["SPY"]) * 100, 1) if highs.get("SPY") else None
    state["below"] = {s: round((1 - prices[s] / highs[s]) * 100, 1)
                      for s in state["universe"] if s in prices and s in highs}
    state["last_run"] = today
    return state


def apply_splits(state: dict, splits: Dict[str, List[tuple]]) -> None:
    """splits: {symbol: [(ISO date, ratio)]}. Applied once, to shares and cost."""
    for sym, pos in state["positions"].items():
        done = pos.setdefault("splits", [])
        for day, ratio in splits.get(sym, []):
            if day > pos["date"] and day not in done and ratio > 0:
                pos["shares"], pos["cost"], pos["last"] = pos["shares"] * ratio, pos["cost"] / ratio, pos["last"] / ratio
                done.append(day)


# ── live data ────────────────────────────────────────────────────────────────

def _yahoo(sym: str) -> str:
    return sym.replace(".", "-")


def top_companies(previous: List[str]) -> List[str]:
    """The UNIVERSE_SIZE most valuable candidates now; `previous` (or the list order) if Yahoo falls short."""
    import yfinance as yf
    caps = {}
    for sym in CANDIDATES:
        try:
            caps[sym] = float(yf.Ticker(_yahoo(sym)).fast_info["marketCap"])
        except Exception:
            continue
    if len(caps) < 0.9 * len(CANDIDATES):
        logger.warning("dip paper: company values for only %d of %d, keeping the last list", len(caps), len(CANDIDATES))
        return previous or CANDIDATES[:UNIVERSE_SIZE]
    return sorted(caps, key=caps.get, reverse=True)[:UNIVERSE_SIZE]


def market(symbols: List[str], today: date):
    """(live prices, 52-week highs, splits) for the symbols; SPY and XLG prices included."""
    from api.weekly import dossier
    from stock_finder.providers.tradier_provider import TradierMarketProvider
    wanted = sorted(set(symbols) | {"SPY", "XLG"})
    quotes = TradierMarketProvider().fetch_batch_quotes([s.replace(".", "/") for s in wanted])
    prices = {}
    for sym in wanted:
        q = quotes.get(sym.replace(".", "/")) or {}
        ts, last = q.get("trade_date"), q.get("last")
        if last and ts and datetime.fromtimestamp(ts / 1000, ET).date() == today:
            prices[sym] = float(last)
    bars = dossier.history([_yahoo(s) for s in wanted])
    highs, splits = {}, {}
    for sym in wanted:
        df = bars.get(_yahoo(sym))
        if df is None:
            continue
        past = df[[d.date() < today for d in df.index]]
        if len(past) >= 200:
            highs[sym] = float(past["High"].max())
    import yfinance as yf
    for sym in symbols:
        try:
            splits[sym] = [(d.date().isoformat(), float(r)) for d, r in yf.Ticker(_yahoo(sym)).splits.items()]
        except Exception:
            continue
    return prices, highs, splits


def review(state: dict, today: date, prices: Dict[str, float], highs: Dict[str, float]):
    """(stocks the research allows buying today, stocks it says to skip) for the researched account."""
    below = {s: (1 - prices[s] / highs[s]) * 100 for s in set(state["universe"]) | set(state["positions"])
             if s in prices and s in highs}
    veto = set()
    for sym in state["positions"]:                        # quarterly refresh of what is held
        if sym in below:
            report = dip_research.research(sym, below[sym], prices[sym], today) or dip_research.latest(sym)
            if report and report["verdict"] == "skip":
                veto.add(sym)
    free = MAX_POSITIONS - sum(1 for s, p in state["positions"].items()
                               if prices.get(s, p["last"]) < p["cost"] * (1 + GAIN))
    allow = set()
    for sym in sorted(below, key=below.get, reverse=True):
        if len(allow) >= free or below[sym] < DIP * 100:
            break
        if sym in state["positions"] or sym not in state["universe"]:
            continue
        report = dip_research.research(sym, below[sym], prices[sym], today)
        if not report and dip_research.exhausted():       # money gone: last verdict, else the price rule alone
            report = dip_research.latest(sym) or {"verdict": "unclear"}
        if not report:
            continue                                      # research failed: wait for the next day
        (veto if report["verdict"] == "skip" else allow).add(sym)
    return allow, veto


def run_researched(universe, today: date, prices, highs, splits) -> None:
    day = today.isoformat()
    state = load(RESEARCHED) or new_account(day, prices["SPY"], prices["XLG"])
    state["universe"] = universe
    apply_splits(state, splits)
    allow, veto = review(state, today, prices, highs)
    save(step(state, day, prices, highs, allow=allow, veto=veto), RESEARCHED)


def run(now: Optional[datetime] = None) -> Optional[dict]:
    """Today's trading day for the account, once. None if there is nothing to do."""
    from api import market_calendar
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    hours = market_calendar.session_hours(et.date())
    if not hours or not max(hours[0], RUN_AFTER) <= et.time() < hours[1]:
        return None
    today = et.date().isoformat()
    state = load()
    done = bool(state) and state["last_run"] == today
    second = load(RESEARCHED) if dip_research.enabled() else None
    research_due = dip_research.enabled() and not (second and second["last_run"] == today)
    if done and not research_due:
        return None
    quarter = quarter_of(today)
    universe, previous = (state or {}).get("universe", []), (state or {}).get("universe", [])
    if not state or state["universe_quarter"] != quarter:
        universe = top_companies(previous)
    held = list((state or {}).get("positions", {})) + list((second or {}).get("positions", {}))
    prices, highs, splits = market(universe + held, et.date())
    if "SPY" not in prices or "XLG" not in prices or len(highs) < 0.8 * len(universe):
        logger.warning("dip paper: not enough market data today, trying again later")
        return None
    if not done:
        state = state or new_account(today, prices["SPY"], prices["XLG"])
        state["universe"], state["universe_quarter"] = universe, quarter
        apply_splits(state, splits)
        save(step(state, today, prices, highs))
        logger.info("dip paper: %s value %.2f, %d positions", today, state["days"][-1]["value"],
                    len(state["positions"]))
        add_weekly_note(state, et.date())
    if research_due:
        run_researched(universe, et.date(), prices, highs, splits)
    return state


def week_facts(state: dict) -> dict:
    days = state["days"][-6:]
    first, last = days[0], days[-1]
    return {"from": first["date"], "to": last["date"], "start_cash": START_CASH,
            "account": [first["value"], last["value"]], "same_money_in_spy": [first["spy"], last["spy"]],
            "same_money_in_xlg": [first["xlg"], last["xlg"]], "stocks_held": sorted(state["positions"]),
            "trades": [t for t in state["trades"] if t["date"] >= first["date"]],
            "selloffs": [{k: e[k] for k in ("symbol", "date", "move_pct")}
                         for e in selloff.recent() if e["date"] >= first["date"]],
            "spy_below_52_week_high_pct": state.get("spy_below")}


def add_weekly_note(state: dict, today: date) -> None:
    """One note per calendar week; tried again the next trading day if it failed."""
    week = "{}W{:02d}".format(*today.isocalendar()[:2])
    if state.get("note", {}).get("week") == week:
        return
    text = ai_notes.weekly(week_facts(state))
    if text:
        state["note"] = {"week": week, "date": today.isoformat(), "text": text}
        save(state)


async def loop() -> None:
    """Checks every 10 minutes; never raises."""
    while True:
        try:
            await asyncio.to_thread(run)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("dip paper run failed")
        await asyncio.sleep(600)


# ── page ─────────────────────────────────────────────────────────────────────

def researched_summary() -> dict:
    out = {"on": dip_research.enabled(), "spent": dip_research.spent(), "budget": dip_research.budget(),
           "reports": [r for r in dip_research.reports() if r["status"] == "ready"], "account": None}
    state = load(RESEARCHED)
    if state:
        last = state["days"][-1]
        out["account"] = {"since": state["started"], "value": last["value"],
                          "return_pct": round((last["value"] / START_CASH - 1) * 100, 2),
                          "symbols": sorted(state["positions"])}
    return out


def summary() -> dict:
    rules = {"start_cash": START_CASH, "max_positions": MAX_POSITIONS, "dip_pct": round(DIP * 100),
             "gain_pct": round(GAIN * 100), "universe": UNIVERSE_SIZE}
    state = load()
    alerts = {"on": selloff.enabled(), "recent": selloff.recent(),
              "min_drop_pct": round(selloff.MIN_DROP * 100), "min_times": selloff.MIN_UNUSUAL}
    if not state:
        return {"started": False, "enabled": enabled(), "rules": rules, "alerts": alerts,
                "research": researched_summary()}
    last = state["days"][-1]
    spy_price = state["spy_price"]
    positions = [{"symbol": s, "shares": p["shares"], "cost": round(p["cost"], 2), "price": p["last"],
                  "value": round(p["shares"] * p["last"], 2), "gain_pct": round((p["last"] / p["cost"] - 1) * 100, 1),
                  "since": p["date"]} for s, p in state["positions"].items()]
    pct = lambda v: round((v / START_CASH - 1) * 100, 2)  # noqa: E731
    return {"started": True, "enabled": enabled(), "rules": rules, "since": state["started"], "as_of": state["last_run"],
            "value": last["value"], "return_pct": pct(last["value"]), "spy_return_pct": pct(last["spy"]),
            "xlg_return_pct": pct(last["xlg"]), "cash": round(state["cash"], 2),
            "spy_value": round(state["spy_shares"] * spy_price, 2),
            "positions": sorted(positions, key=lambda p: -p["value"]), "trades": state["trades"][::-1][:100],
            "days": state["days"], "alerts": alerts,
            "research": researched_summary(), "note": state.get("note"),
            "spy_below": state.get("spy_below"),
            "closest": [{"symbol": s, "below_pct": b, "held": s in state["positions"]}
                        for s, b in sorted(state.get("below", {}).items(), key=lambda x: -x[1])
                        if s not in state["positions"]][:10]}


@router.get("/dip")
def get_dip():
    return summary()
