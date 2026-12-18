"""Local CLIP embeddings: novelty rejection, text-image alignment, subject assignment, diversity.

Runs on CPU, never touches the API. Model choice and thresholds: ADR 0005.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from . import config
from .db import DB

MODEL_NAME = "ViT-B-32"
PRETRAINED = "laion2b_s34b_b79k"
NEAR_DUP_COS = 0.95  # same-cell cosine similarity above this => near_duplicate
LOW_ALIGN = 0.18  # CLIP text-image cosine below this => flagged low_alignment


class Embedder:
    def __init__(self) -> None:
        import open_clip
        import torch

        torch.set_num_threads(max(1, (torch.get_num_threads() or 4) // 2))
        self.torch = torch
        self.model, _, self.preprocess = open_clip.create_model_and_transforms(MODEL_NAME, pretrained=PRETRAINED)
        self.model.eval()
        self.tokenizer = open_clip.get_tokenizer(MODEL_NAME)
        self._text_cache: dict[str, NDArray[np.float32]] = {}

    def images(self, imgs: list[Image.Image]) -> NDArray[np.float32]:
        with self.torch.no_grad():
            batch = self.torch.stack([self.preprocess(i.convert("RGB")) for i in imgs])
            f = self.model.encode_image(batch)
            f = f / f.norm(dim=-1, keepdim=True)
        return f.cpu().numpy().astype(np.float32)

    def text(self, texts: list[str]) -> NDArray[np.float32]:
        missing = [t for t in texts if t not in self._text_cache]
        if missing:
            with self.torch.no_grad():
                f = self.model.encode_text(self.tokenizer(missing))
                f = f / f.norm(dim=-1, keepdim=True)
            for t, v in zip(missing, f.cpu().numpy().astype(np.float32), strict=True):
                self._text_cache[t] = v
        return np.stack([self._text_cache[t] for t in texts])


def load_vectors(db: DB, where: str = "", params: tuple[Any, ...] = ()) -> tuple[list[str], NDArray[np.float32]]:
    rows = db.conn.execute(
        "SELECT e.asset_id, e.vec FROM embeddings e JOIN assets a ON a.id=e.asset_id " + where, params
    ).fetchall()
    if not rows:
        return [], np.zeros((0, 512), np.float32)
    return [r[0] for r in rows], np.stack([np.frombuffer(r[1], np.float32) for r in rows])


def curate(db: DB, batch: int = 32, limit: int = 5000) -> int:
    """Embed un-embedded, non-derived, non-rejected assets; flag near-duplicates and low alignment."""
    rows = db.conn.execute(
        "SELECT a.*, j.spec FROM assets a JOIN raw_images r ON r.id=a.raw_id JOIN jobs j ON j.id=r.job_id"
        " WHERE a.embedded=0 AND a.derived=0 ORDER BY a.created LIMIT ?",
        (limit,),
    ).fetchall()
    if not rows:
        return 0
    emb = Embedder()
    by_cell: dict[str, list[NDArray[np.float32]]] = defaultdict(list)
    done = 0
    for i in range(0, len(rows), batch):
        chunk = rows[i : i + batch]
        imgs = [Image.open(config.ROOT / r["path"]) for r in chunk]
        vecs = emb.images(imgs)
        for r, v in zip(chunk, vecs, strict=True):
            spec = json.loads(r["spec"])
            tags = json.loads(r["tags"])
            scores = json.loads(r["scores"])
            subjects = spec.get("subjects") or []
            prompts = [f"{spec['asset_type'].replace('_', ' ')} of {s}" for s in subjects] or [spec["theme"]]
            sims = emb.text(prompts) @ v
            best = int(np.argmax(sims))
            tags["subject"] = subjects[best] if subjects else None
            scores["clip_alignment"] = round(float(sims[best]), 4)
            style_sim = float(emb.text([f"{spec['style'].replace('_', ' ')} style"])[0] @ v)
            scores["clip_style"] = round(style_sim, 4)
            status = r["status"]
            flags = list(tags.get("flags", []))
            if scores["clip_alignment"] < LOW_ALIGN and "low_alignment" not in flags:
                flags.append("low_alignment")
            cell = r["cell"]
            if cell not in by_cell:
                _, existing = load_vectors(db, "WHERE a.cell=?", (cell,))
                by_cell[cell] = list(existing)
            near = False
            if by_cell[cell] and status != "rejected":
                mx = float(np.max(np.stack(by_cell[cell]) @ v))
                scores["max_cell_similarity"] = round(mx, 4)
                near = mx > NEAR_DUP_COS
            if near:
                db.scale_cell_weight(cell, 0.7)
            tags["flags"] = flags
            db.conn.execute("INSERT OR REPLACE INTO embeddings VALUES(?,?)", (r["id"], v.astype(np.float32).tobytes()))
            db.conn.execute(
                "UPDATE assets SET embedded=1, near_duplicate=?, scores=?, tags=? WHERE id=?",
                (int(near), json.dumps(scores), json.dumps(tags), r["id"]),
            )
            if status != "rejected":
                by_cell[cell].append(v)
            done += 1
    return done


def diversity(db: DB, sample: int = 4000, seed: int = 0) -> dict[str, Any]:
    ids, vecs = load_vectors(db, "WHERE a.status!='rejected'")
    if len(ids) < 2:
        return {"global_mean_cosine_distance": None, "per_category": {}}
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(ids), size=min(sample, len(ids)), replace=False)
    v = vecs[idx]
    sim = v @ v.T
    n = len(v)
    glob = 1 - (sim.sum() - n) / (n * (n - 1))
    cats = {r[0]: r[1] for r in db.conn.execute("SELECT id, category FROM assets")}
    per: dict[str, float] = {}
    groups: dict[str, list[int]] = defaultdict(list)
    for k, i in enumerate(idx):
        groups[cats[ids[i]]].append(k)
    for c, ks in groups.items():
        if len(ks) > 1:
            s = sim[np.ix_(ks, ks)]
            m = len(ks)
            per[c] = round(float(1 - (s.sum() - m) / (m * (m - 1))), 4)
    return {"global_mean_cosine_distance": round(float(glob), 4), "per_category": per, "n_sampled": n}
