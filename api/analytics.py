"""
The daily job, run 20 minutes after each close: record the Trade Research paper
account's value, then upload a consistent copy of the SQLite database to S3.
It is safe to rerun. By hand:

  docker exec stockfinder-stockfinder-1 python -m api.analytics run-daily [YYYY-MM-DD]
  docker exec stockfinder-stockfinder-1 python -m api.analytics backup

daily_summary keeps one row per day with the backup key, so a restart does not
repeat the job. Backup settings (env): BACKUP_S3_BUCKET, BACKUP_S3_PREFIX
(default "stockfinder/"), AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION.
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
from datetime import date, datetime, time, timedelta
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from api import database
from api.database import DailySummary

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")


def _engine():
    return database.engine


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

RUN_AFTER_CLOSE = timedelta(minutes=20)   # closing prices have settled


def daily_job_due(now_et: datetime, hours: Optional[Tuple[time, time]], done_on: Optional[date]) -> bool:
    """True once per trading day, from 20 minutes after the close until midnight ET.

    """
    if not hours or done_on == now_et.date():
        return False
    run_at = (datetime.combine(now_et.date(), hours[1]) + RUN_AFTER_CLOSE).time()
    return now_et.time() >= run_at


def already_done(day: date) -> bool:
    """A row with a backup key already exists for the day (survives restarts)."""
    with Session(_engine()) as s:
        row = s.execute(select(DailySummary).where(DailySummary.trade_date == day.isoformat())).scalar_one_or_none()
        return bool(row and row.backup_key)


def _record_backup(day: date, key: str) -> None:
    with Session(_engine()) as s:
        row = s.execute(select(DailySummary).where(DailySummary.trade_date == day.isoformat())).scalar_one_or_none()
        if row is None:
            row = DailySummary(trade_date=day.isoformat())
            s.add(row)
        row.backup_key = key
        s.commit()


def run_daily(day: Optional[date] = None, backup: bool = True) -> dict:
    """Trade Research value for one ET day, then the S3 backup. Safe to rerun."""
    day = day or datetime.now(_ET).date()
    result: dict = {"trade_date": day.isoformat()}
    from api import performance  # never raises
    result["trade_research_day"] = performance.record_trade_research_day(day)
    if backup:
        try:
            key = backup_to_s3(day)
            if key:
                _record_backup(day, key)
            result["backup_key"] = key
        except Exception as exc:
            logger.exception("analytics: S3 backup failed for %s", day)
            result["backup_error"] = f"{type(exc).__name__}: {exc}"
    logger.info("analytics: daily run %s", result)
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
