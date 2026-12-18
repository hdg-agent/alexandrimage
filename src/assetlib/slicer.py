"""Grid-sheet slicing, background removal and tile seam checks (pure local CPU)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from PIL import Image
from scipy import ndimage

Arr = NDArray[np.float64]


def estimate_background(rgb: NDArray[np.uint8], border: int = 4) -> NDArray[np.float64]:
    edges = np.concatenate(
        [
            rgb[:border].reshape(-1, 3),
            rgb[-border:].reshape(-1, 3),
            rgb[:, :border].reshape(-1, 3),
            rgb[:, -border:].reshape(-1, 3),
        ]
    ).astype(np.float64)
    return np.median(edges, axis=0)


def background_uniformity(rgb: NDArray[np.uint8], bg: NDArray[np.float64], border: int = 4) -> float:
    """Fraction of border pixels within tolerance of the background colour."""
    edges = np.concatenate(
        [
            rgb[:border].reshape(-1, 3),
            rgb[-border:].reshape(-1, 3),
            rgb[:, :border].reshape(-1, 3),
            rgb[:, -border:].reshape(-1, 3),
        ]
    ).astype(np.float64)
    return float((np.linalg.norm(edges - bg, axis=1) < 24).mean())


def foreground_mask(rgb: NDArray[np.uint8], bg: NDArray[np.float64], tol: float = 28.0) -> NDArray[np.bool_]:
    dist = np.linalg.norm(rgb.astype(np.float64) - bg, axis=2)
    mask = dist > tol
    opened: NDArray[np.bool_] = ndimage.binary_opening(mask, iterations=1)
    return opened


def _split_positions(profile: NDArray[np.float64], parts: int, min_gap: int = 3) -> list[int] | None:
    """Return ``parts-1`` cut positions at the centres of the widest empty runs, or None."""
    n = len(profile)
    empty = profile <= max(1.0, profile.max() * 0.002)
    runs: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if empty[i]:
            j = i
            while j < n and empty[j]:
                j += 1
            if i > 0 and j < n and j - i >= min_gap:  # interior runs only
                runs.append((i, j))
            i = j
        else:
            i += 1
    if len(runs) < parts - 1:
        return None
    # prefer runs near the ideal uniform cut positions, weighted by width
    ideal = [n * k / parts for k in range(1, parts)]
    cuts: list[int] = []
    used: set[int] = set()
    for target in ideal:
        best, best_s = None, -1e18
        for idx, (a, b) in enumerate(runs):
            if idx in used:
                continue
            c = (a + b) / 2
            s = (b - a) - abs(c - target) * 0.5
            if s > best_s:
                best, best_s = idx, s
        if best is None:
            return None
        used.add(best)
        a, b = runs[best]
        cuts.append((a + b) // 2)
    cuts.sort()
    return cuts


@dataclass
class Cell:
    row: int
    col: int
    box: tuple[int, int, int, int]  # crop box in source image (tight + padding)
    fg_fraction: float
    truncated: bool
    method: str


def slice_grid(img: Image.Image, rows: int, cols: int, pad: int = 8) -> tuple[list[Cell], dict[str, float | str]]:
    rgb = np.asarray(img.convert("RGB"))
    h, w, _ = rgb.shape
    bg = estimate_background(rgb)
    mask = foreground_mask(rgb, bg)
    ycuts = _split_positions(mask.sum(axis=1).astype(np.float64), rows)
    xcuts = _split_positions(mask.sum(axis=0).astype(np.float64), cols)
    method = "gutters"
    if ycuts is None or xcuts is None:
        method = "uniform"
        ycuts = [round(h * k / rows) for k in range(1, rows)]
        xcuts = [round(w * k / cols) for k in range(1, cols)]
    ys = [0, *ycuts, h]
    xs = [0, *xcuts, w]
    cells: list[Cell] = []
    for r in range(rows):
        for c in range(cols):
            y0, y1, x0, x1 = ys[r], ys[r + 1], xs[c], xs[c + 1]
            sub = mask[y0:y1, x0:x1]
            frac = float(sub.mean()) if sub.size else 0.0
            if frac == 0.0:
                cells.append(Cell(r, c, (x0, y0, x1, y1), 0.0, False, method))
                continue
            yy, xx = np.nonzero(sub)
            ty0, ty1, tx0, tx1 = int(yy.min()), int(yy.max()) + 1, int(xx.min()), int(xx.max()) + 1
            truncated = method == "uniform" and (
                (ty0 == 0 and y0 > 0)
                or (ty1 == y1 - y0 and y1 < h)
                or (tx0 == 0 and x0 > 0)
                or (tx1 == x1 - x0 and x1 < w)
            )
            box = (max(x0, x0 + tx0 - pad), max(y0, y0 + ty0 - pad), min(x1, x0 + tx1 + pad), min(y1, y0 + ty1 + pad))
            cells.append(Cell(r, c, box, frac, truncated, method))
    info: dict[str, float | str] = {
        "method": method,
        "bg_r": float(bg[0]),
        "bg_g": float(bg[1]),
        "bg_b": float(bg[2]),
        "bg_uniformity": background_uniformity(rgb, bg),
    }
    return cells, info


def remove_background(img: Image.Image, tol: float = 26.0, soft: float = 18.0) -> tuple[Image.Image, float]:
    """Make the border-connected background transparent. Returns (RGBA image, residual score).

    Only background-coloured regions connected to the image border are removed, so interior
    areas that happen to share the background colour are preserved. ``residual`` is the share
    of near-background pixels left opaque along the alpha boundary (lower is better).
    """
    rgba = img.convert("RGBA")
    arr = np.asarray(rgba).astype(np.float64)
    rgb = arr[..., :3]
    bg = estimate_background(rgb.astype(np.uint8))
    dist = np.linalg.norm(rgb - bg, axis=2)
    near = dist <= tol + soft
    labels, _ = ndimage.label(near)
    border_labels = set(np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))) - {0}
    connected = np.isin(labels, list(border_labels))
    alpha = np.clip((dist - tol) / soft, 0.0, 1.0)
    out_alpha = np.where(connected, alpha, 1.0) * (arr[..., 3] / 255.0)
    out = arr.copy()
    out[..., 3] = out_alpha * 255.0
    edge = ndimage.binary_dilation(out_alpha < 0.5, iterations=2) & (out_alpha >= 0.5)
    residual = float((dist[edge] < tol * 1.5).mean()) if edge.any() else 0.0
    return Image.fromarray(out.astype(np.uint8), "RGBA"), residual


def seam_score(img: Image.Image) -> float:
    """Ratio of wrap-around edge discontinuity to typical interior neighbour difference.

    ~1.0 means the wrap seam is as smooth as the interior (tileable); large values mean visible seams.
    """
    a = np.asarray(img.convert("RGB")).astype(np.float64)
    horiz_wrap = np.abs(a[:, 0] - a[:, -1]).mean()
    vert_wrap = np.abs(a[0] - a[-1]).mean()
    interior = (np.abs(np.diff(a, axis=1)).mean() + np.abs(np.diff(a, axis=0)).mean()) / 2
    return float(max(horiz_wrap, vert_wrap) / max(interior, 1e-6))


def make_seamless(img: Image.Image) -> Image.Image:
    """Offset-and-blend: blend the image with its half-period roll so the wrap edges become interior."""
    a = np.asarray(img.convert("RGB")).astype(np.float64)
    h, w, _ = a.shape
    rolled = np.roll(a, (h // 2, w // 2), axis=(0, 1))
    wy = np.sin(np.linspace(0, np.pi, h))[:, None]
    wx = np.sin(np.linspace(0, np.pi, w))[None, :]
    weight = (wy * wx)[..., None] ** 0.5
    out = a * weight + rolled * (1 - weight)
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")
