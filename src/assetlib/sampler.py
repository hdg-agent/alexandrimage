"""Coverage-driven sampler and local prompt templates (no LLM; ADR 0004)."""

from __future__ import annotations

import math
import random
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import config
from .db import DB


@dataclass(frozen=True)
class Taxonomy:
    asset_types: dict[str, dict[str, Any]]
    styles: dict[str, str]
    themes: dict[str, list[str]]
    secondary: dict[str, list[str]]
    flat_types: frozenset[str]
    style_asset: dict[str, frozenset[str]]
    style_palette: dict[str, frozenset[str]]

    @classmethod
    def load(cls, path: Path | None = None) -> Taxonomy:
        raw = yaml.safe_load((path or config.ROOT / "taxonomy.yaml").read_text())
        inc = raw.get("incompatible", {})
        return cls(
            asset_types=raw["asset_types"],
            styles=raw["styles"],
            themes=raw["themes"],
            secondary=raw["secondary"],
            flat_types=frozenset(raw.get("flat_types", [])),
            style_asset={k: frozenset(v) for k, v in (inc.get("style_asset") or {}).items()},
            style_palette={k: frozenset(v) for k, v in (inc.get("style_palette") or {}).items()},
        )

    def compatible(self, asset_type: str, style: str) -> bool:
        return asset_type not in self.style_asset.get(style, frozenset())

    def palettes_for(self, style: str) -> list[str]:
        bad = self.style_palette.get(style, frozenset())
        return [p for p in self.secondary["palette"] if p not in bad]

    def all_cells(self) -> list[tuple[str, str, str]]:
        return [(a, s, t) for a in self.asset_types for s in self.styles if self.compatible(a, s) for t in self.themes]


def cell_key(a: str, s: str, t: str) -> str:
    return f"{a}|{s}|{t}"


BG_FOR_PALETTE = {
    "neon on black": "solid pure black",
    "dark moody": "solid pure white",
}


def build_prompt(
    tax: Taxonomy, a: str, s: str, t: str, sec: dict[str, str], subjects: list[str], grid: tuple[int, int] | None
) -> str:
    spec = tax.asset_types[a]
    k = grid[0] * grid[1] if grid else 1
    subj = ", ".join(subjects)
    body = spec["phrase"].format(k=k, subjects=subj)
    parts = [body[0].upper() + body[1:] + "."]
    parts.append(f"Style: {tax.styles[s]}.")
    parts.append(f"Colour palette: {sec['palette']}.")
    if a not in tax.flat_types:
        parts.append(f"Lighting: {sec['lighting']}. Framing: {sec['framing']}. Mood: {sec['mood']}.")
    parts.append(f"{sec['detail'].capitalize()}.")
    if grid:
        bg = BG_FOR_PALETTE.get(sec["palette"], "solid flat light grey (#E6E6E6)")
        parts.append(
            f"Layout: exactly {k} items arranged in a strict {grid[0]}x{grid[1]} grid, one item per cell, "
            f"each item complete, centered and separated by wide empty gutters, nothing touching or overlapping, "
            f"on a {bg} uniform background with no shadows on the background."
        )
    elif spec.get("bg") == "tile":
        parts.append("Full-frame, edge to edge, no vignette, no border, no focal object, perfectly tileable.")
    if spec.get("text"):
        parts.append(
            "Any text must be short, correctly spelled and fictional (no real brands); no watermark, no signature."
        )
    else:
        parts.append("No text, no letters, no watermark, no signature.")
    return " ".join(parts)


