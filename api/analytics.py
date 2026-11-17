"""
Long-term analytics data for AutoPilot, kept in the app's own database next
to the trade journal (see the analytics tables in api/database.py).

  scan_round     every Daily Picks scan, including rounds that found nothing
  position_mark  each open AutoPilot position's price, about once a minute
  pick_outcome   after the close: what each candidate did next (entered or
                 skipped), measured on 1-minute bars against its own plan
  daily_summary  one row per trading day

The recorders (record_scan_round, record_position_mark) never raise: a
failure to write analytics must never stop trading.

run_daily() fills pick_outcome and daily_summary for one ET day and then
uploads a consistent copy of the SQLite database to S3. It is safe to rerun.
The app runs it 20 minutes after each close; by hand:

  docker exec stockfinder-stockfinder-1 python -m api.analytics run-daily [YYYY-MM-DD]
  docker exec stockfinder-stockfinder-1 python -m api.analytics backup

Backup settings (env): BACKUP_S3_BUCKET, BACKUP_S3_PREFIX (default
"stockfinder/"), AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION.
Without BACKUP_S3_BUCKET the backup is skipped and logged.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from api import database
from api.database import (DailySummary, PickOutcome, PositionMark, ScanRound,
                          TradeJournalEvent, journal_row)
from api.paper_report import skip_category

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
MARK_INTERVAL_S = 60          # one position_mark per position per minute
HORIZONS_MIN = (15, 30, 60)

# A 1-minute bar: (start time, aware), open, high, low, close
Bar = Tuple[datetime, float, float, float, float]
FetchBars = Callable[[str, date], List[Bar]]


def _engine():
    return database.engine


def _json(value) -> Optional[str]:
    return None if value is None else json.dumps(value, default=str)


def _num(value) -> Optional[float]:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def _utc_naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _et_day_bounds(day: date) -> Tuple[datetime, datetime]:
    """[start, end) of an ET calendar day as naive UTC (how the journal stores time)."""
    start = datetime.combine(day, time(0), tzinfo=_ET)
    return _utc_naive(start), _utc_naive(start + timedelta(days=1))


# ── Recorders (called from the trading loops; never raise) ────────────────────

def record_scan_round(*, strategy: str, paper_mode: bool, snapshot: dict, decisions: Sequence[dict],
                      regime: Optional[dict], duration_ms: Optional[int]) -> None:
    try:
        counts = Counter(d.get("decision") for d in decisions)
        with Session(_engine()) as s:
            s.add(ScanRound(
                trade_date=datetime.now(_ET).date().isoformat(),
                strategy=strategy,
                paper_mode=paper_mode,
                phase=snapshot.get("phase"),
                universe=(snapshot.get("universe") or {}).get("source"),
                snapshot_at=snapshot.get("snapshot_at"),
                watchlist_count=len(snapshot.get("watchlist") or []),
                setups_count=len(snapshot.get("setups") or []),
                entered=counts.get("entered", 0),
                skipped=counts.get("skipped", 0),
                failed=counts.get("failed", 0),
                duration_ms=duration_ms,
                decisions=_json([{"symbol": d.get("symbol"), "decision": d.get("decision"),
                                  "reason": (d.get("reasons") or [None])[0]} for d in decisions]),
                regime=_json(regime),
                warnings=_json(snapshot.get("warnings") or None),
            ))
            s.commit()
    except Exception:
        logger.exception("analytics: could not record scan round")


def record_position_mark(symbol: str, ts: dict, quote: dict, now: Optional[datetime] = None) -> None:
    """Record one price mark for an open position (ts is AutoTrader's per-position state).

    Throttled to one mark per MARK_INTERVAL_S per position via ts["_marked_at"].
    """
    try:
        now = now or datetime.now(timezone.utc)
        last_mark = ts.get("_marked_at")
        if last_mark and (now - last_mark).total_seconds() < MARK_INTERVAL_S:
            return
        ts["_marked_at"] = now
        side = ts.get("side")
        sgn = 1 if side == "buy" else -1
        entry, stop = _num(ts.get("entry_price")), _num(ts.get("initial_stop"))
        last, bid, ask = _num(quote.get("last")), _num(quote.get("bid")), _num(quote.get("ask"))
        qty = int(ts.get("quantity") or 0)
        exit_px = (bid if side == "buy" else ask) or last
        pnl = r = None
        if entry is not None and exit_px is not None:
            pnl = round(sgn * (exit_px - entry) * qty, 2)
            risk = abs(entry - stop) if stop is not None else 0
            if risk > 0:
                r = round(sgn * (exit_px - entry) / risk, 3)
        with Session(_engine()) as s:
            s.add(PositionMark(
                created_at=_utc_naive(now), entry_order_id=ts.get("entry_order_id"), symbol=symbol,
                side=side, quantity=qty, entry_price=entry, stop_price=_num(ts.get("stop_level")),
                target_price=_num(ts.get("target")), last=last, bid=bid, ask=ask,
                unrealized_pnl=pnl, r_multiple=r,
            ))
            s.commit()
    except Exception:
        logger.exception("analytics: could not record position mark for %s", symbol)


# ── After the close: what each candidate did next ─────────────────────────────

def outcome_from_bars(direction: str, decided_at: datetime, entry: float, stop: float,
                      target: Optional[float], bars: Sequence[Bar]) -> dict:
    """Follow one plan through the 1-minute bars after the decision.

    Uses only bars that start after the decision minute, so the decision
    can't see its own bar. When a bar touches both stop and target the stop
    counts (we can't tell the order inside a bar). plan_r is what the fixed
    plan would have made: +target R, -1R at the stop, or the close if neither.
    """
    sgn = 1 if direction == "long" else -1
    risk = abs(entry - stop)
    decided_at = decided_at if decided_at.tzinfo else decided_at.replace(tzinfo=timezone.utc)
    first_bar = decided_at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    after = [b for b in bars if b[0] >= first_bar]
    out: dict = {"bars": len(after)}
    if not after or risk <= 0:
        out["first_hit"] = "no_data" if not after else None
        return out

    def r_of(px: float) -> float:
        return round(sgn * (px - entry) / risk, 3)

    for minutes in HORIZONS_MIN:
        cutoff = decided_at + timedelta(minutes=minutes)
        upto = [b for b in after if b[0] <= cutoff]
        # Only report a horizon the day's bars actually reached
        out[f"price_{minutes}m"] = upto[-1][4] if upto and after[-1][0] >= cutoff - timedelta(minutes=1) else None
    out["close_price"] = after[-1][4]
    for minutes in (30, 60):
        px = out.get(f"price_{minutes}m")
        out[f"r_{minutes}m"] = r_of(px) if px is not None else None
    out["r_close"] = r_of(after[-1][4])

    best = worst = 0.0
    out["first_hit"], out["minutes_to_hit"] = "neither", None
    for start, _o, high, low, _c in after:
        fav, adv = (high, low) if sgn > 0 else (low, high)
        best, worst = max(best, r_of(fav)), min(worst, r_of(adv))
        stop_hit = sgn * (adv - stop) <= 0
        target_hit = target is not None and sgn * (fav - target) >= 0
        if stop_hit or target_hit:
            out["first_hit"] = "stop" if stop_hit else "target"
            out["minutes_to_hit"] = int((start - decided_at).total_seconds() // 60) + 1
            break
    out["mfe_r"], out["mae_r"] = best, worst
    if out["first_hit"] == "stop":
        out["plan_r"] = -1.0
    elif out["first_hit"] == "target":
        out["plan_r"] = r_of(target)
    else:
        out["plan_r"] = out["r_close"]
    return out


def tradier_bars(api_key: Optional[str] = None) -> FetchBars:
    """1-minute regular-session bars from Tradier timesales (about 20 days back)."""
    from stock_finder.providers.tradier_provider import TradierMarketProvider

    provider = TradierMarketProvider(api_key=api_key or os.environ.get("TRADIER_API_KEY"))

    def fetch(symbol: str, day: date) -> List[Bar]:
        data = provider._get("v1/markets/timesales", {
            "symbol": symbol, "interval": "1min", "start": f"{day} 09:30",
            "end": f"{day} 16:00", "session_filter": "open",
        })
        raw = (data.get("series") or {}).get("data") or []
        if isinstance(raw, dict):
            raw = [raw]
        bars = []
        for row in raw:
            try:
                start = datetime.fromisoformat(row["time"]).replace(tzinfo=_ET)
                bars.append((start, float(row["open"]), float(row["high"]),
                             float(row["low"]), float(row["close"])))
            except (KeyError, TypeError, ValueError):
                continue
        return sorted(bars)

    return fetch


def _day_events(day: date, event_types: Sequence[str]) -> List[dict]:
    start, end = _et_day_bounds(day)
    with Session(_engine()) as s:
        rows = s.execute(
            select(TradeJournalEvent)
            .where(TradeJournalEvent.event_type.in_(list(event_types)))
            .where(TradeJournalEvent.created_at >= start)
            .where(TradeJournalEvent.created_at < end)
            .order_by(TradeJournalEvent.id)
        ).scalars().all()
        return [journal_row(r) for r in rows]


def compute_pick_outcomes(day: date, fetch_bars: FetchBars) -> int:
    """(Re)compute pick_outcome rows for every pick_candidate of an ET day."""
    candidates = _day_events(day, ["pick_candidate"])
    bars_by_symbol: Dict[str, List[Bar]] = {}
    rows = []
    for c in candidates:
        payload = c.get("payload") or {}
        plan = payload.get("plan") or {}
        setup = payload.get("setup") or {}
        entry, stop = _num(plan.get("entry_price")), _num(plan.get("stop_price"))
        target = _num(plan.get("target_price"))
        direction = plan.get("direction") or ("long" if c.get("side") == "buy" else "short")
        symbol = c["symbol"]
        decided_at = datetime.fromisoformat(c["created_at"]).replace(tzinfo=timezone.utc)
        reasons = c.get("reasons") or []
        row = {
            "journal_id": c["id"], "trade_date": day.isoformat(), "symbol": symbol,
            "direction": direction, "status": c.get("status"),
            "skip_category": skip_category(reasons[0]) if c.get("status") != "entered" and reasons else None,
            "setup": setup.get("setup"), "decided_at": _utc_naive(decided_at),
            "entry_price": entry, "stop_price": stop, "target_price": target,
        }
        if entry is not None and stop is not None:
            if symbol not in bars_by_symbol:
                try:
                    bars_by_symbol[symbol] = fetch_bars(symbol, day)
                except Exception:
                    logger.exception("analytics: no bars for %s on %s", symbol, day)
                    bars_by_symbol[symbol] = []
            row.update(outcome_from_bars(direction, decided_at, entry, stop, target, bars_by_symbol[symbol]))
        rows.append(row)

    columns = {c.name for c in PickOutcome.__table__.columns}
    with Session(_engine()) as s:
        ids = [r["journal_id"] for r in rows]
        if ids:
            s.execute(delete(PickOutcome).where(PickOutcome.journal_id.in_(ids)))
        for r in rows:
            s.add(PickOutcome(**{k: v for k, v in r.items() if k in columns}))
        s.commit()
    return len(rows)


# ── Daily summary ─────────────────────────────────────────────────────────────

def build_daily_summary(day: date, backup_key: Optional[str] = None) -> dict:
    """Upsert the daily_summary row for an ET day from the journal and analytics tables."""
    events = _day_events(day, ["pick_candidate", "auto_exit_filled", "auto_session"])
    candidates = [e for e in events if e["event_type"] == "pick_candidate"]
    exits = [e for e in events if e["event_type"] == "auto_exit_filled"]
    sessions = [e for e in events if e["event_type"] == "auto_session" and e["status"] == "started"]

    risk_by_order = {}
    for c in candidates:
        plan = (c.get("payload") or {}).get("plan") or {}
        stop_d, qty = _num(plan.get("stop_loss")), _num(plan.get("quantity"))
        if c.get("status") == "entered" and c.get("order_id") and stop_d and qty:
            risk_by_order[c["order_id"]] = stop_d * qty

    pnls, rs = [], []
    for e in exits:
        payload = e.get("payload") or {}
        pnl = _num(payload.get("realized_pnl"))
        if pnl is None:
            continue
        pnls.append(pnl)
        risk = risk_by_order.get(payload.get("entry_order_id"))
        if risk:
            rs.append(pnl / risk)

    skipped = [c for c in candidates if c.get("status") != "entered"]
    skip_reasons = Counter(skip_category((c.get("reasons") or ["other"])[0]) for c in skipped)

    start, end = _et_day_bounds(day)
    with Session(_engine()) as s:
        rounds = s.execute(select(ScanRound).where(ScanRound.trade_date == day.isoformat())
                           .order_by(ScanRound.id)).scalars().all()
        with_regime = [r for r in rounds if r.regime]
        skipped_plan_r = [float(o.plan_r) for o in s.execute(
            select(PickOutcome).where(PickOutcome.trade_date == day.isoformat())
            .where(PickOutcome.status != "entered")).scalars() if o.plan_r is not None]

        values = {
            "trades": len(pnls),
            "wins": sum(1 for p in pnls if p > 0),
            "losses": sum(1 for p in pnls if p < 0),
            "realized_pnl": round(sum(pnls), 2),
            "total_r": round(sum(rs), 3) if rs else None,
            "scan_rounds": len(rounds),
            "setups_seen": len(candidates),
            "entered": len(candidates) - len(skipped),
            "skipped": len(skipped),
            "skip_reasons": _json(dict(skip_reasons)),
            "skipped_plan_r": round(sum(skipped_plan_r), 3) if skipped_plan_r else None,
            "regime_open": with_regime[0].regime if with_regime else None,
            "regime_close": with_regime[-1].regime if with_regime else None,
            "config": _json(sessions[-1].get("payload")) if sessions else None,
        }
        row = s.execute(select(DailySummary).where(DailySummary.trade_date == day.isoformat())).scalar_one_or_none()
        if row is None:
            row = DailySummary(trade_date=day.isoformat())
            s.add(row)
        for k, v in values.items():
            setattr(row, k, v)
        if backup_key:
            row.backup_key = backup_key
        s.commit()
    return {"trade_date": day.isoformat(), **values, "backup_key": backup_key}


# ── Backup to S3 ──────────────────────────────────────────────────────────────

def _sqlite_path() -> Optional[str]:
    url = str(_engine().url)
    if not url.startswith("sqlite:///"):
        return None
    return url[len("sqlite:///"):]


def backup_to_s3(day: Optional[date] = None) -> Optional[str]:
    """Upload a consistent gzip copy of the SQLite database. Returns the S3 key, or None if skipped."""
    bucket = os.environ.get("BACKUP_S3_BUCKET", "").strip()
    if not bucket:
        logger.warning("analytics: BACKUP_S3_BUCKET is not set; skipping the S3 backup")
        return None
    path = _sqlite_path()
    if not path or not os.path.exists(path):
        logger.warning("analytics: not a SQLite database file (%s); skipping the S3 backup", path)
        return None
    import boto3

    day = day or datetime.now(_ET).date()
    prefix = os.environ.get("BACKUP_S3_PREFIX", "stockfinder/")
    key = f"{prefix}daily/{day.isoformat()}.db.gz"
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "stockfinder.db")
        # SQLite's online backup API: a consistent snapshot while the app keeps writing
        src, dst = sqlite3.connect(path), sqlite3.connect(copy)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        gz = copy + ".gz"
        with open(copy, "rb") as fin, gzip.open(gz, "wb") as fout:
            shutil.copyfileobj(fin, fout)
        boto3.client("s3").upload_file(gz, bucket, key, ExtraArgs={"ServerSideEncryption": "AES256"})
    logger.info("analytics: database backed up to s3://%s/%s", bucket, key)
    return key


# ── The daily job ─────────────────────────────────────────────────────────────

RUN_AFTER_CLOSE = timedelta(minutes=20)   # AutoPilot stops at close + 10 min


def daily_job_due(now_et: datetime, hours: Optional[Tuple[time, time]], done_on: Optional[date]) -> bool:
    """True once per trading day, from 20 minutes after the close until midnight ET.

    (Tradier timesales for the day are reliable until then; a missed day can
    still be rerun by hand for about 20 days.)
    """
    if not hours or done_on == now_et.date():
        return False
    run_at = (datetime.combine(now_et.date(), hours[1]) + RUN_AFTER_CLOSE).time()
    return now_et.time() >= run_at


def already_done(day: date) -> bool:
    """A summary with a backup key already exists for the day (survives restarts)."""
    with Session(_engine()) as s:
        row = s.execute(select(DailySummary).where(DailySummary.trade_date == day.isoformat())).scalar_one_or_none()
        return bool(row and row.backup_key)


def run_daily(day: Optional[date] = None, fetch_bars: Optional[FetchBars] = None, backup: bool = True) -> dict:
    """Outcomes + summary for one ET day, then the S3 backup. Safe to rerun."""
    day = day or datetime.now(_ET).date()
    result: dict = {"trade_date": day.isoformat()}
    try:
        result["pick_outcomes"] = compute_pick_outcomes(day, fetch_bars or tradier_bars())
    except Exception as exc:
        logger.exception("analytics: pick outcomes failed for %s", day)
        result["pick_outcomes_error"] = type(exc).__name__
    key = None
    if backup:
        try:
            build_daily_summary(day)          # so the backup already holds today's summary
            key = backup_to_s3(day)
        except Exception as exc:
            logger.exception("analytics: S3 backup failed for %s", day)
            result["backup_error"] = f"{type(exc).__name__}: {exc}"
    result["summary"] = build_daily_summary(day, backup_key=key)
    from api import performance  # Trade Research account value at the close (never raises)
    result["trade_research_day"] = performance.record_trade_research_day(day)
    logger.info("analytics: daily run %s", {k: v for k, v in result.items() if k != "summary"})
    return result


def _main(argv: List[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    database.init_db()
    if not argv or argv[0] not in {"run-daily", "backup"}:
        print(__doc__)
        return 2
    day = date.fromisoformat(argv[1]) if len(argv) > 1 else None
    if argv[0] == "backup":
        print(backup_to_s3(day))
        return 0
    print(json.dumps(run_daily(day), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
