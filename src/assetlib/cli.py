"""Command line: daemon control, status, housekeeping, reports."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import config
from .db import DB

app = typer.Typer(no_args_is_help=True, add_completion=False)
con = Console()


def _pid_alive(path: os.PathLike[str]) -> int | None:
    try:
        with open(path) as fh:
            pid = int(fh.read().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


@app.command()
def daemon() -> None:
    """Run the generation daemon in the foreground (normally started by the supervisor)."""
    from .daemon import main

    raise typer.Exit(main())


@app.command()
def start() -> None:
    """Start the detached supervisor (daemon + housekeeping)."""
    raise typer.Exit(subprocess.call([str(config.ROOT / "scripts" / "start.sh")]))


@app.command()
def stop() -> None:
    """Gracefully stop supervisor and daemon."""
    raise typer.Exit(subprocess.call([str(config.ROOT / "scripts" / "stop.sh")]))


@app.command()
def pause() -> None:
    """Pause generation (daemon keeps running, sends nothing)."""
    config.PAUSE_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.PAUSE_FILE.write_text(datetime.now(UTC).isoformat())
    con.print("paused")


@app.command()
def resume() -> None:
    config.PAUSE_FILE.unlink(missing_ok=True)
    con.print("resumed")


@app.command()
def status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Throughput, quota, progress, coverage and diversity."""
    from .metrics import collect

    db = DB()
    m = collect(db)
    m["supervisor_pid"] = _pid_alive(config.STATE / "supervisor.pid")
    m["daemon_pid"] = _pid_alive(config.PID_FILE)
    m["halted"] = config.HALT_FILE.exists()
    m["paused"] = config.PAUSE_FILE.exists()
    last = db.conn.execute("SELECT ts FROM generations ORDER BY id DESC LIMIT 1").fetchone()
    m["last_generation"] = last[0] if last else None
    hr = db.conn.execute(
        "SELECT count(*), sum(n_images) FROM generations WHERE ts >= datetime('now','-1 hour')"
    ).fetchone()
    m["last_hour"] = {"requests": hr[0], "images": hr[1] or 0}
    if as_json:
        print(json.dumps(m, indent=1, default=str))
        return
    t = Table(show_header=False, box=None)
    t.add_row(
        "supervisor / daemon",
        f"{m['supervisor_pid']} / {m['daemon_pid']}",
        "[red]HALTED[/]" if m["halted"] else ("[yellow]paused[/]" if m["paused"] else ""),
    )
    t.add_row("sleep", f"{m['sleep_reason'] or '-'} until {m['sleeping_until'] or '-'}")
    q = m["quota_today"]
    t.add_row(
        "quota today (UTC)",
        f"{q['requests']} req / {q['images']} img / 429s {q['rate_limited']}"
        f" / exhausted {q['daily_exhausted_at'] or 'no'}",
    )
    t.add_row(
        "pace",
        f"rpm {m['rpm']} · observed daily cap {m['daily_cap_observed'] or '?'} · last hour "
        f"{m['last_hour']['requests']} req",
    )
    t.add_row("jobs", json.dumps(m["jobs"]))
    t.add_row("generations / raw", f"{m['generations']} / {m['raw_images']}")
    t.add_row(
        "assets primary / derived",
        f"{m['assets_primary']} / {m['assets_derived']}  (per request {m['assets_per_request']})",
    )
    t.add_row("status", json.dumps(m["assets_by_status"]))
    c = m["coverage"]
    t.add_row("coverage", f"{c['filled_cells']}/{c['total_cells']} cells ({c['ratio']:.3%})")
    t.add_row("entropy (norm.)", " · ".join(f"{k} {v['normalized']}" for k, v in m["entropy"].items()))
    t.add_row("near-dup / rejection", f"{m['near_duplicate_rate']} / {m['rejection_rate']}")
    t.add_row("total cost", f"${m['total_cost_usd']} (gens without cost field: {m['generations_without_cost']})")
    con.print(t)