class CoverageSampler:
    def __init__(
        self,
        db: DB,
        tax: Taxonomy,
        model: str,
        n_per_request: int,
        grid_override: dict[str, tuple[int, int] | None] | None = None,
        seed: int | None = None,
    ) -> None:
        self.db = db
        self.tax = tax
        self.model = model
        self.n = n_per_request
        self.grid_override = grid_override or {}
        self.cells = tax.all_cells()
        self.rng = random.Random(seed)
        self._weights: dict[str, float] = {}
        self.single_boost = 1.0

    def _counts(self) -> tuple[Counter[str], list[Counter[str]]]:
        rows = self.db.conn.execute("SELECT cell, count(*) FROM jobs WHERE status!='failed' GROUP BY cell").fetchall()
        cell_c: Counter[str] = Counter({r[0]: r[1] for r in rows})
        marg: list[Counter[str]] = [Counter(), Counter(), Counter()]
        for cell, c in cell_c.items():
            for i, v in enumerate(cell.split("|")):
                marg[i][v] += c
        return cell_c, marg

    def grid_for(self, a: str) -> tuple[int, int] | None:
        if a in self.grid_override:
            return self.grid_override[a]
        g = self.tax.asset_types[a].get("grid")
        return (int(g[0]), int(g[1])) if g else None

    def pick_cell(self, cell_c: Counter[str], marg: list[Counter[str]], k: int = 400) -> tuple[str, str, str]:
        best, best_score = self.cells[0], -1.0
        for a, s, t in self.rng.sample(self.cells, min(k, len(self.cells))):
            key = cell_key(a, s, t)
            score = self._weights.get(key, 1.0) / (1 + cell_c[key]) ** 2
            for i, v in enumerate((a, s, t)):
                score /= math.sqrt(1 + marg[i][v])
            if self.grid_for(a) is None:
                score *= self.single_boost  # operator wants more full-frame images (ADR 0010)
            score *= self.rng.uniform(0.8, 1.2)
            if score > best_score:
                best, best_score = (a, s, t), score
        return best

    def make_job(self, cell_c: Counter[str], marg: list[Counter[str]]) -> dict[str, Any]:
        a, s, t = self.pick_cell(cell_c, marg)
        grid = self.grid_for(a)
        k = grid[0] * grid[1] if grid else 1
        pool = list(self.tax.themes[t])
        if grid:
            subjects = self.rng.sample(pool, min(k, len(pool)))
            while len(subjects) < k:  # more cells than listed subjects: ask for distinct variants
                subjects.append(f"a different {self.rng.choice(pool)} variant")
        else:
            subjects = [self.rng.choice(pool)]
        sec = {
            "palette": self.rng.choice(self.tax.palettes_for(s)),
            "lighting": self.rng.choice(self.tax.secondary["lighting"]),
            "framing": self.rng.choice(self.tax.secondary["framing"]),
            "detail": self.rng.choice(self.tax.secondary["detail"]),
            "mood": self.rng.choice(self.tax.secondary["mood"]),
        }
        prompt = build_prompt(self.tax, a, s, t, sec, subjects, grid)
        spec = {
            "asset_type": a,
            "style": s,
            "theme": t,
            "secondary": sec,
            "subjects": subjects,
            "grid": list(grid) if grid else None,
            "taxonomy_version": 3,
        }
        return {
            "spec": spec,
            "prompt": prompt,
            "grid": f"{grid[0]}x{grid[1]}" if grid else None,
            "aspect": self.tax.asset_types[a]["aspect"],
            "cell": cell_key(a, s, t),
            "kind": "grid" if grid else "single",
        }

    def fill(self, target_queued: int) -> int:
        added = 0
        self.single_boost = float(self.db.get("single_boost", "1") or 1)
        if self.db.get("full_frame_only") == "1":  # ADR 0012: operator wants full-frame images only
            self.cells = [c for c in self.tax.all_cells() if self.grid_for(c[0]) is None]
        self._weights = {r[0]: float(r[1]) for r in self.db.conn.execute("SELECT cell, weight FROM cell_weights")}
        cell_c, marg = self._counts()
        attempts = 0
        while self.db.queued_count() < target_queued and attempts < target_queued * 3:
            attempts += 1
            j = self.make_job(cell_c, marg)
            if self.db.enqueue(
                spec=j["spec"],
                kind=j["kind"],
                model=self.model,
                prompt=j["prompt"],
                n=self.n,
                aspect=j["aspect"],
                grid=j["grid"],
                cell=j["cell"],
            ):
                added += 1
                cell_c[j["cell"]] += 1
                for i, v in enumerate(j["cell"].split("|")):
                    marg[i][v] += 1
        return added
