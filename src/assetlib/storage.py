"""Write raw images and their JSON sidecars."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image

from . import config
from .licences import licence_for


@lru_cache(maxsize=1)
def pipeline_commit() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=config.ROOT, capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or "uncommitted"
    except Exception:
        return "unknown"


def write_sidecar(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True))
    tmp.replace(path.with_suffix(".json"))


def save_raw(raw_id: str, blob: bytes, meta: dict[str, Any]) -> tuple[Path, str, int, int]:
    """Normalise to PNG, write ``library/raw/<raw_id>.png`` plus sidecar. Returns path, sha, w, h."""
    config.RAW.mkdir(parents=True, exist_ok=True)
    img: Image.Image = Image.open(io.BytesIO(blob))
    img.load()
    # keep the provider's bytes untouched (Recraft returns WebP); re-encoding would only add size (ADR 0003)
    ext = {"PNG": "png", "WEBP": "webp", "JPEG": "jpg"}.get(img.format or "", "png")
    path = config.RAW / f"{raw_id}.{ext}"
    if ext == "png" and img.format != "PNG":
        img.save(path, "PNG")
    else:
        path.write_bytes(blob)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    w, h = img.size
    sidecar = {
        **meta,
        "id": raw_id,
        "file": path.name,
        "sha256": sha,
        "width": w,
        "height": h,
        "source_format": img.format,
        "licence": licence_for(meta["model"]),
        "pipeline_commit": pipeline_commit(),
    }
    write_sidecar(path, sidecar)
    return path, sha, w, h
