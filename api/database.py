"""
Database layer — SQLite by default, MySQL when MYSQL_URL is set.

  SQLite  (default, zero-config):
    stockfinder.db created next to the api/ directory
    No environment variable needed.

  MySQL:
    Set in .env:
      MYSQL_URL=mysql+pymysql://user:password@host:3306/stockfinder

Tables
------
  watchlist  — persisted watchlist tickers
  screener   — persisted screener ticker list
"""
from __future__ import annotations

import logging
import os
import json
from datetime import datetime
from decimal import Decimal
from typing import Any, List, Type

from sqlalchemy import Boolean, Column, DateTime, Integer, Numeric, String, Text, create_engine, inspect, select, text
from sqlalchemy.orm import DeclarativeBase, Session

logger = logging.getLogger(__name__)

_URL = os.environ.get("MYSQL_URL", "sqlite:///./stockfinder.db")
# SQLite needs check_same_thread=False when used from multiple threads (FastAPI does this)
_CONNECT_ARGS = {"check_same_thread": False} if _URL.startswith("sqlite") else {}

engine = create_engine(_URL, pool_pre_ping=True, connect_args=_CONNECT_ARGS)


class Base(DeclarativeBase):
    pass


class WatchlistItem(Base):
    __tablename__ = "watchlist"
    id       = Column(Integer, primary_key=True, autoincrement=True)
    ticker   = Column(String(10), unique=True, nullable=False, index=True)
    added_at = Column(DateTime, default=datetime.utcnow)


class ScreenerItem(Base):
    __tablename__ = "screener"
    id       = Column(Integer, primary_key=True, autoincrement=True)
    ticker   = Column(String(10), unique=True, nullable=False, index=True)
    added_at = Column(DateTime, default=datetime.utcnow)


class TradeJournalEvent(Base):
    __tablename__ = "trade_journal"
    id         = Column(Integer, primary_key=True, autoincrement=True)
    event_type = Column(String(32), nullable=False, index=True)
    status     = Column(String(32), nullable=False, index=True)
    symbol     = Column(String(16), nullable=True, index=True)
    side       = Column(String(32), nullable=True)
    quantity   = Column(String(32), nullable=True)
    price      = Column(String(32), nullable=True)
    order_id   = Column(String(64), nullable=True, index=True)
    reasons    = Column(Text, nullable=True)
    payload    = Column(Text, nullable=True)
    response   = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class RiskControl(Base):
    __tablename__ = "risk_control"
    id         = Column(Integer, primary_key=True, autoincrement=True)
    name       = Column(String(64), unique=True, nullable=False, index=True)
    enabled    = Column(Boolean, nullable=False, default=False)
    reason     = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AutoPosition(Base):
    """Tracks every automated entry order and its associated exit pair."""
    __tablename__ = "auto_position"
    id             = Column(Integer, primary_key=True, autoincrement=True)
    symbol         = Column(String(16), nullable=False, index=True)
    side           = Column(String(16), nullable=False)
    quantity       = Column(Integer, nullable=False)
    entry_order_id = Column(String(64), nullable=True, unique=True, index=True)
    fill_price     = Column(String(16), nullable=True)
    profit_target  = Column(String(16), nullable=True)
    stop_price_val = Column(String(16), nullable=True)
    exit_order_id  = Column(String(64), nullable=True)
    strategy       = Column(String(32), nullable=False, default="scalp")
    exit_style     = Column(String(32), nullable=False, default="broker_oco")
    filled_quantity = Column(Integer, nullable=False, default=0)
    protected_quantity = Column(Integer, nullable=False, default=0)
    exited_quantity = Column(Integer, nullable=False, default=0)
    exit_tag       = Column(String(128), nullable=True, index=True)
    stop_order_id  = Column(String(64), nullable=True)
    target_order_id = Column(String(64), nullable=True)
    partial_exit_pnl = Column(String(32), nullable=True)
    last_error     = Column(Text, nullable=True)
    # entry_intent | pending_fill | cancel_pending | protection_pending |
    # active | exit_pending | closed | cancelled | failed | attention
    status         = Column(String(32), nullable=False, default="pending_fill", index=True)
    close_reason   = Column(String(64), nullable=True)
    created_at     = Column(DateTime, default=datetime.utcnow)
    updated_at     = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PaperSession(Base):
    """One row per paper session of the removed AutoPilot (kept as history)."""
    __tablename__ = "paper_session"
    id           = Column(Integer, primary_key=True, autoincrement=True)
    session_key  = Column(String(64), unique=True, nullable=False, index=True)
    symbols      = Column(String(256), nullable=True)
    started_at   = Column(DateTime, default=datetime.utcnow)
    ended_at     = Column(DateTime, nullable=True)
    total_pnl    = Column(Numeric(10, 2), nullable=True, default=0)
    wins         = Column(Integer, nullable=False, default=0)
    losses       = Column(Integer, nullable=False, default=0)
    total_trades = Column(Integer, nullable=False, default=0)
    config_json  = Column(Text, nullable=True)


