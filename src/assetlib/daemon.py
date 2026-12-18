"""Generation daemon: whitelist refresh, queue top-up, paced generation, storage, slicing.

Exit codes: 0 normal stop, 3 cost incident / HALT (supervisor must not restart).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import time
from collections import deque
from decimal import Decimal
from typing import Any

from . import config
from .client import ApiError, OpenRouterClient, RateLimited
from .db import DB, now_iso
from .guard import CostGuard, CostGuardError, CostIncident, ModelNotWhitelisted, PipelineHalted, halt
from .process import Processor
from .sampler import CoverageSampler, Taxonomy
from .scheduler import QuotaScheduler
from .storage import save_raw

log = logging.getLogger("assetlib.daemon")
EXIT_HALT = 3


class Daemon:
    def __init__(self) -> None:
        config.ensure_dirs()
        self.db = DB()
        self.guard = CostGuard()
        self.client = OpenRouterClient(self.guard)
        self.sched = QuotaScheduler.from_db(self.db, config.DEFAULT_RPM, None)
        self.tax = Taxonomy.load()
        self.processor = Processor(self.db)
        self.stop = asyncio.Event()
        self.recent: deque[bool] = deque(maxlen=50)
        self.verify_tasks: set[asyncio.Task[Any]] = set()

    def models(self) -> list[str]:
        raw = self.db.get("models", config.PRIMARY_MODEL) or config.PRIMARY_MODEL
        return [m for m in raw.split(",") if m]

    def sampler(self, model: str) -> CoverageSampler:
        n = int(self.db.get("n_per_request", "6") or 6)
        override_raw = self.db.get("grid_override")
        override = {k: (tuple(v) if v else None) for k, v in json.loads(override_raw).items()} if override_raw else {}
        return CoverageSampler(self.db, self.tax, model, n, grid_override=override)

    async def sleep(self, seconds: float, why: str) -> None:
        if seconds <= 0:
            return
        self.db.set(
            "sleeping_until",
            now_iso() if seconds < 1 else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds)),
        )
        self.db.set("sleep_reason", why)
        log.info("sleep %.0fs: %s", seconds, why)
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=seconds)
        except TimeoutError:
            pass
        self.db.set("sleep_reason", "")

    async def refresh(self) -> bool:
        try:
            allowed = await self.client.refresh_whitelist()
        except Exception as e:
            log.warning("whitelist refresh failed: %r", e)
            self.db.event("whitelist_refresh_failed", error=repr(e))
            return False
        try:
            usage = await self.client.key_usage()
        except Exception as e:
            usage = None
            log.warning("key usage check failed: %r", e)
        if usage is not None:
            base = self.db.get("key_usage_baseline")
            if base is None:
                self.db.set("key_usage_baseline", usage)
            else:
                self.db.set("key_usage_last", usage)
                self.guard.check_cost(
                    "account",
                    Decimal(str(usage)) - Decimal(base),
                    {"phase": "key-usage", "baseline": base, "usage": usage},
                )
        self.db.set("whitelist", ",".join(sorted(allowed)))
        self.db.set("whitelist_at", now_iso())
        usable = [m for m in self.models() if m in allowed]
        if not usable:
            self.db.event("no_free_image_model", configured=self.models())
        return bool(usable)

    def _verify_later(self, gen_id: str, model: str) -> None:
        async def _run() -> None:
            try:
                cost = await self.client.verify_generation_cost(gen_id, model)
                self.db.conn.execute(
                    "UPDATE generations SET cost_verified=? WHERE generation_id=?",
                    ("unavailable" if cost is None else str(cost), gen_id),
                )
            except CostIncident:
                log.critical("cost incident on post-hoc verification of %s", gen_id)
                self.stop.set()
            except Exception as e:
                log.warning("verify %s failed: %r", gen_id, e)

        t = asyncio.create_task(_run())
        self.verify_tasks.add(t)
        t.add_done_callback(self.verify_tasks.discard)

    async def one(self) -> None:
        job = self.db.claim_next()
        if job is None:
            return
        self.sched.mark_start()
        try:
            res = await self.client.generate_images(job["model"], job["prompt"], n=job["n"], aspect_ratio=job["aspect"])
        except RateLimited as e:
            self.db.requeue(job["id"], str(e), max_attempts=99)
            self.db.conn.execute("UPDATE jobs SET attempts=attempts-1 WHERE id=?", (job["id"],))
            backoff = self.sched.on_rate_limited(e.is_daily, e.retry_after)
            log.warning("429 daily=%s headers=%s", e.is_daily, e.headers)
            await self.sleep(backoff, "daily quota exhausted" if e.is_daily else "per-minute rate limit")
            return
        except ModelNotWhitelisted as e:
            # nothing was sent; model left the free whitelist (e.g. expired). Not a cost incident.
            self.db.requeue(job["id"], str(e), max_attempts=99)
            self.db.event("model_not_whitelisted", job=job["id"], error=str(e))
            await self.sleep(600, "model not on whitelist")
            return
        except CostGuardError:
            self.db.requeue(job["id"], "guard")
            raise
        except ApiError as e:
            self.recent.append(False)
            self.db.event("api_error", job=job["id"], status=e.status, body=e.body[:500])
            if e.status in (401, 402, 403):
                self.db.requeue(job["id"], str(e), max_attempts=99)
                await self.sleep(1800, f"HTTP {e.status}: auth/credit problem, check logs")
            elif e.status == 400 or e.status == 422:
                self.db.finish_job(job["id"], "failed", e.body[:500])  # prompt rejected (moderation, params)
            else:
                self.db.requeue(job["id"], str(e))
            return
        except Exception as e:
            self.recent.append(False)
            self.db.requeue(job["id"], repr(e))
            self.db.event("gen_exception", job=job["id"], error=repr(e))
            return

        self.recent.append(bool(res.images))
        self.db.conn.execute(
            "INSERT INTO generations(job_id,ts,model,generation_id,cost,latency_s,n_images,rate_headers,meta)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (
                job["id"],
                now_iso(),
                res.model,
                res.generation_id,
                None if res.cost is None else str(res.cost),
                res.latency_s,
                len(res.images),
                json.dumps(res.rate_headers),
                json.dumps(res.raw_meta, default=str),
            ),
        )
        self.db.bump_quota(len(res.images))
        if res.rate_headers:
            self.db.set("last_rate_headers", json.dumps(res.rate_headers))
        spec = json.loads(job["spec"])
        for i, im in enumerate(res.images):
            raw_id = f"{job['id']}-{i}"
            meta = {
                "job_id": job["id"],
                "index": i,
                "prompt": job["prompt"],
                "model": res.model,
                "params": {"n": job["n"], "aspect_ratio": job["aspect"]},
                "spec": spec,
                "generation_id": res.generation_id,
                "cost_reported": res.cost,
                "usage": res.usage,
                "latency_s": round(res.latency_s, 2),
                "media_type": im.media_type,
                "timestamp": now_iso(),
            }
            path, sha, w, h = save_raw(raw_id, im.data, meta)
            self.db.conn.execute(
                "INSERT OR REPLACE INTO raw_images(id,job_id,path,sha256,width,height) VALUES(?,?,?,?,?,?)",
                (raw_id, job["id"], str(path.relative_to(config.ROOT)), sha, w, h),
            )
        self.db.finish_job(job["id"], "done" if res.images else "failed", None if res.images else "no image returned")
        if res.generation_id:
            self._verify_later(res.generation_id, res.model)
        # slicing runs in the separate processor loop (scripts/supervise.sh) to keep request pacing tight

    async def run(self) -> int:
        n = self.db.recover_running()
        log.info("daemon start pid=%s recovered=%s", os.getpid(), n)
        self.db.event("daemon_start", pid=os.getpid(), recovered=n)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop.set)
        try:
            while not self.stop.is_set():
                if self.guard.is_halted():
                    log.critical("HALT present, exiting")
                    return EXIT_HALT
                free_gb = shutil.disk_usage(config.ROOT).free / 1e9
                if free_gb < float(self.db.get("min_free_gb", "15") or 15):
                    self.db.event("low_disk", free_gb=round(free_gb, 1))
                    await self.sleep(600, f"low disk space ({free_gb:.1f} GB free)")
                    continue
                if config.PAUSE_FILE.exists():
                    await self.sleep(30, "operator pause")
                    continue
                if self.guard.needs_refresh() and not await self.refresh():
                    await self.sleep(300, "whitelist refresh failed or no usable free model")
                    continue
                usable = [m for m in self.models() if m in self.guard.whitelist]
                if not usable:
                    await self.sleep(600, "no configured model on the zero-cost whitelist")
                    self.guard.refreshed_at = 0.0
                    continue
                target = int(self.db.get("queue_target", "1500") or 1500)
                if self.db.queued_count() < target // 2:
                    added = self.sampler(usable[0]).fill(target)
                    self.db.event("queue_fill", added=added)
                d = self.sched.daily_sleep()
                if d:
                    await self.sleep(d, "daily quota reached, waiting for UTC midnight")
                    continue
                if len(self.recent) >= 20 and self.recent.count(False) / len(self.recent) > 0.10:
                    self.db.event("systemic_failure_pause", fail_rate=self.recent.count(False) / len(self.recent))
                    self.recent.clear()
                    await self.sleep(900, "failure rate >10%, cooling down")
                    continue
                await self.sleep(self.sched.wait_needed(), "pacing")
                await self.one()
        except (CostIncident, PipelineHalted) as e:
            log.critical("cost guard stop: %s", e)
            return EXIT_HALT
        except CostGuardError as e:
            # whitelist problem is not a cost incident but must never be bypassed
            log.error("guard refused request: %s", e)
            halt("guard refused a queued request", {"error": str(e)})
            return EXIT_HALT
        finally:
            for t in list(self.verify_tasks):
                try:
                    await asyncio.wait_for(t, 30)
                except Exception:
                    pass
            await self.client.aclose()
            self.db.event("daemon_stop", pid=os.getpid())
        return EXIT_HALT if self.guard.is_halted() else 0


def main() -> int:
    config.ensure_dirs()
    logging.basicConfig(
        filename=config.LOG_FILE, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    config.PID_FILE.write_text(str(os.getpid()))
    try:
        return asyncio.run(Daemon().run())
    finally:
        try:
            config.PID_FILE.unlink()
        except FileNotFoundError:
            pass
