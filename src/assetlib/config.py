"""Paths and constants. Everything is resolved relative to the project root."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("ASSETLIB_ROOT", Path(__file__).resolve().parents[2]))
STATE = ROOT / "state"
LIBRARY = ROOT / "library"
RAW = LIBRARY / "raw"
ASSETS = LIBRARY / "assets"
REPORTS = ROOT / "reports"
DOCS = ROOT / "docs"
DB_PATH = STATE / "pipeline.sqlite3"
HALT_FILE = STATE / "HALT"  # presence = cost incident, nothing may run
PAUSE_FILE = STATE / "PAUSE"  # presence = operator pause (removable)
PID_FILE = STATE / "daemon.pid"
LOG_FILE = STATE / "daemon.log"
INCIDENTS = STATE / "incidents.jsonl"

BASE_URL = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
APP_TITLE = "alexandrie-project"  # never a GitHub URL or account in OpenRouter headers

PRIMARY_MODEL = "recraft/recraft-v4.1-flash-v2:free"

# Initial assumptions, overwritten by measured values stored in the DB (see ADR 0003).
DEFAULT_RPM = 18  # documented free-tier limit is 20/min; stay just under it
DEFAULT_DAILY_CAP = 50  # conservative until the account tier is measured
WHITELIST_REFRESH_S = 3600


def api_key() -> str:
    """Return the bearer value sent to OpenRouter.

    By default a dummy value is sent (the operator's instruction is that auth is done by a
    proxy). Reading the real key from the environment requires an explicit opt-in.
    """
    key_file = STATE / "openrouter.key"  # project-scoped key provided by the operator (ADR 0006)
    if key_file.exists():
        k = key_file.read_text().strip()
        if k:
            return k
    if os.environ.get("ASSETLIB_USE_ENV_KEY") == "1":
        key = os.environ.get("OPENROUTER_API_KEY", "")
        if key:
            return key
    return "dummy-key-auth-by-proxy"


def ensure_dirs() -> None:
    for d in (STATE, RAW, ASSETS, REPORTS, DOCS / "decisions"):
        d.mkdir(parents=True, exist_ok=True)
