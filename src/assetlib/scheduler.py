"""Quota-aware pacing: per-minute spacing, daily cap, sleep until UTC midnight."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from .db import DB, utc_day


def seconds_until_utc_midnight(now: datetime | None = None, margin_s: float = 20.0) -> float:
    n = now or datetime.now(UTC)
    nxt = (n + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (nxt - n).total_seconds() + margin_s


@dataclass
class QuotaScheduler:
    db: DB
    rpm: float = 18.0
    daily_cap: int | None = None  # None = unknown, rely on the server's daily 429
    _last_start: float = field(default=0.0)

    @classmethod
    def from_db(cls, db: DB, default_rpm: float, default_cap: int | None) -> QuotaScheduler:
        rpm = float(db.get("rpm", str(default_rpm)) or default_rpm)
        cap_s = db.get("daily_cap")
        cap = int(cap_s) if cap_s not in (None, "", "None") else default_cap
        return cls(db=db, rpm=rpm, daily_cap=cap)

    @property
    def min_interval(self) -> float:
        return 60.0 / max(self.rpm, 0.1)

    def wait_needed(self, now: float | None = None) -> float:
        t = now if now is not None else time.monotonic()
        return max(0.0, self._last_start + self.min_interval - t) if self._last_start else 0.0

    def mark_start(self, now: float | None = None) -> None:
        self._last_start = now if now is not None else time.monotonic()

    def daily_sleep(self, now: datetime | None = None) -> float:
        """Seconds to sleep because today's quota is gone (0 if requests may still be sent)."""
        q = self.db.quota_today(utc_day() if now is None else now.strftime("%Y-%m-%d"))
        if q["daily_exhausted_at"] or (self.daily_cap is not None and q["requests"] >= self.daily_cap):
            return seconds_until_utc_midnight(now)
        return 0.0

    def on_rate_limited(self, daily: bool, retry_after: float | None) -> float:
        """Record a 429 and return how long to back off."""
        self.db.bump_quota(0, rate_limited=True)
        if daily:
            q = self.db.quota_today()
            self.db.mark_daily_exhausted()
            self.db.set("daily_cap_observed", q["requests"])
            self.db.event("daily_quota_exhausted", requests=q["requests"], images=q["images"])
            return seconds_until_utc_midnight()
        # per-minute limit hit: slow down 10 % durably, honour Retry-After
        self.rpm = max(1.0, self.rpm * 0.9)
        self.db.set("rpm", round(self.rpm, 2))
        self.db.event("minute_rate_limited", rpm=self.rpm, retry_after=retry_after)
        return max(retry_after or 0.0, 60.0)
