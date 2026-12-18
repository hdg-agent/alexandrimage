from __future__ import annotations

from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from assetlib.db import DB
from assetlib.sampler import CoverageSampler, Taxonomy
from assetlib.slicer import make_seamless, remove_background, seam_score, slice_grid


def synthetic_sheet(rows: int, cols: int, cell: int = 200, missing: tuple[int, int] | None = None) -> Image.Image:
    img = Image.new("RGB", (cols * cell, rows * cell), (230, 230, 230))
    d = ImageDraw.Draw(img)
    rng = np.random.default_rng(0)
    for r in range(rows):
        for c in range(cols):
            if (r, c) == missing:
                continue
            x0, y0 = c * cell + 30 + int(rng.integers(0, 20)), r * cell + 30 + int(rng.integers(0, 20))
            d.ellipse([x0, y0, x0 + 110, y0 + 120], fill=(int(rng.integers(0, 200)), 40, 120))
    return img


def test_slice_grid_finds_all_cells() -> None:
    cells, info = slice_grid(synthetic_sheet(3, 3), 3, 3)
    assert info["method"] == "gutters"
    assert len(cells) == 9
    assert all(c.fg_fraction > 0.1 for c in cells)
    for c in cells:
        x0, y0, x1, y1 = c.box
        assert 100 < x1 - x0 < 160 and 100 < y1 - y0 < 170


def test_slice_grid_detects_empty_cell() -> None:
    cells, _ = slice_grid(synthetic_sheet(2, 2, missing=(1, 1)), 2, 2)
    by = {(c.row, c.col): c for c in cells}
    assert by[(1, 1)].fg_fraction == 0.0
    assert by[(0, 0)].fg_fraction > 0.1


def test_remove_background_keeps_object() -> None:
    img = synthetic_sheet(1, 1)
    cut, residual = remove_background(img)
    a = np.asarray(cut)[..., 3]
    assert a[0, 0] == 0 and a[100, 100] == 255
    assert residual < 0.35


def test_seam_fix() -> None:
    x = np.linspace(0, 255, 256)
    grad = Image.fromarray(np.tile(x, (256, 1)).astype(np.uint8)).convert("RGB")
    assert seam_score(grad) > 10
    assert seam_score(make_seamless(grad)) < 2.5


def test_sampler_coverage_and_compatibility(tmp_path: Path) -> None:
    tax = Taxonomy.load(Path(__file__).resolve().parents[1] / "taxonomy.yaml")
    db = DB(tmp_path / "s.db")
    s = CoverageSampler(db, tax, "m:free", 6, seed=42)
    assert s.fill(300) == 300
    rows = db.conn.execute("SELECT cell, prompt FROM jobs").fetchall()
    cells = [r[0] for r in rows]
    assert len(set(cells)) == len(cells)  # no cell repeated before all are visited (at this scale)
    for cell in cells:
        a, st, _ = cell.split("|")
        assert tax.compatible(a, st)
    types = Counter(c.split("|")[0] for c in cells)
    assert len(types) == len(tax.asset_types)  # every asset type reached
    assert max(types.values()) - min(types.values()) <= 6  # balanced marginals
    assert all("No text" in r[1] or "Any text" in r[1] for r in rows)


def test_sampler_respects_downweighting(tmp_path: Path) -> None:
    tax = Taxonomy.load(Path(__file__).resolve().parents[1] / "taxonomy.yaml")
    db = DB(tmp_path / "s.db")
    for cell in tax.all_cells():
        if cell[0] == "icons":
            db.conn.execute("INSERT INTO cell_weights VALUES(?,?)", ("|".join(cell), 0.05))
    s = CoverageSampler(db, tax, "m:free", 6, seed=1)
    s.fill(200)
    n_icons = db.conn.execute("SELECT count(*) FROM jobs WHERE cell LIKE 'icons|%'").fetchone()[0]
    assert n_icons < 200 / len(tax.asset_types)
