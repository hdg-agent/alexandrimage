from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from assetlib import config

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture()
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copy(REPO / "taxonomy.yaml", tmp_path / "taxonomy.yaml")
    state = tmp_path / "state"
    lib = tmp_path / "library"
    for name, val in {
        "ROOT": tmp_path,
        "STATE": state,
        "LIBRARY": lib,
        "RAW": lib / "raw",
        "ASSETS": lib / "assets",
        "REPORTS": tmp_path / "reports",
        "DOCS": tmp_path / "docs",
        "DB_PATH": state / "pipeline.sqlite3",
        "HALT_FILE": state / "HALT",
        "PAUSE_FILE": state / "PAUSE",
        "PID_FILE": state / "daemon.pid",
        "LOG_FILE": state / "daemon.log",
        "INCIDENTS": state / "incidents.jsonl",
    }.items():
        monkeypatch.setattr(config, name, val)
    config.ensure_dirs()
    return tmp_path