@app.command()
def fill(target: int = 1500) -> None:
    """Top up the job queue to `target` queued jobs."""
    from .sampler import CoverageSampler, Taxonomy

    db = DB()
    model = (db.get("models", config.PRIMARY_MODEL) or config.PRIMARY_MODEL).split(",")[0]
    n = int(db.get("n_per_request", "6") or 6)
    override_raw = db.get("grid_override")
    override = {k: (tuple(v) if v else None) for k, v in json.loads(override_raw).items()} if override_raw else {}
    added = CoverageSampler(db, Taxonomy.load(), model, n, grid_override=override).fill(target)  # type: ignore[arg-type]
    con.print(f"added {added}, queued {db.queued_count()}")


@app.command("set")
def set_kv(key: str, value: str) -> None:
    """Set a tuning value (rpm, n_per_request, queue_target, grid_override, models, daily_cap)."""
    DB().set(key, value)
    con.print(f"{key}={value}")


@app.command()
def process(shard: int = 0, of: int = 1, limit: int = 200) -> None:
    """Slice pending raw images; run several shards in parallel (`--shard i --of n`)."""
    from .process import Processor

    con.print(f"assets written: {Processor(DB()).process_pending(limit, shard, of)}")


@app.command()
def curate() -> None:
    from .embed import curate as _curate

    con.print(f"embedded: {_curate(DB())}")


@app.command()
def index() -> None:
    from .catalog import build

    con.print(f"indexed: {build(DB())}")


def git_checkpoint(message: str) -> str:
    """Commit the working tree. Opt-in (``ASSETLIB_GIT_CHECKPOINT=1``) and local only: never pushes."""
    if os.environ.get("ASSETLIB_GIT_CHECKPOINT") != "1":
        return "disabled"
    root = str(config.ROOT)
    subprocess.run(["git", "add", "-A"], cwd=root, check=False, capture_output=True)
    r = subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, capture_output=True, text=True)
    if r.returncode != 0:
        return "nothing to commit" if "nothing" in (r.stdout + r.stderr) else f"commit failed: {r.stderr[:200]}"
    return "committed"


@app.command()
def checkpoint() -> None:
    con.print(git_checkpoint(f"chore(library): checkpoint {datetime.now(UTC):%Y-%m-%dT%H:%MZ}"))


@app.command()
def housekeep() -> None:
    """Embed/curate, rebuild index+catalogue, progress report, optional git checkpoint."""
    from .catalog import build
    from .embed import curate as _curate
    from .reports import maybe_progress_report

    config.ensure_dirs()
    db = DB()
    ts = datetime.now(UTC)
    p = 0  # slicing is done by the processor loop (`assetlib process`)
    e = 0
    try:
        e = _curate(db)
    except Exception as ex:  # curation must never block checkpoints
        db.event("curate_error", error=repr(ex))
    n = build(db)
    rep = maybe_progress_report(db)
    last = db.get("last_checkpoint")
    msg = "skipped"
    if not last or (ts - datetime.fromisoformat(last)).total_seconds() >= 3000:
        msg = git_checkpoint(f"chore(library): checkpoint {ts:%Y-%m-%dT%H:%MZ}")
        db.set("last_checkpoint", ts.isoformat())
    db.event("housekeep", processed=p, embedded=e, indexed=n, report=rep, git=msg)
    con.print(f"{ts:%FT%TZ} processed={p} embedded={e} indexed={n} report={rep} git={msg}")


@app.command()
def relicense() -> None:
    """Rewrite the licence block of every sidecar from licences.py (after an ADR 0001 change)."""
    from .licences import licence_for

    n = 0
    for side in config.LIBRARY.glob("**/*.json"):
        if side.parent.name in ("catalog",) or side.name.startswith("index"):
            continue
        d = json.loads(side.read_text())
        if "model" not in d:
            continue
        lic = licence_for(d["model"])
        if d.get("licence") != lic:
            d["licence"] = lic
            side.write_text(json.dumps(d, indent=1, ensure_ascii=False, sort_keys=True))
            n += 1
    con.print(f"sidecars updated: {n}")


@app.command()
def report(final: bool = False) -> None:
    from .reports import final_report, progress_report

    con.print(final_report(DB()) if final else progress_report(DB()))


@app.command()
def textserver(port: int = 7879) -> None:
    """Serve CLIP text embeddings on 127.0.0.1 for the explorer's semantic search."""
    from .textserver import serve

    serve(port)


def main() -> None:
    app()
