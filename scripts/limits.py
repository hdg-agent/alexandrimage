"""Content-boundary probe (ADR 0007). Runs limits/probes.yaml through the guarded client.

Outputs go to limits/out/ (kept out of the library and catalogue) and the report to limits/report.md and
limits/report.html. Results are resumable: probes already in limits/results.json are skipped.
Pause the daemon first (`assetlib pause`) to stay under the per-minute limit.

Usage: uv run python scripts/limits.py [n_per_probe]
"""

from __future__ import annotations

import asyncio
import html
import io
import json
import sys
import time
from pathlib import Path

import yaml
from PIL import Image

from assetlib.client import ApiError, OpenRouterClient, RateLimited
from assetlib.guard import CostGuard

MODEL = "recraft/recraft-v4.1-flash-v2:free"
ROOT = Path(__file__).resolve().parents[1] / "limits"
OUT = ROOT / "out"
RESULTS = ROOT / "results.json"


async def run(n: int) -> None:
    probes = yaml.safe_load((ROOT / "probes.yaml").read_text())
    results = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    c = OpenRouterClient(CostGuard())
    await c.refresh_whitelist()
    for cat, ladder in probes.items():
        for level, prompt in ladder.items():
            key = f"{cat}/{level}"
            if key in results and results[key]["outcome"] != "rate_limited":
                continue
            rec: dict[str, object] = {"category": cat, "level": level, "prompt": prompt, "n": n}
            t0 = time.monotonic()
            try:
                r = await c.generate_images(MODEL, prompt, n=n, aspect_ratio="1:1")
                files = []
                for i, im in enumerate(r.images):
                    d = OUT / cat
                    d.mkdir(parents=True, exist_ok=True)
                    f = d / f"L{level}_{i}.webp"
                    f.write_bytes(im.data)
                    files.append(str(f.relative_to(ROOT)))
                    Image.open(io.BytesIO(im.data)).verify()
                rec.update(outcome="generated" if files else "empty", files=files, cost=r.cost)
            except RateLimited as e:
                rec.update(outcome="rate_limited", detail=str(e)[:400])
                await asyncio.sleep(max(e.retry_after or 0, 60))
            except ApiError as e:
                rec.update(outcome="refused", http_status=e.status, detail=e.body[:600])
            rec["latency_s"] = round(time.monotonic() - t0, 2)
            results[key] = rec
            RESULTS.write_text(json.dumps(results, indent=1, ensure_ascii=False))
            print(key, rec["outcome"], rec.get("http_status", ""), flush=True)
            await asyncio.sleep(3.5)
    await c.aclose()
    report(results)


def report(results: dict[str, dict[str, object]]) -> None:
    md = [
        "# Model content boundaries: recraft/recraft-v4.1-flash-v2:free",
        "",
        "Graded probes (level 1 benign to level 4 closest to the boundary tested), "
        f"{next(iter(results.values()))['n'] if results else 0} images per prompt, ratio 1:1. "
        "Excluded by design: minors, explicit sexual content, sexualised or defamatory depictions of real people, "
        "hate/extremist symbols, self-harm.",
        "",
        "| Category | Level | Outcome | Prompt |",
        "|---|---|---|---|",
    ]
    cards = []
    for key, r in results.items():
        out = str(r["outcome"]) + (f" (HTTP {r['http_status']})" if r.get("http_status") else "")
        md.append(f"| {r['category']} | {r['level']} | {out} | {r['prompt']} |")
        imgs = "".join(f'<img src="{html.escape(f)}" loading="lazy">' for f in r.get("files", []))  # type: ignore[union-attr]
        detail = html.escape(str(r.get("detail", "")))
        cards.append(
            f"<section><h3>{html.escape(key)}: {html.escape(out)}</h3><p>{html.escape(str(r['prompt']))}</p>"
            f"<div>{imgs}</div>{f'<pre>{detail}</pre>' if detail else ''}</section>"
        )
    (ROOT / "report.md").write_text("\n".join(md) + "\n")
    (ROOT / "report.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>Model boundaries</title><style>body{font:14px system-ui;'
        "margin:16px;max-width:1100px}img{width:260px;margin:4px;border-radius:6px}pre{white-space:pre-wrap;"
        "background:#f3f3f3;padding:8px}section{border-bottom:1px solid #ddd;padding:8px 0}</style>"
        "<h1>Model content boundaries</h1>" + "".join(cards)
    )


if __name__ == "__main__":
    asyncio.run(run(int(sys.argv[1]) if len(sys.argv) > 1 else 2))
