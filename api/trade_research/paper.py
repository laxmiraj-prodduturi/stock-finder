"""
Paper account for the Trade Research tab: a simulated cash account used while the strategy is
tested, before real money (TRADE_RESEARCH_MODE=live) is switched on.

  - Starts with TRADE_PAPER_START_CASH (default $25,000) on the first use; the test period is
    TRADE_PAPER_TEST_DAYS (default 60) days.
  - Limit orders fill only when the real live price (Tradier quote) reaches the limit:
    a buy fills at the last price when it is at or below the limit, a sell when it is at or
    above. Fills are checked when an order is placed and every few minutes while the market is
    open (check_fills). DAY orders expire after the close; GTC orders stay open.
  - Cash from a sale settles the next trading day, so "settled cash" (the 10% budget base)
    never includes unsettled proceeds. No commissions.
  - SPY is recorded at the start, so the scorecard compares the account with simply holding SPY.

Tables (this module only): trade_paper_account, trade_paper_position, trade_paper_order.
"""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import Column, Date, DateTime, Float, Integer, String, Text, select
from sqlalchemy.orm import Session

from api import database
from api.database import Base

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")


class PaperAccount(Base):
    __tablename__ = "trade_paper_account"
    id            = Column(Integer, primary_key=True, autoincrement=True)
    started_at    = Column(DateTime, default=datetime.utcnow)
    starting_cash = Column(Float, nullable=False)
    cash          = Column(Float, nullable=False)           # all cash, settled or not
    spy_start     = Column(Float, nullable=True)
    test_days     = Column(Integer, nullable=False, default=60)


class PaperPosition(Base):
    __tablename__ = "trade_paper_position"
    id       = Column(Integer, primary_key=True, autoincrement=True)
    symbol   = Column(String(16), unique=True, nullable=False)
    shares   = Column(Integer, nullable=False)
    avg_cost = Column(Float, nullable=False)


class PaperOrder(Base):
    __tablename__ = "trade_paper_order"
    id          = Column(Integer, primary_key=True, autoincrement=True)
    proposal_id = Column(Integer, nullable=True, index=True)
    symbol      = Column(String(16), nullable=False)
    side        = Column(String(4), nullable=False)          # buy | sell
    shares      = Column(Integer, nullable=False)
    limit_price = Column(Float, nullable=False)
    duration    = Column(String(4), nullable=False)          # day | gtc
    status      = Column(String(10), nullable=False, default="open")  # open | filled | expired | cancelled
    created_at  = Column(DateTime, default=datetime.utcnow)
    trade_date  = Column(Date, nullable=False)               # ET date placed (DAY orders expire after it)
    filled_at   = Column(DateTime, nullable=True)
    fill_price  = Column(Float, nullable=True)
    settles_on  = Column(Date, nullable=True)                # sells: proceeds settle on this ET date
    note        = Column(Text, nullable=True)


TABLES = [PaperAccount.__table__, PaperPosition.__table__, PaperOrder.__table__]


def mode() -> str:
    """'paper' unless TRADE_RESEARCH_MODE=live is set deliberately."""
    return "live" if os.environ.get("TRADE_RESEARCH_MODE", "").strip().lower() == "live" else "paper"


def init() -> None:
    Base.metadata.create_all(database.engine, tables=TABLES)


def _start_cash() -> float:
    try:
        return float(os.environ.get("TRADE_PAPER_START_CASH", "") or 25000)
    except ValueError:
        return 25000.0


def _test_days() -> int:
    try:
        return int(os.environ.get("TRADE_PAPER_TEST_DAYS", "") or 60)
    except ValueError:
        return 60


def _quotes(symbols: List[str]) -> Dict[str, dict]:
    from api.trade_research import service
    return service._quotes(symbols)


def _today() -> date:
    return datetime.now(ET).date()


def _next_trading_day(d: date) -> date:
    from api import market_calendar
    nxt = d + timedelta(days=1)
    for _ in range(10):
        if market_calendar.session_hours(nxt):
            return nxt
        nxt += timedelta(days=1)
    return nxt


def _market_open(now: Optional[datetime] = None) -> bool:
    from api import market_calendar
    now = (now or datetime.now(timezone.utc)).astimezone(ET)
    hours = market_calendar.session_hours(now.date())
    return bool(hours) and hours[0] <= now.time() < hours[1]


