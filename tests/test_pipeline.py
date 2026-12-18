from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import httpx

from assetlib import config
from assetlib.catalog import build
from assetlib.client import OpenRouterClient
from assetlib.daemon import Daemon

from .test_slicer_sampler import synthetic_sheet

FREE = "recraft/recraft-v4.1-flash-v2:free"


def _sheet_b64() -> str:
    buf = io.BytesIO()
    synthetic_sheet(3, 3).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


async def test_end_to_end_one_job(root: Path) -> None:
    sent: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": FREE,
                            "pricing": {"prompt": "0", "completion": "0"},
                            "architecture": {"output_modalities": ["image"]},
                        }
                    ]
                },
            )
        if "/images/models/" in p:
            return httpx.Response(200, json={"endpoints": [{"pricing": [{"cost_usd": 0}]}]})
        if p.endswith("/images"):
            body = json.loads(req.content)
            sent.append(body)
            return httpx.Response(
                200,
                json={
                    "id": "gen-x",
                    "data": [{"b64_json": _sheet_b64(), "media_type": "image/png"}] * body["n"],
                    "usage": {"cost": 0},
                },
            )
        if p.endswith("/generation"):
            return httpx.Response(200, json={"data": {"total_cost": 0}})
        return httpx.Response(404)

    d = Daemon()
    d.client = OpenRouterClient(
        d.guard, httpx.AsyncClient(base_url="https://t/api/v1", transport=httpx.MockTransport(handler))
    )
    d.db.set("grid_override", json.dumps({key: [3, 3] for key in d.tax.asset_types}))
    d.db.set("n_per_request", "2")
    assert await d.refresh()
    d.sampler(FREE).fill(3)
    await d.one()
    for t in list(d.verify_tasks):
        await t
    d.processor.process_pending(100)
    assert len(sent) == 1 and sent[0]["n"] == 2
    raws = list(config.RAW.glob("*.png"))
    assert len(raws) == 2 and all(p.with_suffix(".json").exists() for p in raws)
    side = json.loads(raws[0].with_suffix(".json").read_text())
    for key in (
        "prompt",
        "model",
        "params",
        "sha256",
        "width",
        "height",
        "latency_s",
        "timestamp",
        "licence",
        "pipeline_commit",
    ):
        assert key in side
    n_primary = d.db.conn.execute("SELECT count(*) FROM assets WHERE derived=0").fetchone()[0]
    assert n_primary == 18  # 2 images x 9 cells
    assert d.db.conn.execute("SELECT cost_verified FROM generations").fetchone()[0] == "0"
    assert build(d.db) >= 18
    assert (config.LIBRARY / "catalog" / "index.html").exists()
    # explorer inputs: CLIP vectors aligned with index.json, taxonomy for the remix workshop
    n = len(json.loads((config.LIBRARY / "index.json").read_text()))
    assert (config.LIBRARY / "embeddings.f32").stat().st_size == n * 512 * 4
    tax = json.loads((config.LIBRARY / "taxonomy.json").read_text())
    assert "posters" in tax["asset_types"] and tax["styles"]
    rec = json.loads((config.LIBRARY / "index.json").read_text())[0]
    assert {"series", "lighting", "framing", "mood", "detail", "prompt", "full_frame"} <= rec.keys()
    assert (config.LIBRARY / "index.csv").read_text().count("\n") >= 19
    await d.client.aclose()