class PaperTrade(Base):
    """One row per simulated paper trade (entry + exit pair)."""
    __tablename__ = "paper_trade"
    id             = Column(Integer, primary_key=True, autoincrement=True)
    session_key    = Column(String(64), nullable=False, index=True)
    symbol         = Column(String(16), nullable=False, index=True)
    side           = Column(String(16), nullable=False)
    quantity       = Column(Integer, nullable=False)
    entry_order_id = Column(String(64), nullable=True, index=True)
    entry_price    = Column(Numeric(10, 4), nullable=True)
    profit_target  = Column(Numeric(10, 4), nullable=True)
    stop_price     = Column(Numeric(10, 4), nullable=True)
    exit_price     = Column(Numeric(10, 4), nullable=True)
    exit_type      = Column(String(32), nullable=True)  # profit | stop | eod_flat | manual
    realized_pnl   = Column(Numeric(10, 2), nullable=True)
    status         = Column(String(16), nullable=False, default="open", index=True)
    entry_time     = Column(DateTime, default=datetime.utcnow)
    exit_time      = Column(DateTime, nullable=True)


# ── Long-term analytics (written by api/analytics.py) ─────────────────────────

class ScanRound(Base):
    """One scan of the removed AutoPilot (kept as history)."""
    __tablename__ = "scan_round"
    id            = Column(Integer, primary_key=True, autoincrement=True)
    created_at    = Column(DateTime, default=datetime.utcnow, index=True)   # naive UTC
    trade_date    = Column(String(10), nullable=False, index=True)          # ET date
    strategy      = Column(String(32), nullable=True)
    paper_mode    = Column(Boolean, nullable=True)
    phase         = Column(String(16), nullable=True)
    universe      = Column(String(32), nullable=True)
    snapshot_at   = Column(String(40), nullable=True)
    watchlist_count = Column(Integer, nullable=False, default=0)
    setups_count  = Column(Integer, nullable=False, default=0)
    entered       = Column(Integer, nullable=False, default=0)
    skipped       = Column(Integer, nullable=False, default=0)
    failed        = Column(Integer, nullable=False, default=0)
    duration_ms   = Column(Integer, nullable=True)
    decisions     = Column(Text, nullable=True)    # JSON [{symbol, decision, reason}]
    regime        = Column(Text, nullable=True)    # JSON market regime snapshot
    warnings      = Column(Text, nullable=True)    # JSON list


