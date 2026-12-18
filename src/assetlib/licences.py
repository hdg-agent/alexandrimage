"""Licence tag attached to every asset (ADR 0001): personal, local, non-commercial use only."""

from __future__ import annotations

from typing import Any

PERSONAL = {"id": "personal-use", "ref": "docs/decisions/0001-licences.md"}


def licence_for(model: str) -> dict[str, Any]:
    return dict(PERSONAL)
