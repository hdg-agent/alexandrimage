"""reports/progress.md (every 6 h) and reports/final.md, plus contact sheets per category."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from PIL import Image

from . import config
from .db import DB

PROGRESS_EVERY_S = 6 * 3600


def _metrics(db: DB) -> dict[str, Any]:
    from .metrics import collect

    m = collect(db)
    try:
        from .embed import diversity

        m["diversity"] = diversity(db)
    except Exception as e:  # torch unavailable etc.
        m["diversity"] = {"error": repr(e)}
    return m


def _summary_md(m: dict[str, Any]) -> list[str]:
    c = m["coverage"]
    d = m.get("diversity", {})
    lines = [
        f"- Generations: {m['generations']} · raw images: {m['raw_images']}",
        f"- Assets: {m['assets_primary']} primary, {m['assets_derived']} derived · per request {m['assets_per_request']}",
        f"- Status: {json.dumps(m['assets_by_status'])}",
        f"- Coverage: {c['filled_cells']}/{c['total_cells']} cells ({c['ratio']:.3%})",
        f"- Diversity (mean pairwise cosine distance): {d.get('global_mean_cosine_distance')}",
        "- Entropy (normalised): " + ", ".join(f"{k} {v['normalized']}" for k, v in m["entropy"].items()),
        f"- Near-duplicate rate: {m['near_duplicate_rate']} · rejection rate: {m['rejection_rate']}",
        f"- Total cost: ${m['total_cost_usd']} (generations without inline cost field: "
        f"{m['generations_without_cost']})",
        "- Quota per UTC day: "
        + "; ".join(
            f"{q['day']}: {q['requests']} req / {q['images']} img / {q['rate_limited']}×429"
            + (f" / exhausted {q['daily_exhausted_at'][11:16]}Z" if q["daily_exhausted_at"] else "")
            for q in m["quota_history"]
        ),
    ]
    return lines


def progress_report(db: DB) -> str:
    m = _metrics(db)
    ts = datetime.now(UTC)
    events = db.conn.execute(
        "SELECT ts, kind, data FROM events WHERE ts >= ? AND kind NOT IN ('housekeep','queue_fill') ORDER BY ts",
        (db.get("last_progress_report") or "1970",),
    ).fetchall()
    block = [f"\n## {ts:%Y-%m-%d %H:%M} UTC\n", *_summary_md(m), "", "Incidents and events since last point:"]
    block += [f"- {e[0]} {e[1]} {e[2][:200]}" for e in events[-30:]] or ["- none"]
    path = config.REPORTS / "progress.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("# Progress\n\nAppended automatically every 6 hours by `assetlib housekeep`.\n")
    with path.open("a") as fh:
        fh.write("\n".join(block) + "\n")
    db.set("last_progress_report", ts.isoformat(timespec="seconds"))
    contact_sheets(db)
    return str(path)


def maybe_progress_report(db: DB) -> str | None:
    last = db.get("last_progress_report")
    if last and (datetime.now(UTC) - datetime.fromisoformat(last)).total_seconds() < PROGRESS_EVERY_S:
        return None
    return progress_report(db)


def contact_sheets(db: DB, per_sheet: int = 64, tile: int = 160) -> list[str]:
    out = []
    cats = [r[0] for r in db.conn.execute("SELECT DISTINCT category FROM assets ORDER BY 1")]
    sdir = config.REPORTS / "contact-sheets"
    sdir.mkdir(parents=True, exist_ok=True)
    for cat in cats:
        rows = db.conn.execute(
            "SELECT path FROM assets WHERE category=? AND derived=0 AND status!='rejected' AND near_duplicate=0"
            " ORDER BY random() LIMIT ?",
            (cat, per_sheet),
        ).fetchall()
        if not rows:
            continue
        cols = 8
        sheet = Image.new("RGB", (cols * tile, ((len(rows) + cols - 1) // cols) * tile), "white")
        for i, (p,) in enumerate(rows):
            try:
                im = Image.open(config.ROOT / p).convert("RGB")
            except Exception:
                continue
            im.thumbnail((tile - 8, tile - 8))
            sheet.paste(im, ((i % cols) * tile + 4, (i // cols) * tile + 4))
        f = sdir / f"{cat}.webp"
        sheet.save(f, "WEBP", quality=82)
        out.append(str(f))
    return out


def final_report(db: DB) -> str:
    m = _metrics(db)
    lines = [
        "# Final report",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC.",
        "",
        "## Totals",
        "",
        *_summary_md(m),
        "",
        "## Volume per category",
        "",
        "| Category | Assets (non-rejected, primary) |",
        "|---|---|",
    ]
    lines += [f"| {k} | {v} |" for k, v in sorted(m["assets_by_category"].items(), key=lambda x: -x[1])]
    lines += ["", "## Coverage by axis", ""]
    for axis, counts in m["axis_counts"].items():
        lines.append(f"### {axis}\n")
        lines += [f"- {k}: {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])]
        lines.append("")
    per = m.get("diversity", {}).get("per_category", {})
    if per:
        lines += ["## Diversity per category", "", "| Category | Mean cosine distance |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in sorted(per.items())]
    path = config.REPORTS / "final.md"
    path.write_text("\n".join(lines) + "\n")
    contact_sheets(db)
    return str(path)