class PositionMark(Base):
    """Position price marks of the removed AutoPilot (kept as history)."""
    __tablename__ = "position_mark"
    id             = Column(Integer, primary_key=True, autoincrement=True)
    created_at     = Column(DateTime, default=datetime.utcnow, index=True)  # naive UTC
    entry_order_id = Column(String(64), nullable=True, index=True)
    symbol         = Column(String(16), nullable=False, index=True)
    side           = Column(String(16), nullable=True)
    quantity       = Column(Integer, nullable=True)
    entry_price    = Column(Numeric(12, 4), nullable=True)
    stop_price     = Column(Numeric(12, 4), nullable=True)
    target_price   = Column(Numeric(12, 4), nullable=True)
    last           = Column(Numeric(12, 4), nullable=True)
    bid            = Column(Numeric(12, 4), nullable=True)
    ask            = Column(Numeric(12, 4), nullable=True)
    unrealized_pnl = Column(Numeric(12, 2), nullable=True)   # at the exit side of the book
    r_multiple     = Column(Numeric(8, 3), nullable=True)    # move from entry in units of planned risk


class PickOutcome(Base):
    """What a pick candidate (entered or skipped) did after the decision, from 1-min bars."""
    __tablename__ = "pick_outcome"
    id            = Column(Integer, primary_key=True, autoincrement=True)
    journal_id    = Column(Integer, nullable=False, unique=True, index=True)  # trade_journal pick_candidate row
    trade_date    = Column(String(10), nullable=False, index=True)
    symbol        = Column(String(16), nullable=False, index=True)
    direction     = Column(String(8), nullable=True)
    status        = Column(String(32), nullable=True)      # entered | skipped | failed
    skip_category = Column(String(80), nullable=True)
    setup         = Column(String(32), nullable=True)
    decided_at    = Column(DateTime, nullable=True)        # naive UTC
    entry_price   = Column(Numeric(12, 4), nullable=True)
    stop_price    = Column(Numeric(12, 4), nullable=True)
    target_price  = Column(Numeric(12, 4), nullable=True)
    price_15m     = Column(Numeric(12, 4), nullable=True)
    price_30m     = Column(Numeric(12, 4), nullable=True)
    price_60m     = Column(Numeric(12, 4), nullable=True)
    close_price   = Column(Numeric(12, 4), nullable=True)
    r_30m         = Column(Numeric(8, 3), nullable=True)
    r_60m         = Column(Numeric(8, 3), nullable=True)
    r_close       = Column(Numeric(8, 3), nullable=True)
    mfe_r         = Column(Numeric(8, 3), nullable=True)   # best move in R before the plan exit
    mae_r         = Column(Numeric(8, 3), nullable=True)   # worst move in R before the plan exit
    first_hit     = Column(String(16), nullable=True)      # target | stop | neither | no_data
    minutes_to_hit = Column(Integer, nullable=True)
    plan_r        = Column(Numeric(8, 3), nullable=True)   # R the fixed plan would have made
    bars          = Column(Integer, nullable=True)
    computed_at   = Column(DateTime, default=datetime.utcnow)


class DailySummary(Base):
    """One row per trading day (ET)."""
    __tablename__ = "daily_summary"
    id             = Column(Integer, primary_key=True, autoincrement=True)
    trade_date     = Column(String(10), nullable=False, unique=True, index=True)
    trades         = Column(Integer, nullable=False, default=0)
    wins           = Column(Integer, nullable=False, default=0)
    losses         = Column(Integer, nullable=False, default=0)
    realized_pnl   = Column(Numeric(12, 2), nullable=True)
    total_r        = Column(Numeric(8, 3), nullable=True)
    scan_rounds    = Column(Integer, nullable=False, default=0)
    setups_seen    = Column(Integer, nullable=False, default=0)
    entered        = Column(Integer, nullable=False, default=0)
    skipped        = Column(Integer, nullable=False, default=0)
    skip_reasons   = Column(Text, nullable=True)   # JSON {category: count}
    skipped_plan_r = Column(Numeric(8, 3), nullable=True)   # sum of plan_r over skipped picks
    regime_open    = Column(Text, nullable=True)   # JSON, first scan round with a regime
    regime_close   = Column(Text, nullable=True)   # JSON, last scan round with a regime
    config         = Column(Text, nullable=True)   # JSON, session settings that day
    backup_key     = Column(String(256), nullable=True)
    updated_at     = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


