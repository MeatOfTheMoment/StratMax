from __future__ import annotations

from pathlib import Path

import pytest

from stratmax.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Real config/ files (the team from tests/fixtures/my_team.yaml), and a throwaway data folder whose path contains
    a space (like the project folder)."""
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(tmp_path / "data with space"))
    monkeypatch.setenv("STRATMAX_TEAM_FILE", str(ROOT / "tests" / "fixtures" / "my_team.yaml"))
    return load_settings(ROOT)
