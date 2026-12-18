from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from assetlib.client import OpenRouterClient
from assetlib.guard import (
    CostGuard,
    CostIncident,
    ModelNotWhitelisted,
    PipelineHalted,
    free_models_from_catalogue,
    pricing_is_zero,
)

FREE = "vendor/img-model:free"
PAID = "vendor/img-model"


def png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def test_pricing_is_zero() -> None:
    assert pricing_is_zero({"prompt": "0", "completion": "0", "discount": 0.5})
    assert not pricing_is_zero({"prompt": "0", "image": "0.0000001"})
    assert not pricing_is_zero({"prompt": "free"})
    assert not pricing_is_zero(None)
    assert pricing_is_zero([{"billable": "output_image", "cost_usd": 0}])
    assert not pricing_is_zero([{"cost_usd": 0}, {"cost_usd": 0.01}])
    assert not pricing_is_zero([])


def test_catalogue_requires_free_suffix_and_zero_prices() -> None:
    cat = [
        {"id": FREE, "pricing": {"prompt": "0", "completion": "0"}},
        {"id": PAID, "pricing": {"prompt": "0", "completion": "0"}},  # zero but not :free -> excluded
        {"id": "x/y:free", "pricing": {"prompt": "0", "image_output": "0.001"}},
    ]
    assert free_models_from_catalogue(cat) == {FREE}


def test_paid_model_refused(tmp_path: Path) -> None:
    g = CostGuard(halt_file=tmp_path / "HALT")
    g.set_whitelist({FREE, PAID})
    assert PAID not in g.whitelist
    with pytest.raises(ModelNotWhitelisted):
        g.check_request(PAID)
    g.check_request(FREE)


def test_stale_whitelist_refused(tmp_path: Path) -> None:
    g = CostGuard(halt_file=tmp_path / "HALT")
    g.set_whitelist({FREE}, now=0.0)
    with pytest.raises(ModelNotWhitelisted):
        g.check_request(FREE, now=4000.0)


def test_nonzero_cost_halts_everything(tmp_path: Path) -> None:
    g = CostGuard(halt_file=tmp_path / "HALT")
    g.set_whitelist({FREE})
    g.check_cost(FREE, 0)
    g.check_cost(FREE, "0.0")
    with pytest.raises(CostIncident):
        g.check_cost(FREE, "0.00001")
    assert (tmp_path / "HALT").exists()
    assert json.loads((tmp_path / "incidents.jsonl").read_text().splitlines()[0])["details"]["cost"] == "0.00001"
    with pytest.raises(PipelineHalted):
        g.check_request(FREE)
    # a fresh guard (e.g. after restart) is halted too: no automatic recovery
    with pytest.raises(PipelineHalted):
        CostGuard(halt_file=tmp_path / "HALT").check_request(FREE)


def _mock(cost: Any, calls: list[httpx.Request]) -> httpx.AsyncClient:
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if req.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": FREE,
                            "pricing": {"prompt": "0", "completion": "0"},
                            "architecture": {"output_modalities": ["image"]},
                        },
                        {
                            "id": PAID,
                            "pricing": {"image_output": "0.01"},
                            "architecture": {"output_modalities": ["image"]},
                        },
                    ]
                },
            )
        if "/images/models/" in req.url.path:
            return httpx.Response(200, json={"endpoints": [{"pricing": [{"cost_usd": 0}]}]})
        if req.url.path.endswith("/images"):
            return httpx.Response(
                200,
                json={
                    "id": "gen-1",
                    "data": [{"b64_json": png_b64(), "media_type": "image/png"}],
                    "usage": {"cost": cost},
                },
            )
        return httpx.Response(404)

    return httpx.AsyncClient(base_url="https://test/api/v1", transport=httpx.MockTransport(handler))


async def test_client_refuses_paid_model_without_sending(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    c = OpenRouterClient(CostGuard(halt_file=tmp_path / "HALT"), _mock(0, calls))
    assert await c.refresh_whitelist() == {FREE}
    n_before = len(calls)
    with pytest.raises(ModelNotWhitelisted):
        await c.generate_images(PAID, "a cat")
    assert len(calls) == n_before  # nothing sent


async def test_client_halts_on_nonzero_cost(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    c = OpenRouterClient(CostGuard(halt_file=tmp_path / "HALT"), _mock("0.002", calls))
    await c.refresh_whitelist()
    with pytest.raises(CostIncident):
        await c.generate_images(FREE, "a cat")
    assert (tmp_path / "HALT").exists()
    with pytest.raises(PipelineHalted):
        await c.generate_images(FREE, "a dog")


async def test_client_ok_on_zero_cost(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    c = OpenRouterClient(CostGuard(halt_file=tmp_path / "HALT"), _mock(0, calls))
    await c.refresh_whitelist()
    res = await c.generate_images(FREE, "a cat", n=1, aspect_ratio="1:1")
    assert len(res.images) == 1 and res.generation_id == "gen-1"
    body = json.loads(calls[-1].content)
    assert body == {"model": FREE, "prompt": "a cat", "n": 1, "aspect_ratio": "1:1"}