def init_db() -> None:
    """Create tables if they don't exist. Called at startup."""
    try:
        Base.metadata.create_all(engine)
        # create_all() does not add columns to an existing installation. Keep this
        # small migration here because this project intentionally has no migration
        # framework yet and these columns are required for crash-safe execution.
        required = {
            "strategy": "VARCHAR(32) NOT NULL DEFAULT 'scalp'",
            "exit_style": "VARCHAR(32) NOT NULL DEFAULT 'broker_oco'",
            "filled_quantity": "INTEGER NOT NULL DEFAULT 0",
            "protected_quantity": "INTEGER NOT NULL DEFAULT 0",
            "exited_quantity": "INTEGER NOT NULL DEFAULT 0",
            "exit_tag": "VARCHAR(128)",
            "stop_order_id": "VARCHAR(64)",
            "target_order_id": "VARCHAR(64)",
            "partial_exit_pnl": "VARCHAR(32)",
            "last_error": "TEXT",
        }
        existing = {c["name"] for c in inspect(engine).get_columns("auto_position")}
        with engine.begin() as conn:
            for name, ddl in required.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE auto_position ADD COLUMN {name} {ddl}"))
        backend = "MySQL" if "@" in _URL else "SQLite"
        logger.info("Database (%s) initialised — %s", backend,
                    _URL.split("@")[-1] if "@" in _URL else _URL)
    except Exception as exc:
        logger.error("Database init failed: %s", exc)
        raise


# ── Generic CRUD helpers ──────────────────────────────────────────────────────

def _list(Model: Type) -> List[str]:
    with Session(engine) as s:
        rows = s.execute(select(Model).order_by(Model.added_at)).scalars().all()
        return [r.ticker for r in rows]


def _add(Model: Type, tickers: List[str]) -> List[str]:
    """Insert tickers that don't already exist. Returns the list of newly added ones."""
    added: List[str] = []
    with Session(engine) as s:
        for t in tickers:
            exists = s.execute(select(Model).where(Model.ticker == t)).scalar_one_or_none()
            if exists is None:
                s.add(Model(ticker=t))
                added.append(t)
        s.commit()
    return added


def _remove(Model: Type, ticker: str) -> bool:
    with Session(engine) as s:
        obj = s.execute(select(Model).where(Model.ticker == ticker)).scalar_one_or_none()
        if obj:
            s.delete(obj)
            s.commit()
            return True
        return False


def _clear(Model: Type) -> int:
    with Session(engine) as s:
        rows = s.execute(select(Model)).scalars().all()
        n = len(rows)
        for r in rows:
            s.delete(r)
        s.commit()
        return n


def _reorder(Model: Type, ordered_tickers: List[str]) -> None:
    """Replace the entire list, preserving order via added_at timestamps."""
    with Session(engine) as s:
        # Delete tickers not in new list
        existing = {r.ticker: r for r in s.execute(select(Model)).scalars().all()}
        keep = set(ordered_tickers)
        for t, obj in existing.items():
            if t not in keep:
                s.delete(obj)
        # Add missing
        base_ts = datetime.utcnow()
        for i, t in enumerate(ordered_tickers):
            if t not in existing:
                from datetime import timedelta
                s.add(Model(ticker=t, added_at=base_ts + timedelta(seconds=i)))
        s.commit()


# ── Watchlist public API ──────────────────────────────────────────────────────

def watchlist_list() -> List[str]:   return _list(WatchlistItem)
def watchlist_add(tickers: List[str]) -> List[str]: return _add(WatchlistItem, tickers)
def watchlist_remove(ticker: str) -> bool: return _remove(WatchlistItem, ticker)
def watchlist_clear() -> int: return _clear(WatchlistItem)

# ── Screener public API ───────────────────────────────────────────────────────

