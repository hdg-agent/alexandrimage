"""Hard zero-cost guard.

Three layers (ADR 0002):
1. whitelist built from the public model catalogue: a model is allowed only if its id ends
   with ``:free`` and every price field it exposes is exactly zero, in both the generic
   catalogue and the image-endpoint catalogue;
2. every request is refused unless its model is on the current whitelist (refreshed hourly);
3. after each generation the reported cost is checked; any non-zero or unparsable cost
   writes the HALT file, which every later request checks first. No automatic recovery:
   only a human deleting ``state/HALT`` re-enables the pipeline.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import config


class CostGuardError(RuntimeError):
    """Base error: the request must not be sent."""


class ModelNotWhitelisted(CostGuardError):
    pass


class PipelineHalted(CostGuardError):
    pass


class CostIncident(CostGuardError):
    pass


def _is_zero(value: Any) -> bool:
    if value is None or value == "":
        return True
    try:
        return Decimal(str(value)) == 0
    except InvalidOperation:
        return False  # unknown format: treat as paid


def pricing_is_zero(pricing: Mapping[str, Any] | Iterable[Mapping[str, Any]] | None) -> bool:
    """True only if every price in a pricing object (or list of pricing rows) is exactly 0.

    ``discount`` is not a price and is ignored. An absent pricing object is *not* free.
    """
    if pricing is None:
        return False
    if isinstance(pricing, Mapping):
        return all(_is_zero(v) for k, v in pricing.items() if k != "discount")
    rows = list(pricing)
    if not rows:
        return False
    return all(_is_zero(r.get("cost_usd", r.get("price"))) for r in rows)


def free_models_from_catalogue(models: Iterable[Mapping[str, Any]]) -> set[str]:
    out = set()
    for m in models:
        mid = str(m.get("id", ""))
        if mid.endswith(":free") and pricing_is_zero(m.get("pricing")):
            out.add(mid)
    return out


def halt(reason: str, details: Mapping[str, Any] | None = None, halt_file: Path | None = None) -> None:
    """Write the HALT marker and an incident record. Idempotent."""
    hf = halt_file or config.HALT_FILE
    hf.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": datetime.now(UTC).isoformat(), "reason": reason, "details": dict(details or {})}
    with hf.open("a") as fh:
        fh.write(json.dumps(record) + "\n")
    inc = hf.parent / "incidents.jsonl"
    with inc.open("a") as fh:
        fh.write(json.dumps(record) + "\n")


@dataclass
class CostGuard:
    halt_file: Path = field(default_factory=lambda: config.HALT_FILE)
    whitelist: set[str] = field(default_factory=set)
    refreshed_at: float = 0.0
    refresh_every: float = config.WHITELIST_REFRESH_S

    def is_halted(self) -> bool:
        return self.halt_file.exists()

    def needs_refresh(self, now: float | None = None) -> bool:
        return (time.time() if now is None else now) - self.refreshed_at >= self.refresh_every

    def set_whitelist(self, models: set[str], now: float | None = None) -> None:
        self.whitelist = set(m for m in models if m.endswith(":free"))
        self.refreshed_at = time.time() if now is None else now

    def check_request(self, model: str, now: float | None = None) -> None:
        if self.is_halted():
            raise PipelineHalted(f"HALT present at {self.halt_file}; delete it manually after review")
        if not model.endswith(":free"):
            raise ModelNotWhitelisted(f"{model}: only ':free' models are allowed")
        if self.needs_refresh(now):
            raise ModelNotWhitelisted("whitelist is stale; refresh it before sending requests")
        if model not in self.whitelist:
            raise ModelNotWhitelisted(f"{model} is not on the verified zero-cost whitelist")

    def check_cost(self, model: str, cost: Any, context: Mapping[str, Any] | None = None) -> None:
        """Verify the cost reported for a finished generation. Missing cost is tolerated
        (recorded as unknown) only if the caller passes ``None``; anything else must be 0."""
        if cost is None:
            return
        if not _is_zero(cost):
            details = {"model": model, "cost": str(cost), **dict(context or {})}
            halt("non-zero cost reported", details, self.halt_file)
            raise CostIncident(f"non-zero cost {cost} for {model}; pipeline halted")