def _account(s: Session) -> PaperAccount:
    acct = s.scalars(select(PaperAccount).order_by(PaperAccount.id).limit(1)).first()
    if acct is None:
        spy = (_quotes(["SPY"]).get("SPY") or {}).get("price")
        acct = PaperAccount(starting_cash=_start_cash(), cash=_start_cash(), spy_start=spy, test_days=_test_days())
        s.add(acct)
        s.commit()
        logger.info("Trade research paper account opened with $%.2f", acct.cash)
    return acct


# ── fills ────────────────────────────────────────────────────────────────────

def _try_fill(s: Session, o: PaperOrder, price: Optional[float], now: datetime) -> bool:
    if price is None or o.status != "open":
        return False
    acct = _account(s)
    if o.side == "buy" and price <= o.limit_price:
        cost = round(price * o.shares, 2)
        if cost > settled_cash(s, acct, exclude_order=o.id):
            o.note = "not enough settled cash at fill time"
            return False
        acct.cash = round(acct.cash - cost, 2)
        pos = s.scalars(select(PaperPosition).where(PaperPosition.symbol == o.symbol)).first()
        if pos:
            pos.avg_cost = round((pos.avg_cost * pos.shares + cost) / (pos.shares + o.shares), 4)
            pos.shares += o.shares
        else:
            s.add(PaperPosition(symbol=o.symbol, shares=o.shares, avg_cost=price))
    elif o.side == "sell" and price >= o.limit_price:
        pos = s.scalars(select(PaperPosition).where(PaperPosition.symbol == o.symbol)).first()
        if not pos or pos.shares < o.shares:
            o.status, o.note = "cancelled", "position smaller than the order"
            return False
        acct.cash = round(acct.cash + price * o.shares, 2)
        pos.shares -= o.shares
        if pos.shares == 0:
            s.delete(pos)
        o.settles_on = _next_trading_day(now.astimezone(ET).date())
    else:
        return False
    o.status, o.fill_price, o.filled_at = "filled", round(price, 4), now.replace(tzinfo=None)
    return True


def check_fills(now: Optional[datetime] = None) -> dict:
    """Fill open orders whose limit the live price has reached; expire past DAY orders."""
    now = now or datetime.now(timezone.utc)
    today, filled, expired = now.astimezone(ET).date(), 0, 0
    with Session(database.engine) as s:
        orders = s.scalars(select(PaperOrder).where(PaperOrder.status == "open")).all()
        for o in orders:
            if o.duration == "day" and (o.trade_date < today or not _market_open(now) and _after_close(now, o)):
                o.status, o.note = "expired", "day order not filled before the close"
                expired += 1
        open_now = [o for o in orders if o.status == "open"]
        if open_now and _market_open(now):
            quotes = _quotes(sorted({o.symbol for o in open_now}))
            for o in open_now:
                filled += _try_fill(s, o, (quotes.get(o.symbol) or {}).get("price"), now)
        s.commit()
    return {"filled": filled, "expired": expired}


def _after_close(now: datetime, o: PaperOrder) -> bool:
    from api import market_calendar
    et = now.astimezone(ET)
    hours = market_calendar.session_hours(et.date())
    return o.trade_date == et.date() and bool(hours) and et.time() >= hours[1]


# ── account view ─────────────────────────────────────────────────────────────

def settled_cash(s: Session, acct: PaperAccount, exclude_order: Optional[int] = None) -> float:
    """Cash minus unsettled sale proceeds and cash reserved by open buy orders
    (except `exclude_order`: the order being filled uses its own reservation)."""
    today = _today()
    unsettled = sum(round(o.fill_price * o.shares, 2) for o in s.scalars(
        select(PaperOrder).where(PaperOrder.status == "filled", PaperOrder.side == "sell",
                                 PaperOrder.settles_on > today)).all())
    reserved = sum(round(o.limit_price * o.shares, 2) for o in s.scalars(
        select(PaperOrder).where(PaperOrder.status == "open", PaperOrder.side == "buy")).all()
        if o.id != exclude_order)
    return round(max(0.0, acct.cash - unsettled - reserved), 2)


