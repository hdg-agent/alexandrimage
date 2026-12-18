"""Coverage, entropy and volume metrics for `status` and reports."""

from __future__ import annotations

import json
import math
from collections import Counter
from decimal import Decimal
from typing import Any

from .db import DB, utc_day
from .sampler import Taxonomy


def entropy(counter: Counter[str], support: int) -> dict[str, float]:
    total = sum(counter.values())
    if not total:
        return {"bits": 0.0, "normalized": 0.0}
    h = -sum((c / total) * math.log2(c / total) for c in counter.values() if c)
    return {"bits": round(h, 3), "normalized": round(h / math.log2(support), 3) if support > 1 else 0.0}


def collect(db: DB, tax: Taxonomy | None = None) -> dict[str, Any]:
    tax = tax or Taxonomy.load()
    c = db.conn
    one = lambda q, *p: c.execute(q, p).fetchone()[0]  # noqa: E731
    total_cells = len(tax.all_cells())
    filled = one("SELECT count(DISTINCT cell) FROM assets WHERE derived=0 AND status!='rejected'")
    axis: list[Counter[str]] = [Counter(), Counter(), Counter()]
    for cell, n in c.execute("SELECT cell, count(*) FROM assets WHERE derived=0 AND status!='rejected' GROUP BY cell"):
        for i, v in enumerate(cell.split("|")):
            axis[i][v] += n
    sec: dict[str, Counter[str]] = {k: Counter() for k in tax.secondary}
    for (tags,) in c.execute("SELECT tags FROM assets WHERE derived=0 AND status!='rejected'"):
        t = json.loads(tags)
        for k in sec:
            if t.get(k):
                sec[k][t[k]] += 1
    primary = one("SELECT count(*) FROM assets WHERE derived=0")
    embedded = one("SELECT count(*) FROM assets WHERE derived=0 AND embedded=1")
    costs = [r[0] for r in c.execute("SELECT cost FROM generations WHERE cost IS NOT NULL")]
    total_cost = sum((Decimal(x) for x in costs), Decimal(0))
    gens = one("SELECT count(*) FROM generations")
    by_cat = dict(
        c.execute("SELECT category, count(*) FROM assets WHERE derived=0 AND status!='rejected' GROUP BY category")
    )
    return {
        "day_utc": utc_day(),
        "quota_today": db.quota_today(),
        "quota_history": [dict(r) for r in c.execute("SELECT * FROM quota ORDER BY day")],
        "rpm": db.get("rpm"),
        "daily_cap_observed": db.get("daily_cap_observed"),
        "sleep_reason": db.get("sleep_reason"),
        "sleeping_until": db.get("sleeping_until"),
        "jobs": dict(c.execute("SELECT status, count(*) FROM jobs GROUP BY status")),
        "generations": gens,
        "raw_images": one("SELECT count(*) FROM raw_images"),
        "assets_primary": primary,
        "assets_derived": one("SELECT count(*) FROM assets WHERE derived=1"),
        "assets_by_status": dict(c.execute("SELECT status, count(*) FROM assets WHERE derived=0 GROUP BY status")),
        "assets_by_category": by_cat,
        "assets_per_request": round(primary / gens, 2) if gens else None,
        "near_duplicate_rate": round(
            one("SELECT count(*) FROM assets WHERE derived=0 AND near_duplicate=1") / embedded, 4
        )
        if embedded
        else None,
        "rejection_rate": round(one("SELECT count(*) FROM assets WHERE derived=0 AND status='rejected'") / primary, 4)
        if primary
        else None,
        "coverage": {
            "filled_cells": filled,
            "total_cells": total_cells,
            "ratio": round(filled / total_cells, 5) if total_cells else 0,
        },
        "entropy": {
            "asset_type": entropy(axis[0], len(tax.asset_types)),
            "style": entropy(axis[1], len(tax.styles)),
            "theme": entropy(axis[2], len(tax.themes)),
            **{k: entropy(v, len(tax.secondary[k])) for k, v in sec.items()},
        },
        "axis_counts": {"asset_type": dict(axis[0]), "style": dict(axis[1]), "theme": dict(axis[2])},
        "total_cost_usd": str(total_cost),
        "generations_without_cost": one("SELECT count(*) FROM generations WHERE cost IS NULL"),
    }
