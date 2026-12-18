"""Typed async OpenRouter client with the cost guard built in.

Every generation path goes through :meth:`OpenRouterClient.generate_images`, which calls the
guard before sending and after receiving. There is no other code path that posts to a model.
"""

from __future__ import annotations

import asyncio
import base64
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from . import config
from .guard import CostGuard, free_models_from_catalogue, pricing_is_zero


class RateLimited(Exception):
    def __init__(self, retry_after: float | None, headers: dict[str, str], body: str) -> None:
        super().__init__(f"429 rate limited (retry_after={retry_after}): {body[:300]}")
        self.retry_after = retry_after
        self.headers = headers
        self.body = body

    @property
    def is_daily(self) -> bool:
        b = self.body.lower()
        return "per-day" in b or "per day" in b or "daily" in b or "free-models-per-day" in b


class ApiError(Exception):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"HTTP {status}: {body[:500]}")
        self.status = status
        self.body = body


@dataclass
class GeneratedImage:
    data: bytes
    media_type: str


@dataclass
class GenerationResult:
    model: str
    images: list[GeneratedImage]
    generation_id: str | None
    cost: Any
    usage: dict[str, Any]
    latency_s: float
    rate_headers: dict[str, str] = field(default_factory=dict)
    raw_meta: dict[str, Any] = field(default_factory=dict)


def _transient(exc: BaseException) -> bool:
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, ApiError) and exc.status in (500, 502, 503, 504, 520, 522, 524)


def _rate_headers(h: httpx.Headers) -> dict[str, str]:
    return {k: v for k, v in h.items() if "ratelimit" in k.lower() or k.lower() == "retry-after"}


def _retry_after(h: httpx.Headers) -> float | None:
    ra = h.get("retry-after")
    if ra:
        try:
            return float(ra)
        except ValueError:
            return None
    reset = h.get("x-ratelimit-reset")
    if reset:
        try:
            v = float(reset)
            return max(0.0, (v / 1000 if v > 1e11 else v) - time.time())
        except ValueError:
            return None
    return None


class OpenRouterClient:
    def __init__(self, guard: CostGuard, http: httpx.AsyncClient | None = None) -> None:
        self.guard = guard
        self.http = http or httpx.AsyncClient(
            base_url=config.BASE_URL,
            timeout=httpx.Timeout(180.0, connect=20.0),
            headers={
                "Authorization": f"Bearer {config.api_key()}",
                "X-Title": config.APP_TITLE,
            },
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _get_json(self, path: str, **params: Any) -> Any:
        r = await self.http.get(path, params=params or None)
        if r.status_code >= 400:
            raise ApiError(r.status_code, r.text)
        return r.json()

    async def refresh_whitelist(self) -> set[str]:
        """Rebuild the whitelist from the live catalogue. Image models must also be zero-priced
        on their image endpoints."""
        # the default listing omits image-output models: fetch the image listing explicitly too
        by_id = {m["id"]: m for m in (await self._get_json("/models"))["data"]}
        for m in (await self._get_json("/models", output_modalities="image"))["data"]:
            by_id[m["id"]] = m
        catalogue = list(by_id.values())
        candidates = free_models_from_catalogue(catalogue)
        image_ids = {
            m["id"]
            for m in catalogue
            if m["id"] in candidates and "image" in (m.get("architecture", {}).get("output_modalities") or [])
        }
        allowed = candidates - image_ids
        for mid in image_ids:
            eps = (await self._get_json(f"/images/models/{mid}/endpoints"))["endpoints"]
            if eps and all(pricing_is_zero(e.get("pricing")) for e in eps):
                allowed.add(mid)
        self.guard.set_whitelist(allowed)
        return allowed

    async def image_capabilities(self, model: str) -> dict[str, Any]:
        eps = (await self._get_json(f"/images/models/{model}/endpoints"))["endpoints"]
        return dict(eps[0]) if eps else {}

    async def _post_once(self, path: str, body: dict[str, Any]) -> httpx.Response:
        r = await self.http.post(path, json=body)
        if r.status_code == 429:
            raise RateLimited(_retry_after(r.headers), _rate_headers(r.headers), r.text)
        if r.status_code >= 400:
            raise ApiError(r.status_code, r.text)
        return r

    async def generate_images(
        self, model: str, prompt: str, n: int = 1, aspect_ratio: str | None = None, **extra: Any
    ) -> GenerationResult:
        self.guard.check_request(model)
        body: dict[str, Any] = {"model": model, "prompt": prompt, "n": n}
        if aspect_ratio:
            body["aspect_ratio"] = aspect_ratio
        body.update(extra)
        t0 = time.monotonic()
        resp: httpx.Response | None = None
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_transient),
            wait=wait_exponential_jitter(multiplier=5, max=120),
            stop=stop_after_attempt(4),
            reraise=True,
        ):
            with attempt:
                self.guard.check_request(model)  # re-check: HALT may have appeared meanwhile
                resp = await self._post_once("/images", body)
        assert resp is not None
        latency = time.monotonic() - t0
        payload = resp.json()
        usage = dict(payload.get("usage") or {})
        cost = usage.get("cost")
        gen_id = payload.get("id")
        self.guard.check_cost(model, cost, {"generation_id": gen_id, "phase": "inline-usage"})
        images = [
            GeneratedImage(base64.b64decode(d["b64_json"]), d.get("media_type") or "image/png")
            for d in payload.get("data") or []
            if d.get("b64_json")
        ]
        meta = {k: v for k, v in payload.items() if k not in ("data",)}
        return GenerationResult(model, images, gen_id, cost, usage, latency, _rate_headers(resp.headers), meta)

    async def key_usage(self) -> Any:
        """Total spend recorded on the key (GET /key -> data.usage). Used as a second cost layer."""
        return ((await self._get_json("/key")).get("data") or {}).get("usage")

    async def verify_generation_cost(self, generation_id: str, model: str, tries: int = 4) -> Any:
        """Post-hoc check through /generation. Returns total_cost or None if unavailable."""
        for i in range(tries):
            try:
                data = (await self._get_json("/generation", id=generation_id)).get("data") or {}
            except ApiError as e:
                if e.status == 404 and i < tries - 1:
                    await asyncio.sleep(3 * (i + 1))
                    continue
                return None
            cost = data.get("total_cost")
            if cost is None:
                return None
            self.guard.check_cost(model, cost, {"generation_id": generation_id, "phase": "generation-endpoint"})
            return cost
        return None