def account() -> dict:
    """Same shape as the live Tradier account (service.account), plus the scorecard."""
    with Session(database.engine) as s:
        acct = _account(s)
        positions = s.scalars(select(PaperPosition)).all()
        syms = [p.symbol for p in positions]
        quotes = _quotes(syms + ["SPY"])
        holdings, invested = [], 0.0
        for p in positions:
            price = (quotes.get(p.symbol) or {}).get("price")
            value = round(p.shares * price, 2) if price else None
            invested += value or p.shares * p.avg_cost
            holdings.append({"symbol": p.symbol, "quantity": p.shares, "cost_basis": round(p.shares * p.avg_cost, 2),
                             "avg_cost": p.avg_cost, "price": price, "value": value,
                             "pl": round(value - p.shares * p.avg_cost, 2) if value else None})
        total = round(acct.cash + invested, 2)
        settled = settled_cash(s, acct)
        spy_now = (quotes.get("SPY") or {}).get("price")
        days = (datetime.utcnow() - acct.started_at).days
        return {
            "settled_cash": settled,
            "settled_cash_note": "Paper account: cash minus unsettled sale proceeds and open buy orders",
            "unsettled_funds": round(acct.cash - settled, 2), "total_value": total, "account_type": "paper",
            "holdings": holdings, "broker_mode": "paper", "as_of": datetime.now(timezone.utc).isoformat(),
            "scorecard": {
                "started_at": acct.started_at.isoformat() + "Z", "starting_cash": acct.starting_cash,
                "day": days + 1, "test_days": acct.test_days,
                "ends_on": (acct.started_at + timedelta(days=acct.test_days)).date().isoformat(),
                "return_pct": round((total / acct.starting_cash - 1) * 100, 2),
                "spy_start": acct.spy_start, "spy_now": spy_now,
                "spy_return_pct": round((spy_now / acct.spy_start - 1) * 100, 2) if spy_now and acct.spy_start else None,
            },
        }


def orders(limit: int = 50) -> List[dict]:
    with Session(database.engine) as s:
        rows = s.scalars(select(PaperOrder).order_by(PaperOrder.id.desc()).limit(limit)).all()
        return [{"id": o.id, "proposal_id": o.proposal_id, "symbol": o.symbol, "side": o.side, "shares": o.shares,
                 "limit_price": o.limit_price, "duration": o.duration, "status": o.status,
                 "created_at": o.created_at.isoformat() + "Z", "filled_at": o.filled_at.isoformat() + "Z" if o.filled_at else None,
                 "fill_price": o.fill_price, "note": o.note} for o in rows]


# ── orders ───────────────────────────────────────────────────────────────────

def preview(symbol: str, side: str, shares: int, limit_price: float) -> dict:
    price = (_quotes([symbol]).get(symbol) or {}).get("price")
    with Session(database.engine) as s:
        acct = _account(s)
        settled = settled_cash(s, acct)
    cost = round(shares * limit_price, 2)
    ok = side == "sell" or cost <= settled
    return {"order": {"status": "ok" if ok else "rejected", "result": ok, "cost": cost, "commission": 0.0,
                      "current_price": price, "would_fill_now": bool(price) and _market_open() and (
                          price <= limit_price if side == "buy" else price >= limit_price)}}


def place(symbol: str, side: str, shares: int, limit_price: float, duration: str,
          proposal_id: Optional[int], now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    with Session(database.engine) as s:
        acct = _account(s)
        if side == "buy" and shares * limit_price > settled_cash(s, acct):
            raise ValueError("not enough settled paper cash for this order")
        o = PaperOrder(proposal_id=proposal_id, symbol=symbol, side=side, shares=shares, limit_price=limit_price,
                       duration=duration, status="open", trade_date=now.astimezone(ET).date())
        s.add(o)
        s.flush()
        if _market_open(now):
            _try_fill(s, o, (_quotes([symbol]).get(symbol) or {}).get("price"), now)
        s.commit()
        return {"order": {"id": f"paper-{o.id}", "status": o.status, "fill_price": o.fill_price}}


def cancel(order_id: int) -> bool:
    with Session(database.engine) as s:
        o = s.get(PaperOrder, order_id)
        if not o or o.status != "open":
            return False
        o.status, o.note = "cancelled", "cancelled by you"
        s.commit()
        return True
