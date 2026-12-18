from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from assetlib.db import DB
from assetlib.scheduler import QuotaScheduler, seconds_until_utc_midnight


def test_seconds_until_midnight() -> None:
    now = datetime(2026, 11, 25, 23, 59, 0, tzinfo=UTC)
    assert seconds_until_utc_midnight(now, margin_s=0) == 60


def test_pacing(tmp_path: Path) -> None:
    s = QuotaScheduler(DB(tmp_path / "q.db"), rpm=20)
    assert s.wait_needed(100.0) == 0.0
    s.mark_start(100.0)
    assert abs(s.wait_needed(101.0) - 2.0) < 1e-9
    assert s.wait_needed(103.0) == 0.0


def test_daily_cap_and_sleep(tmp_path: Path) -> None:
    db = DB(tmp_path / "q.db")
    s = QuotaScheduler(db, rpm=20, daily_cap=2)
    assert s.daily_sleep() == 0
    db.bump_quota(6)
    db.bump_quota(6)
    assert s.daily_sleep() > 0


def test_daily_429_records_observed_cap(tmp_path: Path) -> None:
    db = DB(tmp_path / "q.db")
    s = QuotaScheduler(db, rpm=20)
    for _ in range(5):
        db.bump_quota(6)
    wait = s.on_rate_limited(daily=True, retry_after=None)
    assert wait > 0
    assert db.get("daily_cap_observed") == "5"
    assert s.daily_sleep() > 0  # stays asleep until UTC midnight


def test_minute_429_slows_down_durably(tmp_path: Path) -> None:
    db = DB(tmp_path / "q.db")
    s = QuotaScheduler(db, rpm=20)
    assert s.on_rate_limited(daily=False, retry_after=5) == 60
    assert s.rpm == 18
    assert QuotaScheduler.from_db(db, 20, None).rpm == 18


def test_idempotent_jobs_and_crash_recovery(tmp_path: Path) -> None:
    db = DB(tmp_path / "q.db")
    kw = dict(spec={"a": 1}, kind="grid", model="m:free", prompt="p", n=6, aspect="1:1", grid="3x3", cell="a|b|c")
    assert db.enqueue(**kw)  # type: ignore[arg-type]
    assert not db.enqueue(**kw)  # type: ignore[arg-type]
    job = db.claim_next()
    assert job is not None and db.queued_count() == 0
    # simulate crash: job left running without a generation -> requeued
    assert db.recover_running() == 1
    assert db.queued_count() == 1
    job = db.claim_next()
    assert job is not None
    db.conn.execute("INSERT INTO generations(job_id,ts,model) VALUES(?,?,?)", (job["id"], "t", "m:free"))
    # crash after the generation was recorded -> marked done, never re-sent
    assert db.recover_running() == 0
    assert db.conn.execute("SELECT status FROM jobs").fetchone()[0] == "done"