def screener_list() -> List[str]:    return _list(ScreenerItem)
def screener_add(tickers: List[str]) -> List[str]: return _add(ScreenerItem, tickers)
def screener_remove(ticker: str) -> bool: return _remove(ScreenerItem, ticker)
def screener_clear() -> int: return _clear(ScreenerItem)
def screener_reorder(tickers: List[str]) -> None: _reorder(ScreenerItem, tickers)


# ── Risk / trading journal public API ─────────────────────────────────────────

def _json_dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, default=str)


def journal_add(
    *,
    event_type: str,
    status: str,
    symbol: str | None = None,
    side: str | None = None,
    quantity: Any = None,
    price: Any = None,
    order_id: Any = None,
    reasons: Any = None,
    payload: Any = None,
    response: Any = None,
) -> dict:
    with Session(engine) as s:
        event = TradeJournalEvent(
            event_type=event_type,
            status=status,
            symbol=symbol,
            side=side,
            quantity=str(quantity) if quantity is not None else None,
            price=str(price) if price is not None else None,
            order_id=str(order_id) if order_id is not None else None,
            reasons=_json_dumps(reasons),
            payload=_json_dumps(payload),
            response=_json_dumps(response),
        )
        s.add(event)
        s.commit()
        s.refresh(event)
        return journal_row(event)


def journal_row(event: TradeJournalEvent) -> dict:
    def parse(raw):
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

    return {
        "id": event.id,
        "event_type": event.event_type,
        "status": event.status,
        "symbol": event.symbol,
        "side": event.side,
        "quantity": event.quantity,
        "price": event.price,
        "order_id": event.order_id,
        "reasons": parse(event.reasons),
        "payload": parse(event.payload),
        "response": parse(event.response),
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }


