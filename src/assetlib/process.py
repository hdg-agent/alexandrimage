"""Turn raw generations into library assets (slicing, derivatives, quality flags). No quota used."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from PIL import Image

from . import config
from .db import DB, now_iso
from .licences import licence_for
from .slicer import make_seamless, remove_background, seam_score, slice_grid
from .storage import write_sidecar

MIN_FG = 0.004
SEAM_OK = 2.5


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "x"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dominant_colours(img: Image.Image, k: int = 4) -> list[str]:
    rgba = img.convert("RGBA")
    small = rgba.resize((64, 64))
    px = [p[:3] for p in small.get_flattened_data() if p[3] > 128]  # type: ignore[index]
    if not px:
        return []
    q = Image.new("RGB", (len(px), 1))
    q.putdata(px)
    pal = q.quantize(colors=k, method=Image.Quantize.MEDIANCUT)
    palette = pal.getpalette() or []
    counts = sorted(pal.getcolors() or [], reverse=True)
    return ["#{:02x}{:02x}{:02x}".format(*palette[i * 3 : i * 3 + 3]) for _, i in counts[:k]]


class Processor:
    def __init__(self, db: DB) -> None:
        self.db = db

    def _add_asset(
        self,
        *,
        asset_id: str,
        raw: sqlite3.Row,
        job: sqlite3.Row,
        spec: dict[str, Any],
        img: Image.Image,
        path: Path,
        status: str,
        flags: list[str],
        extra: dict[str, Any],
        derived: bool = False,
        parent: str | None = None,
        link_from: Path | None = None,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if link_from is not None and link_from.suffix == path.suffix:
            # untransformed full-frame image: hard link to the raw file, no extra disk (ADR 0011)
            path.unlink(missing_ok=True)
            os.link(link_from, path)
        else:
            img.save(path, "WEBP", quality=92, method=4, alpha_quality=100)  # ADR 0008: storage budget
        w, h = img.size
        has_alpha = img.mode == "RGBA" and img.getextrema()[3][0] < 255
        tags = {
            "asset_type": spec["asset_type"],
            "style": spec["style"],
            "theme": spec["theme"],
            **spec["secondary"],
            "colours": _dominant_colours(img),
            "transparent": has_alpha,
            "width": w,
            "height": h,
            "flags": flags,
        }
        sidecar = {
            "id": asset_id,
            "file": path.name,
            "source_raw": raw["path"],
            "source_job": job["id"],
            "parent_asset": parent,
            "derived": derived,
            "prompt": job["prompt"],
            "model": job["model"],
            "intended_subjects": spec.get("subjects"),
            "status": status,
            "tags": tags,
            "sha256": _sha(path),
            "licence": licence_for(job["model"]),
            "created": now_iso(),
            **extra,
        }
        write_sidecar(path, sidecar)
        rel = str(path.relative_to(config.ROOT))
        self.db.conn.execute(
            "INSERT OR REPLACE INTO assets(id,raw_id,path,category,subcategory,cell,derived,parent_id,status,tags,created)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                asset_id,
                raw["id"],
                rel,
                spec["asset_type"],
                spec["theme"],
                job["cell"],
                int(derived),
                parent,
                status,
                json.dumps(tags),
                now_iso(),
            ),
        )

    def process_raw(self, raw: sqlite3.Row, job: sqlite3.Row) -> int:
        spec = json.loads(job["spec"])
        src = config.ROOT / raw["path"]
        img = Image.open(src)
        img.load()
        a, t, s = spec["asset_type"], spec["theme"], spec["style"]
        outdir = config.ASSETS / a / t
        n = 0
        if spec.get("grid"):
            rows, cols = spec["grid"]
            cells, info = slice_grid(img, rows, cols)
            subjects = spec.get("subjects") or []
            for cell in cells:
                idx = cell.row * cols + cell.col
                subj = subjects[idx] if idx < len(subjects) else "item"
                aid = f"{raw['id']}-r{cell.row}c{cell.col}"
                flags: list[str] = []
                status = "ok"
                if cell.fg_fraction < MIN_FG:
                    flags.append("empty_cell")
                    status = "rejected"
                if cell.truncated:
                    flags.append("truncated")
                    status = "rejected"
                crop = img.crop(cell.box).convert("RGB")
                if min(crop.size) < 48:
                    flags.append("too_small")
                    status = "rejected"
                stem = f"{slug(subj)}__{s}__{aid}"
                self._add_asset(
                    asset_id=aid,
                    raw=raw,
                    job=job,
                    spec=spec,
                    img=crop,
                    path=outdir / f"{stem}.webp",
                    status=status,
                    flags=flags,
                    extra={
                        "crop_box": list(cell.box),
                        "grid_cell": [cell.row, cell.col],
                        "slice": {**info, "fg_fraction": round(cell.fg_fraction, 4)},
                    },
                )
                n += 1
                if status == "ok" and float(info["bg_uniformity"]) > 0.9:
                    cut, residual = remove_background(crop)
                    tflags = ["residual_background"] if residual > 0.35 else []
                    self._add_asset(
                        asset_id=f"{aid}-t",
                        raw=raw,
                        job=job,
                        spec=spec,
                        img=cut,
                        path=outdir / f"{stem}__transparent.webp",
                        status="ok",
                        flags=tflags,
                        extra={"derivation": "background_removal", "residual": round(residual, 3)},
                        derived=True,
                        parent=aid,
                    )
                    n += 1
        else:
            aid = raw["id"]
            stem = f"{slug((spec.get('subjects') or ['scene'])[0])}__{s}__{aid}"
            rgb = img.convert("RGB")
            extra: dict[str, Any] = {}
            flags = []
            if spec.get("asset_type") in ("textures", "patterns"):
                score = seam_score(rgb)
                extra["seam_score"] = round(score, 3)
                if score > SEAM_OK:
                    flags.append("not_seamless")
            self._add_asset(
                asset_id=aid,
                raw=raw,
                job=job,
                spec=spec,
                img=rgb,
                path=outdir / f"{stem}.webp",
                status="ok",
                flags=flags,
                extra=extra,
                link_from=src,
            )
            n += 1
            if "not_seamless" in flags:
                fixed = make_seamless(rgb)
                sc = seam_score(fixed)
                self._add_asset(
                    asset_id=f"{aid}-seamless",
                    raw=raw,
                    job=job,
                    spec=spec,
                    img=fixed,
                    path=outdir / f"{stem}__seamless.webp",
                    status="ok" if sc <= SEAM_OK else "rejected",
                    flags=[] if sc <= SEAM_OK else ["not_seamless"],
                    extra={"derivation": "offset_blend_seamless", "seam_score": round(sc, 3)},
                    derived=True,
                    parent=aid,
                )
                n += 1
        self.db.conn.execute("UPDATE raw_images SET sliced=1 WHERE id=?", (raw["id"],))
        return n

    def process_pending(self, limit: int = 1000, shard: int = 0, of: int = 1) -> int:
        total = 0
        rows = self.db.conn.execute(
            "SELECT r.*, j.id AS jid FROM raw_images r JOIN jobs j ON j.id=r.job_id WHERE r.sliced=0"
            " AND (r.rowid % ?) = ? ORDER BY r.rowid DESC LIMIT ?",
            (of, shard, limit),
        ).fetchall()
        for r in rows:
            job = self.db.conn.execute("SELECT * FROM jobs WHERE id=?", (r["jid"],)).fetchone()
            try:
                total += self.process_raw(r, job)
            except Exception as e:  # one bad image must not stop the batch
                self.db.event("process_error", raw=r["id"], error=repr(e))
                self.db.conn.execute("UPDATE raw_images SET sliced=-1, status='rejected' WHERE id=?", (r["id"],))
        return total
