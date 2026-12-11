"""Phase 15 (D-145): the chat's clips can highlight players."""

from __future__ import annotations

import pytest

from stratmax.services.analysis import AnalysisError
from stratmax.services.clips import _focus


def test_focus_by_name_or_steamid_any_case():
    players = {"7656": {"name": "Alpha"}, "7657": {"name": "Echo"}}
    assert _focus(players, None) == set()
    assert _focus(players, ["alpha", "7657"]) == {"7656", "7657"}
    with pytest.raises(AnalysisError, match="players: Alpha, Echo"):
        _focus(players, ["nobody"])
