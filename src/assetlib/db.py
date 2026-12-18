"""SQLite persistence: job queue, generations, raw images, assets, quota counters."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  priority REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'queued',
  attempts INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL,
  model TEXT NOT NULL,
  prompt TEXT NOT NULL,
  n INTEGER NOT NULL,
  aspect TEXT,
  grid TEXT,
  cell TEXT NOT NULL,
  spec TEXT NOT NULL,
  error TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, priority DESC, created);
CREATE TABLE IF NOT EXISTS generations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  model TEXT NOT NULL,
  generation_id TEXT,
  cost TEXT,
  cost_verified TEXT,
  latency_s REAL,
  n_images INTEGER,
  rate_headers TEXT,
  meta TEXT
);
CREATE TABLE IF NOT EXISTS raw_images (
  id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL,
  path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  width INTEGER, height INTEGER,
  sliced INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'ok'
);
CREATE TABLE IF NOT EXISTS assets (
  id TEXT PRIMARY KEY,
  raw_id TEXT NOT NULL,
  path TEXT NOT NULL,
  category TEXT NOT NULL,
  subcategory TEXT NOT NULL,
  cell TEXT NOT NULL,
  derived INTEGER NOT NULL DEFAULT 0,
  parent_id TEXT,
  status TEXT NOT NULL DEFAULT 'ok',
  near_duplicate INTEGER NOT NULL DEFAULT 0,
  scores TEXT NOT NULL DEFAULT '{}',
  tags TEXT NOT NULL DEFAULT '{}',
  embedded INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS assets_cell ON assets(cell);
CREATE TABLE IF NOT EXISTS embeddings (asset_id TEXT PRIMARY KEY, vec BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS quota (
  day TEXT PRIMARY KEY,
  requests INTEGER NOT NULL DEFAULT 0,
  images INTEGER NOT NULL DEFAULT 0,
  rate_limited INTEGER NOT NULL DEFAULT 0,
  daily_exhausted_at TEXT
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cell_weights (cell TEXT PRIMARY KEY, weight REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events (ts TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL);
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def utc_day() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def job_hash(spec: Mapping[str, Any]) -> str:
    blob = json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()[:20]


class DB:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or config.DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=60, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    # --- kv / events -------------------------------------------------------
    def get(self, key: str, default: str | None = None) -> str | None:
        r = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r[0] if r else default

    def set(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT OR REPLACE INTO kv(key,value) VALUES(?,?)", (key, str(value)))

    def event(self, kind: str, **data: Any) -> None:
        self.conn.execute("INSERT INTO events VALUES(?,?,?)", (now_iso(), kind, json.dumps(data, default=str)))

    # --- jobs --------------------------------------------------------------
    def enqueue(
        self,
        *,
        spec: Mapping[str, Any],
        kind: str,
        model: str,
        prompt: str,
        n: int,
        aspect: str | None,
        grid: str | None,
        cell: str,
        priority: float = 0.0,
    ) -> bool:
        """Insert a job; returns False if an identical job already exists (idempotent)."""
        jid = job_hash({"spec": spec, "model": model, "prompt": prompt, "n": n, "aspect": aspect, "grid": grid})
        ts = now_iso()
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO jobs(id,created,updated,priority,kind,model,prompt,n,aspect,grid,cell,spec)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (jid, ts, ts, priority, kind, model, prompt, n, aspect, grid, cell, json.dumps(spec, sort_keys=True)),
        )
        return cur.rowcount == 1

    def claim_next(self) -> sqlite3.Row | None:
        with self.tx() as c:
            r: sqlite3.Row | None = c.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY priority DESC, created LIMIT 1"
            ).fetchone()
            if r is None:
                return None
            c.execute(
                "UPDATE jobs SET status='running', attempts=attempts+1, updated=? WHERE id=?", (now_iso(), r["id"])
            )
        return r

    def finish_job(self, jid: str, status: str, error: str | None = None) -> None:
        self.conn.execute("UPDATE jobs SET status=?, error=?, updated=? WHERE id=?", (status, error, now_iso(), jid))

    def requeue(self, jid: str, error: str | None = None, max_attempts: int = 3) -> None:
        self.conn.execute(
            "UPDATE jobs SET status=CASE WHEN attempts>=? THEN 'failed' ELSE 'queued' END, error=?, updated=? WHERE id=?",
            (max_attempts, error, now_iso(), jid),
        )

    def recover_running(self) -> int:
        """After a crash, jobs left 'running' go back to the queue (no generation was recorded)."""
        cur = self.conn.execute(
            "UPDATE jobs SET status='queued', updated=? WHERE status='running'"
            " AND id NOT IN (SELECT job_id FROM generations)",
            (now_iso(),),
        )
        self.conn.execute(
            "UPDATE jobs SET status='done', updated=? WHERE status='running' AND id IN (SELECT job_id FROM generations)",
            (now_iso(),),
        )
        return cur.rowcount

    def queued_count(self) -> int:
        return int(self.conn.execute("SELECT count(*) FROM jobs WHERE status='queued'").fetchone()[0])

    # --- quota -------------------------------------------------------------
    def bump_quota(self, images: int, rate_limited: bool = False, day: str | None = None) -> None:
        d = day or utc_day()
        self.conn.execute("INSERT OR IGNORE INTO quota(day) VALUES(?)", (d,))
        if rate_limited:
            self.conn.execute("UPDATE quota SET rate_limited=rate_limited+1 WHERE day=?", (d,))
        else:
            self.conn.execute("UPDATE quota SET requests=requests+1, images=images+? WHERE day=?", (images, d))

    def mark_daily_exhausted(self, day: str | None = None) -> None:
        d = day or utc_day()
        self.conn.execute("INSERT OR IGNORE INTO quota(day) VALUES(?)", (d,))
        self.conn.execute("UPDATE quota SET daily_exhausted_at=? WHERE day=?", (now_iso(), d))

    def quota_today(self, day: str | None = None) -> dict[str, Any]:
        r = self.conn.execute("SELECT * FROM quota WHERE day=?", (day or utc_day(),)).fetchone()
        return (
            dict(r)
            if r
            else {"day": day or utc_day(), "requests": 0, "images": 0, "rate_limited": 0, "daily_exhausted_at": None}
        )

    # --- weights -----------------------------------------------------------
    def cell_weight(self, cell: str) -> float:
        r = self.conn.execute("SELECT weight FROM cell_weights WHERE cell=?", (cell,)).fetchone()
        return float(r[0]) if r else 1.0

    def scale_cell_weight(self, cell: str, factor: float) -> None:
        w = max(0.05, self.cell_weight(cell) * factor)
        self.conn.execute("INSERT OR REPLACE INTO cell_weights VALUES(?,?)", (cell, w))
