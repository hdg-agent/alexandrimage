"""library/index.json, library/index.csv and the static, server-less HTML catalogue."""

from __future__ import annotations

import colorsys
import csv
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image

from . import config
from .db import DB
from .licences import licence_for

THUMB = 256


def hue_bucket(hex_colour: str) -> str:
    r, g, b = (int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    h, lum, s = colorsys.rgb_to_hls(r, g, b)
    if lum < 0.15:
        return "black"
    if lum > 0.88:
        return "white"
    if s < 0.18:
        return "grey"
    names = ["red", "orange", "yellow", "green", "cyan", "blue", "purple", "pink"]
    edges = [0.04, 0.11, 0.19, 0.45, 0.53, 0.72, 0.83, 0.95]
    for name, e in zip(names, edges, strict=True):
        if h < e:
            return name
    return "red"


def records(db: DB) -> list[dict[str, Any]]:
    out = []
    for r in db.conn.execute(
        "SELECT a.*, j.model, j.prompt, j.kind, ri.job_id, ri.path AS raw_path FROM assets a JOIN raw_images ri ON ri.id=a.raw_id JOIN jobs j ON j.id=ri.job_id"
        " ORDER BY a.category, a.subcategory, a.id"
    ):
        tags = json.loads(r["tags"])
        cols = tags.get("colours") or []
        out.append(
            {
                "id": r["id"],
                "path": r["path"],
                "sidecar": str(Path(r["path"]).with_suffix(".json")),
                "type": r["category"],
                "subcategory": r["subcategory"],
                "style": tags.get("style"),
                "theme": tags.get("theme"),
                "palette": tags.get("palette"),
                "subject": tags.get("subject"),
                "colours": cols,
                "colour_family": hue_bucket(cols[0]) if cols else None,
                "width": tags.get("width"),
                "height": tags.get("height"),
                "transparent": tags.get("transparent"),
                "flags": tags.get("flags", []),
                "scores": json.loads(r["scores"]),
                "status": r["status"],
                "near_duplicate": bool(r["near_duplicate"]),
                "derived": bool(r["derived"]),
                "parent": r["parent_id"],
                "licence": licence_for(r["model"])["id"],
                "source_raw": r["raw_path"],
                "model": r["model"],
                "prompt": r["prompt"],
                "created": r["created"],
                "full_frame": r["kind"] == "single",
                "series": r["job_id"],
                "lighting": tags.get("lighting"),
                "framing": tags.get("framing"),
                "mood": tags.get("mood"),
                "detail": tags.get("detail"),
            }
        )
    return out


def write_index(recs: list[dict[str, Any]]) -> None:
    (config.LIBRARY / "index.json").write_text(json.dumps(recs, ensure_ascii=False, indent=0))
    cols = [
        "id",
        "path",
        "type",
        "subcategory",
        "style",
        "theme",
        "palette",
        "subject",
        "colour_family",
        "colours",
        "width",
        "height",
        "transparent",
        "status",
        "near_duplicate",
        "derived",
        "parent",
        "flags",
        "scores",
        "licence",
        "source_raw",
        "model",
    ]
    with (config.LIBRARY / "index.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in recs:
            w.writerow(
                {
                    **r,
                    "colours": " ".join(r["colours"]),
                    "flags": " ".join(r["flags"]),
                    "scores": json.dumps(r["scores"]),
                }
            )


def ensure_thumbs(recs: list[dict[str, Any]]) -> None:
    tdir = config.LIBRARY / "catalog" / "thumbs"
    tdir.mkdir(parents=True, exist_ok=True)
    for r in recs:
        t = tdir / f"{r['id']}.webp"
        if t.exists():
            continue
        try:
            im = Image.open(config.ROOT / r["path"])
            im.thumbnail((THUMB, THUMB))
            im.save(t, "WEBP", quality=80)
        except Exception:
            continue
    ensure_medium(recs)


MEDIUM = 640


def _medium_one(args: tuple[str, str]) -> None:
    src, dst = args
    try:
        im = Image.open(src)
        im.thumbnail((MEDIUM, MEDIUM), Image.Resampling.LANCZOS)
        im.save(dst, "WEBP", quality=82, method=4)
    except Exception:
        pass


def ensure_medium(recs: list[dict[str, Any]]) -> None:
    """640 px previews for full-frame images (the explorer's justified gallery shows them up to ~300 px tall)."""
    from concurrent.futures import ProcessPoolExecutor

    mdir = config.LIBRARY / "catalog" / "medium"
    mdir.mkdir(parents=True, exist_ok=True)
    todo = [
        (str(config.ROOT / r["path"]), str(mdir / f"{r['id']}.webp"))
        for r in recs
        if r.get("full_frame") and not r["derived"] and not (mdir / f"{r['id']}.webp").exists()
    ]
    if todo:
        with ProcessPoolExecutor(max_workers=8) as ex:
            list(ex.map(_medium_one, todo, chunksize=64))


HTML_TEMPLATE = Path(__file__).with_name("catalog.html")


def write_catalog(recs: list[dict[str, Any]]) -> Path:
    """Compact columnar-ish data.js (prompts deduplicated) + the static page. Opens from file://."""
    cdir = config.LIBRARY / "catalog"
    cdir.mkdir(parents=True, exist_ok=True)
    prompts: dict[str, int] = {}
    rows = []
    for r in recs:
        pid = prompts.setdefault(r["prompt"], len(prompts))
        rows.append(
            [
                r["id"],
                r["path"],
                r["type"],
                r["style"],
                r["theme"],
                r["palette"],
                r["subject"] or "",
                r["colour_family"] or "",
                int(bool(r["transparent"])),
                " ".join(r["flags"]),
                r["status"],
                int(r["near_duplicate"]),
                int(r["derived"]),
                r["width"] or 0,
                r["height"] or 0,
                round(float(r["scores"].get("clip_alignment", 0) or 0), 3),
                r["created"],
                pid,
                int(r["full_frame"]),
            ]
        )
    payload = {"prompts": list(prompts), "rows": rows, "built": datetime.now(UTC).isoformat(timespec="seconds")}
    (cdir / "data.js").write_text("window.LIB=" + json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + ";")
    (cdir / "index.html").write_text(HTML_TEMPLATE.read_text())
    return cdir / "index.html"


def write_embeddings(db: DB, recs: list[dict[str, Any]]) -> None:
    """library/embeddings.f32: CLIP vectors (512 x float32) aligned with index.json order; zeros if missing."""
    import numpy as np

    vecs = {r[0]: r[1] for r in db.conn.execute("SELECT asset_id, vec FROM embeddings")}
    out = np.zeros((len(recs), 512), np.float32)
    for k, r in enumerate(recs):
        v = vecs.get(r["id"])
        if v is not None:
            out[k] = np.frombuffer(v, np.float32)
    (config.LIBRARY / "embeddings.f32").write_bytes(out.tobytes())


def write_taxonomy_json() -> None:
    """library/taxonomy.json: what the explorer's remix workshop needs to rebuild prompts like the sampler."""
    import yaml

    t = yaml.safe_load((config.ROOT / "taxonomy.yaml").read_text())
    (config.LIBRARY / "taxonomy.json").write_text(
        json.dumps(
            {
                "asset_types": {
                    k: {
                        "phrase": v["phrase"],
                        "aspect": v["aspect"],
                        "bg": v.get("bg"),
                        "text": bool(v.get("text")),
                        "grid": v.get("grid"),
                    }
                    for k, v in t["asset_types"].items()
                },
                "styles": t["styles"],
                "themes": t["themes"],
                "secondary": t["secondary"],
                "flat_types": t.get("flat_types", []),
            },
            ensure_ascii=False,
        )
    )


def build(db: DB) -> int:
    write_taxonomy_json()
    recs = records(db)
    write_index(recs)
    write_embeddings(db, recs)
    ensure_thumbs(recs)
    write_catalog(recs)
    return len(recs)
