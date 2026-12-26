"""The daily job: Trade Research value, S3 backup, and when it is due."""
from __future__ import annotations

import gzip
import sqlite3
import sys
from datetime import date, datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from api import analytics as an
from api import database
from api.database import DailySummary

DAY = date(2026, 11, 12)


def et(h, m, s=0):
    return datetime(2026, 11, 12, h, m, s, tzinfo=ZoneInfo("America/New_York"))


def test_backup_uploads_a_consistent_gzip_copy(monkeypatch, tmp_path):
    uploads = []

    class FakeS3:
        def upload_file(self, path, bucket, key, ExtraArgs=None):
            with gzip.open(path) as f:
                (tmp_path / "restored.db").write_bytes(f.read())
            uploads.append((bucket, key, ExtraArgs))

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: FakeS3()))
    monkeypatch.setenv("BACKUP_S3_BUCKET", "my-bucket")
    result = an.run_daily(DAY)
    an.run_daily(DAY)                                   # rerun replaces, doesn't duplicate
    assert uploads[0] == ("my-bucket", "stockfinder/daily/2026-11-12.db.gz", {"ServerSideEncryption": "AES256"})
    assert result["backup_key"] == "stockfinder/daily/2026-11-12.db.gz"
    assert an.already_done(DAY)
    with Session(database.engine) as s:
        assert len(s.execute(select(DailySummary)).scalars().all()) == 1
    restored = sqlite3.connect(tmp_path / "restored.db")
    assert restored.execute("select count(*) from daily_summary").fetchone()[0] >= 0


def test_backup_failure_is_reported_not_raised(monkeypatch):
    class BrokenS3:
        def upload_file(self, *a, **k):
            raise PermissionError("AccessDenied")

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: BrokenS3()))
    monkeypatch.setenv("BACKUP_S3_BUCKET", "my-bucket")
    result = an.run_daily(DAY)
    assert "AccessDenied" in result["backup_error"]
    assert not an.already_done(DAY)


def test_daily_job_due_once_after_close():
    hours = (time(9, 30), time(16, 0))
    assert not an.daily_job_due(et(16, 15), hours, None)
    assert an.daily_job_due(et(16, 20), hours, None)
    assert not an.daily_job_due(et(16, 25), hours, DAY)
    assert not an.daily_job_due(et(16, 25), None, None)                       # holiday
    assert an.daily_job_due(et(13, 20), (time(9, 30), time(13, 0)), None)     # early close
