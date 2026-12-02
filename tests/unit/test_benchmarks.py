"""Phase 4c: presets and their rules, grades and verdicts (no demos needed)."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import polars as pl

from stratmax.benchmarks import grading as G
from stratmax.benchmarks.presets import Preset, apply_rules, load_presets, references

ROOT = Path(__file__).resolve().parents[2]


def test_real_presets_load_and_map_to_the_team_divisions():
    ps = load_presets(ROOT / "config")
    assert {"tier1", "esea-main-na", "esea-advanced-na"} <= set(ps)
    refs = references(ps, "ESEA Main", "ESEA Advanced", "NA")
    assert refs == {"current_division": "esea-main-na", "target_division": "esea-advanced-na", "tier1": "tier1"}
    assert references(ps, "ESEA Main", None, "EU")["current_division"] is None  # regions never mix


def _matches(rows):
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "map_name": pl.String,
            "played_at": pl.Datetime,
            "team_a_name": pl.String,
            "team_b_name": pl.String,
        },
        orient="row",
    )


def test_rules_age_patch_teams_and_max_maps():
    p = Preset(
        "x",
        "X",
        "division",
        "Main",
        "NA",
        "manual",
        max_age_days=30,
        max_maps_per_team_per_map=2,
        patch_cutoff=date(2026, 10, 1),
    )
    m = _matches(
        [
            ("m1", "de_nuke", datetime(2026, 11, 18), "A", "B"),
            ("m2", "de_nuke", datetime(2026, 11, 17), "A", "B"),
            ("m3", "de_nuke", datetime(2026, 11, 16), "A", "B"),  # A and B already have 2 newer Nuke maps
            ("m4", "de_nuke", datetime(2026, 11, 15), "A", "C"),  # C still needs maps: kept
            ("m5", "de_nuke", datetime(2026, 9, 1), "D", "E"),  # too old
            ("m6", "de_nuke", datetime(2026, 11, 1), "D", "E"),
        ]
    )
    kept, left = apply_rules(m, p, today=date(2026, 11, 20))
    assert kept["match_id"].to_list() == ["m1", "m2", "m4", "m6"]
    reasons = dict(left.select("match_id", "reason").iter_rows())
    assert "newer maps" in reasons["m3"] and "older than 30" in reasons["m5"]
    p2 = Preset("y", "Y", "division", "Main", "NA", "manual", patch_cutoff=date(2026, 11, 2), teams=("A",))
    kept2, left2 = apply_rules(m, p2, today=date(2026, 11, 20))
    assert set(kept2["match_id"]) == {"m1", "m2", "m3", "m4"}
    assert "patch cutoff" in dict(left2.select("match_id", "reason").iter_rows())["m6"]


def test_grade_direction_and_ties():
    dist = [1.0, 2.0, 3.0, 4.0]
    assert G.grade(2.5, dist) == 50
    assert G.grade(5.0, dist) == 100 and G.grade(0.0, dist) == 0
    assert G.grade(2.0, dist) == 38  # one below, one tie (counts half): 1.5 / 4
    assert G.grade(0.5, dist, higher_is_better=False) == 100  # fewer deaths per round is better
    assert G.grade(None, dist) is None and G.grade(1.0, []) is None


def test_reference_thin_and_verdicts():
    k = G.Kpi("adr", "ADR")
    dist = pl.Series([60.0, 65.0, 70.0, 75.0, 80.0] * 2)
    ref = G.reference(78.0, dist, k, players=10, matches=6, min_players=10, min_matches=5, preset="p")
    assert ref["thin"] is False and ref["n"] == 10 and ref["median"] == 70.0 and ref["grade"] == 80
    assert G.verdict("ADR", 78.0, ref, "ESEA Advanced NA").startswith("ADR 78: well above ESEA Advanced NA")
    thin = G.reference(78.0, dist.head(4), k, 4, 1, 10, 5, "p")
    assert thin["thin"] and G.verdict("ADR", 78.0, thin, "x") is None  # thin references are never judged
    assert "missing" in G.reference(1.0, pl.Series([None], dtype=pl.Float64), k, 0, 0, 10, 5, "p")


def test_moments_cfg_for_cs2(tmp_path, monkeypatch):
    from stratmax.services.core import App
    from stratmax.services.mistakes import write_moments_cfg
    from stratmax.settings import load_settings

    monkeypatch.setenv("STRATMAX_DATA_DIR", str(tmp_path / "data"))
    app = App(load_settings(ROOT, overrides={"cs2": {"demo_folder": str(tmp_path / "csgo")}}))
    moments = [
        {
            "round": 3,
            "player": "Alpha",
            "explanation": 'peeked "A" alone; lost',
            "cs2": {"goto": "demo_gototick 100"},
        },
        {"round": 7, "player": "Echo", "explanation": "missed the jump", "cs2": {"goto": "demo_gototick 900"}},
    ]
    path = write_moments_cfg(app, "m_x", moments)
    text = path.read_text(encoding="utf-8")
    assert path == tmp_path / "csgo" / "cfg" / "stratmax.cfg"
    assert 'alias sm1 "demo_gototick 100"' in text and 'alias sm2 "demo_gototick 900"' in text
    assert "peeked 'A' alone, lost" in text  # quotes and ; can't break the console line
    assert write_moments_cfg(app, "m_y", []).read_text(encoding="utf-8").count("alias") == 0


def test_hltv_urls_are_only_read_never_fetched():
    import pytest

    from stratmax.benchmarks import wantlist as W

    info = W.parse_hltv_url("https://www.hltv.org/matches/2376543/furia-vs-falcons-blast-rivals-2026-season-2")
    assert info["hltv_id"] == 2376543 and info["team_a"] == "furia" and info["team_b_hint"] == "falcons"
    for bad in (
        "https://example.com/matches/1/a-vs-b",
        "https://www.hltv.org/results?team=1",
        "ftp://hltv.org/matches/1/x",
    ):
        with pytest.raises(ValueError):
            W.parse_hltv_url(bad)
    assert W.item_matches(info["slug"], "FURIA", "Falcons")
    assert not W.item_matches(info["slug"], "FURIA", "Vitality")
    assert W.same_team("Team Vitality", "Vitality") and not W.same_team("", "Vitality")


def test_want_list_needs():
    from stratmax.benchmarks import wantlist as W

    kept = [
        {"map_name": "de_nuke", "team_a_name": "FURIA", "team_b_name": "Falcons", "played_at": datetime(2026, 11, 1)},
        {"map_name": "de_nuke", "team_a_name": "Vitality", "team_b_name": "FURIA", "played_at": datetime(2026, 11, 9)},
        {"map_name": "de_ancient", "team_a_name": "FURIA", "team_b_name": "MOUZ", "played_at": datetime(2026, 11, 2)},
    ]
    t = {"teams": ["FURIA", "Falcons"], "maps": ["de_nuke"], "per_team_per_map": 3}
    rows = {(r["team"], r["map"]): r for r in W.needs(t, kept)}
    assert rows[("FURIA", "de_nuke")]["have"] == 2 and rows[("FURIA", "de_nuke")]["missing"] == 1
    assert rows[("Falcons", "de_nuke")]["missing"] == 2
    assert rows[("FURIA", "de_nuke")]["newest"].startswith("2026-11-09")
    assert rows[("FURIA", "de_nuke")]["find_on_hltv"] == "https://www.hltv.org/search?query=FURIA"