def journal_recent(limit: int = 25) -> list[dict]:
    with Session(engine) as s:
        rows = (
            s.execute(
                select(TradeJournalEvent)
                .order_by(TradeJournalEvent.created_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return [journal_row(r) for r in rows]


def _event_types(event_type: str | tuple[str, ...] | list[str]) -> list[str]:
    return [event_type] if isinstance(event_type, str) else list(event_type)


def journal_count_since(event_type: str | tuple[str, ...], status: str, since: datetime) -> int:
    """Count journal events of one or more event types since a time."""
    with Session(engine) as s:
        rows = (
            s.execute(
                select(TradeJournalEvent)
                .where(TradeJournalEvent.event_type.in_(_event_types(event_type)))
                .where(TradeJournalEvent.status == status)
                .where(TradeJournalEvent.created_at >= since)
            )
            .scalars()
            .all()
        )
        return len(rows)


def journal_events_since(event_type: str | tuple[str, ...], status: str, since: datetime) -> list[dict]:
    with Session(engine) as s:
        rows = (
            s.execute(
                select(TradeJournalEvent)
                .where(TradeJournalEvent.event_type.in_(_event_types(event_type)))
                .where(TradeJournalEvent.status == status)
                .where(TradeJournalEvent.created_at >= since)
            )
            .scalars()
            .all()
        )
        return [journal_row(r) for r in rows]


def journal_events_of_types(event_type: str | tuple[str, ...], since: datetime) -> list[dict]:
    """Every journal event of these types since a time (any status), oldest first."""
    with Session(engine) as s:
        rows = (
            s.execute(
                select(TradeJournalEvent)
                .where(TradeJournalEvent.event_type.in_(_event_types(event_type)))
                .where(TradeJournalEvent.created_at >= since)
                .order_by(TradeJournalEvent.created_at)
            )
            .scalars()
            .all()
        )
        return [journal_row(r) for r in rows]


def journal_last_symbol_event(symbol: str, event_type: str | tuple[str, ...], status: str) -> dict | None:
    with Session(engine) as s:
        event = (
            s.execute(
                select(TradeJournalEvent)
                .where(TradeJournalEvent.symbol == symbol)
                .where(TradeJournalEvent.event_type.in_(_event_types(event_type)))
                .where(TradeJournalEvent.status == status)
                .order_by(TradeJournalEvent.created_at.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        return journal_row(event) if event else None


def risk_control_get(name: str) -> dict:
    with Session(engine) as s:
        control = s.execute(select(RiskControl).where(RiskControl.name == name)).scalar_one_or_none()
        if control is None:
            control = RiskControl(name=name, enabled=False, reason="")
            s.add(control)
            s.commit()
            s.refresh(control)
        return {
            "name": control.name,
            "enabled": control.enabled,
            "reason": control.reason or "",
            "updated_at": control.updated_at.isoformat() if control.updated_at else None,
        }


def risk_control_set(name: str, enabled: bool, reason: str = "") -> dict:
    with Session(engine) as s:
        control = s.execute(select(RiskControl).where(RiskControl.name == name)).scalar_one_or_none()
        if control is None:
            control = RiskControl(name=name)
            s.add(control)
        control.enabled = enabled
        control.reason = reason
        control.updated_at = datetime.utcnow()
        s.commit()
        s.refresh(control)
        return {
            "name": control.name,
            "enabled": control.enabled,
            "reason": control.reason or "",
            "updated_at": control.updated_at.isoformat() if control.updated_at else None,
        }


# ── AutoPosition public API ───────────────────────────────────────────────────

def _auto_position_row(p: AutoPosition) -> dict:
    return {
        "id": p.id,
        "symbol": p.symbol,
        "side": p.side,
        "quantity": p.quantity,
        "entry_order_id": p.entry_order_id,
        "fill_price": p.fill_price,
        "profit_target": p.profit_target,
        "stop_price": p.stop_price_val,
        "exit_order_id": p.exit_order_id,
        "strategy": p.strategy,
        "exit_style": p.exit_style,
        "filled_quantity": p.filled_quantity,
        "protected_quantity": p.protected_quantity,
        "exited_quantity": p.exited_quantity,
        "exit_tag": p.exit_tag,
        "stop_order_id": p.stop_order_id,
        "target_order_id": p.target_order_id,
        "partial_exit_pnl": p.partial_exit_pnl,
        "last_error": p.last_error,
        "status": p.status,
        "close_reason": p.close_reason,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


def auto_position_create(
    *,
    symbol: str,
    side: str,
    quantity: int,
    entry_order_id: str,
    profit_target: str,
    stop_price: str,
    strategy: str = "scalp",
    exit_style: str = "broker_oco",
) -> dict:
    with Session(engine) as s:
        pos = AutoPosition(
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_order_id=entry_order_id,
            profit_target=profit_target,
            stop_price_val=stop_price,
            strategy=strategy,
            exit_style=exit_style,
            status="pending_fill",
        )
        s.add(pos)
        s.commit()
        s.refresh(pos)
        return _auto_position_row(pos)


def auto_position_set_fill(
    entry_order_id: str,
    *,
    fill_price: str,
    exit_order_id: str | None,
    filled_quantity: int | None = None,
    protected_quantity: int | None = None,
    exit_tag: str | None = None,
) -> dict | None:
    with Session(engine) as s:
        pos = s.execute(
            select(AutoPosition).where(AutoPosition.entry_order_id == entry_order_id)
        ).scalar_one_or_none()
        if pos is None:
            return None
        pos.fill_price = fill_price
        pos.exit_order_id = exit_order_id
        if filled_quantity is not None:
            pos.filled_quantity = filled_quantity
        if protected_quantity is not None:
            pos.protected_quantity = protected_quantity
        if exit_tag is not None:
            pos.exit_tag = exit_tag
        pos.status = "active"
        pos.updated_at = datetime.utcnow()
        s.commit()
        s.refresh(pos)
        return _auto_position_row(pos)


def auto_position_update_execution(entry_order_id: str, **values) -> dict | None:
    """Update execution state after a broker-confirmed transition."""
    allowed = {
        "status", "fill_price", "exit_order_id", "filled_quantity",
        "protected_quantity", "exited_quantity", "exit_tag", "stop_order_id",
        "target_order_id", "last_error", "close_reason",
        "partial_exit_pnl",
    }
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"unsupported auto-position fields: {sorted(unknown)}")
    with Session(engine) as s:
        pos = s.execute(
            select(AutoPosition).where(AutoPosition.entry_order_id == entry_order_id)
        ).scalar_one_or_none()
        if pos is None:
            return None
        for key, value in values.items():
            setattr(pos, key, value)
        pos.updated_at = datetime.utcnow()
        s.commit()
        s.refresh(pos)
        return _auto_position_row(pos)


def auto_position_close(entry_order_id: str | None, *, reason: str) -> dict | None:
    if not entry_order_id:
        return None
    with Session(engine) as s:
        pos = s.execute(
            select(AutoPosition).where(AutoPosition.entry_order_id == entry_order_id)
        ).scalar_one_or_none()
        if pos is None:
            return None
        pos.status = "closed"
        pos.close_reason = reason
        pos.updated_at = datetime.utcnow()
        s.commit()
        s.refresh(pos)
        return _auto_position_row(pos)


def auto_position_cancel(entry_order_id: str) -> dict | None:
    with Session(engine) as s:
        pos = s.execute(
            select(AutoPosition).where(AutoPosition.entry_order_id == entry_order_id)
        ).scalar_one_or_none()
        if pos is None:
            return None
        pos.status = "cancelled"
        pos.updated_at = datetime.utcnow()
        s.commit()
        s.refresh(pos)
        return _auto_position_row(pos)


def auto_position_list(status: str | None = None) -> list[dict]:
    with Session(engine) as s:
        q = select(AutoPosition).order_by(AutoPosition.created_at.desc())
        if status:
            q = q.where(AutoPosition.status == status)
        rows = s.execute(q).scalars().all()
        return [_auto_position_row(r) for r in rows]


# ── PaperSession public API ───────────────────────────────────────────────────

def _paper_session_row(r: PaperSession) -> dict:
    return {
        "id":           r.id,
        "session_key":  r.session_key,
        "symbols":      r.symbols,
        "started_at":   r.started_at.isoformat() if r.started_at else None,
        "ended_at":     r.ended_at.isoformat() if r.ended_at else None,
        "total_pnl":    float(r.total_pnl) if r.total_pnl is not None else 0.0,
        "wins":         r.wins,
        "losses":       r.losses,
        "total_trades": r.total_trades,
        "config":       json.loads(r.config_json) if r.config_json else None,
    }


def _paper_trade_row(r: PaperTrade) -> dict:
    return {
        "id":             r.id,
        "session_key":    r.session_key,
        "symbol":         r.symbol,
        "side":           r.side,
        "quantity":       r.quantity,
        "entry_order_id": r.entry_order_id,
        "entry_price":    float(r.entry_price) if r.entry_price is not None else None,
        "profit_target":  float(r.profit_target) if r.profit_target is not None else None,
        "stop_price":     float(r.stop_price) if r.stop_price is not None else None,
        "exit_price":     float(r.exit_price) if r.exit_price is not None else None,
        "exit_type":      r.exit_type,
        "realized_pnl":   float(r.realized_pnl) if r.realized_pnl is not None else None,
        "status":         r.status,
        "entry_time":     r.entry_time.isoformat() if r.entry_time else None,
        "exit_time":      r.exit_time.isoformat() if r.exit_time else None,
    }


def paper_session_create(session_key: str, symbols: list[str], config: dict | None = None) -> dict:
    with Session(engine) as s:
        row = PaperSession(
            session_key=session_key,
            symbols=",".join(symbols),
            config_json=json.dumps(config) if config else None,
        )
        s.add(row)
        s.commit()
        s.refresh(row)
        return _paper_session_row(row)


def paper_session_close(session_key: str) -> dict | None:
    with Session(engine) as s:
        sess = s.execute(
            select(PaperSession).where(PaperSession.session_key == session_key)
        ).scalar_one_or_none()
        if sess is None:
            return None
        trades = s.execute(
            select(PaperTrade)
            .where(PaperTrade.session_key == session_key)
            .where(PaperTrade.status == "closed")
        ).scalars().all()
        sess.ended_at    = datetime.utcnow()
        sess.total_pnl   = sum(float(t.realized_pnl or 0) for t in trades)
        sess.wins        = sum(1 for t in trades if (t.realized_pnl or 0) > 0)
        sess.losses      = sum(1 for t in trades if (t.realized_pnl or 0) < 0)
        sess.total_trades= len(trades)
        s.commit()
        s.refresh(sess)
        return _paper_session_row(sess)


def paper_session_list(limit: int = 30) -> list[dict]:
    with Session(engine) as s:
        rows = s.execute(
            select(PaperSession).order_by(PaperSession.started_at.desc()).limit(limit)
        ).scalars().all()
        return [_paper_session_row(r) for r in rows]


def paper_trade_open(
    *,
    session_key: str,
    symbol: str,
    side: str,
    quantity: int,
    entry_order_id: str,
    entry_price: str,
    profit_target: str,
    stop_price: str,
) -> dict:
    with Session(engine) as s:
        row = PaperTrade(
            session_key=session_key,
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_order_id=entry_order_id,
            entry_price=entry_price,
            profit_target=profit_target,
            stop_price=stop_price,
            status="open",
        )
        s.add(row)
        s.commit()
        s.refresh(row)
        return _paper_trade_row(row)


def paper_trade_close(
    *,
    session_key: str,
    symbol: str,
    exit_price: str,
    exit_type: str,
    realized_pnl: str,
) -> dict | None:
    """Close the most recent open paper trade for this symbol in this session."""
    with Session(engine) as s:
        row = s.execute(
            select(PaperTrade)
            .where(PaperTrade.session_key == session_key)
            .where(PaperTrade.symbol == symbol)
            .where(PaperTrade.status == "open")
            .order_by(PaperTrade.entry_time.desc())
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None
        row.exit_price   = exit_price
        row.exit_type    = exit_type
        row.realized_pnl = realized_pnl
        row.status       = "closed"
        row.exit_time    = datetime.utcnow()
        s.commit()
        s.refresh(row)
        return _paper_trade_row(row)


def paper_trade_close_all_open(
    session_key: str,
    exit_type: str = "eod_flat",
    exit_prices: dict[str, str | float | Decimal] | None = None,
) -> int:
    """Close still-open paper trades when exit prices are available.

    Trades without an exit price are marked unpriced instead of assigning fake zero P&L.
    """
    with Session(engine) as s:
        rows = s.execute(
            select(PaperTrade)
            .where(PaperTrade.session_key == session_key)
            .where(PaperTrade.status == "open")
        ).scalars().all()
        now = datetime.utcnow()
        for row in rows:
            raw_exit = (exit_prices or {}).get(row.symbol)
            row.exit_type = exit_type
            row.exit_time = now
            if raw_exit is None:
                row.status = "unpriced_closed"
                continue

            exit_price = Decimal(str(raw_exit))
            entry_price = Decimal(str(row.entry_price or 0))
            qty = Decimal(str(row.quantity))
            is_long = row.side == "buy"
            pnl = ((exit_price - entry_price) if is_long else (entry_price - exit_price)) * qty
            row.exit_price = exit_price
            row.realized_pnl = pnl.quantize(Decimal("0.01"))
            row.status = "closed"
        s.commit()
        return len(rows)


def paper_session_trades(session_key: str) -> list[dict]:
    with Session(engine) as s:
        rows = s.execute(
            select(PaperTrade)
            .where(PaperTrade.session_key == session_key)
            .order_by(PaperTrade.entry_time.desc())
        ).scalars().all()
        return [_paper_trade_row(r) for r in rows]
