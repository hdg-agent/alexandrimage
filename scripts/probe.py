"""One-off calibration probe: one real request, prints cost, headers, sizes. Usage:
uv run python scripts/probe.py "<prompt>" <n> <aspect> <tag>
"""

import asyncio
import io
import json
import sys
from pathlib import Path

from PIL import Image

from assetlib.client import OpenRouterClient
from assetlib.guard import CostGuard

MODEL = "recraft/recraft-v4.1-flash-v2:free"


async def main() -> None:
    prompt, n, ar, tag = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
    out = Path("recon/probe")
    out.mkdir(parents=True, exist_ok=True)
    c = OpenRouterClient(CostGuard())
    wl = await c.refresh_whitelist()
    print("whitelist recraft:", sorted(m for m in wl if "recraft" in m))
    r = await c.generate_images(MODEL, prompt, n=n, aspect_ratio=ar)
    print("gen", r.generation_id, "cost", r.cost, "usage", r.usage, "lat", round(r.latency_s, 1))
    print("headers", r.rate_headers)
    print("meta", json.dumps(r.raw_meta)[:600])
    for i, im in enumerate(r.images):
        img = Image.open(io.BytesIO(im.data))
        print(i, im.media_type, img.format, img.size, len(im.data))
        (out / f"{tag}_{i}.{(img.format or 'png').lower()}").write_bytes(im.data)
    if r.generation_id:
        print("verified cost:", await c.verify_generation_cost(r.generation_id, r.model))
    await c.aclose()


asyncio.run(main())
