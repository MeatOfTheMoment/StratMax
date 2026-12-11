"""D-132: a preset's `scouting:` (a list of teams, or all) lets team views use its benchmark demos (tiny catalog)."""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path

import pytest

from stratmax.benchmarks.presets import load_presets
from stratmax.services import benchpage as BP
from stratmax.services import scouting as SC
from stratmax.services import teampage
from stratmax.services.analysis import Analysis, AnalysisError, Query
from stratmax.services.app_actions import preset_save
from stratmax.services.core import App
from stratmax.settings.loader import load_settings
from stratmax.storage import catalog

ROOT = Path(__file__).resolve().parents[2]
BENCH = "m_0123456789abcdef"  # Alpha vs Bravo, benchmark:esea-main-na
OPP = "m_fedcba9876543210"  # Alpha vs Charlie, opponent
TIER1 = "m_00000000000000aa"  # Alpha vs Delta, benchmark:tier1


def _scouting(app: App, preset: str, value: str) -> None:
    p = app.settings.config_dir / "presets" / f"{preset}.yaml"
    keep = lambda m: f"scouting: {value}{m.group(1) or ''}"  # noqa: E731 (the line's comment stays)
    text = re.sub(r"^scouting:[ \t]*[^#\n]*?([ \t]*#.*)?$", keep, p.read_text("utf-8"), count=1, flags=re.M)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def app(tmp_path, monkeypatch):
    root = tmp_path / "proj with space"  # a copy of config/: presets change here, never the real files
    shutil.copytree(ROOT / "config", root / "config", ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("STRATMAX_TEAM_FILE", str(ROOT / "tests" / "fixtures" / "my_team.yaml"))
    a = App(load_settings(root))
    a.layout.ensure()
    catalog.migrate(a.layout)
    for pid in ("esea-main-na", "tier1"):
        _scouting(a, pid, "[]")
    with catalog.write(a.layout) as con:
        for mid, other, scope, preset in (
            (BENCH, "Bravo", "benchmark", "esea-main-na"),
            (OPP, "Charlie", "opponent", ""),
            (TIER1, "Delta", "benchmark", "tier1"),
        ):
            con.execute(
                "INSERT INTO matches (match_id, fingerprint, map_name, tick_rate, played_at, team_a_name, team_b_name,"
                " score_a, score_b) VALUES (?, ?, 'de_nuke', 64, ?, 'Alpha', ?, 13, 7)",
                [mid, mid, datetime(2026, 11, 20), other],
            )
            con.execute("INSERT INTO match_scopes VALUES (?, ?, ?, now(), 'test')", [mid, scope, preset])
            for key, name in (("A", "Alpha"), ("B", other)):
                con.execute(
                    "INSERT INTO match_teams (match_id, team_key, team_name) VALUES (?, ?, ?)", [mid, key, name]
                )
    return a


def _ids(app, team, q=None):
    return sorted(Analysis(app).team_matches(q or Query(), team)["match_id"].to_list())


def test_scouting_all_list_or_one_name(app):
    _scouting(app, "esea-main-na", "all")
    _scouting(app, "tier1", "Delta")
    p = load_presets(app.settings.config_dir)
    assert p["esea-main-na"].scout_all and p["esea-main-na"].scouting == ()
    assert not p["tier1"].scout_all and p["tier1"].scouting == ("Delta",)


def test_team_views_use_benchmark_demos_only_of_scouted_teams(app):
    # the default scope is every match without a benchmark tag (here OPP); a scouted team's view adds its own
    # benchmark demos (only that team's rounds are then used)
    assert _ids(app, "Alpha") == [OPP] and _ids(app, "Bravo") == [OPP]  # nothing scouted yet
    _scouting(app, "esea-main-na", "all")
    assert _ids(app, "Alpha") == sorted([BENCH, OPP])  # every team of Main, not tier 1's demos
    assert _ids(app, "bravo") == sorted([BENCH, OPP])
    assert _ids(app, "Delta") == [OPP]
    a = Analysis(app)
    a.team_matches(Query(), "Bravo")
    assert "1 benchmark matches of Bravo included" in a.scout_notes[0]
    assert _ids(app, "Alpha", Query(scope="opponent")) == [OPP]  # a named scope stays as asked
    with pytest.raises(AnalysisError):  # the other filters still apply to the benchmark demos
        _ids(app, "Bravo", Query(map_name="mirage"))
    _scouting(app, "tier1", "[Delta]")
    assert _ids(app, "Delta") == sorted([OPP, TIER1])
    assert TIER1 not in _ids(app, "Alpha")  # Alpha is not on tier 1's list
    assert SC.scouted_by(app, "Delta") == ["tier1"]


def test_the_ops_lists_scouted_teams(app):
    _scouting(app, "esea-main-na", "all")
    teams = {t["team"]: t for t in teampage.opponents(app)["teams"]}
    assert teams["Bravo"]["benchmark_demos"] == 1 and teams["Bravo"]["scouting_enabled"]
    assert teams["Charlie"]["opponent_demos"] == 1 and not teams["Charlie"]["scouting_enabled"]
    assert "Delta" not in teams


def test_switch_and_preset_save_write_all(app):
    BP.save_scouting(app, "esea-main-na", True)
    path = app.settings.config_dir / "presets" / "esea-main-na.yaml"
    assert "scouting: all" in path.read_text("utf-8") and "# teams whose" in path.read_text("utf-8")  # comment kept
    assert BP.page(app, "esea-main-na")["scouting"] == {"all": True, "teams": []}
    preset_save(app, {"id": "esea-main-na", "name": "ESEA Main NA"})  # other fields: the switch stays
    assert load_presets(app.settings.config_dir)["esea-main-na"].scout_all
    BP.save_scouting(app, "esea-main-na", False)
    assert BP.page(app, "esea-main-na")["scouting"] == {"all": False, "teams": []}
    preset_save(app, {"id": "tier1", "scouting": ["Delta", "Echo"]})
    assert load_presets(app.settings.config_dir)["tier1"].scouting == ("Delta", "Echo")
    with pytest.raises(ValueError):
        BP.save_scouting(app, "nope", True)
