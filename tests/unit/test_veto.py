"""Phase 14 (D-143): veto scoring and walkthrough, match prep's per-map tables, the printable prep."""

from __future__ import annotations

import polars as pl
import pytest

from stratmax.analytics import veto as V
from stratmax.services import faceit_scout as FS
from stratmax.services import matchprep as MP
from stratmax.settings.analysis import Veto

CFG = Veto()


def row(mp, rank, us=(0, 0), demo=(0, 0), faceit=None, recent=None):
    return {
        "map": mp,
        "pool_rank": rank,
        "us": {"rounds": us[0], "won": us[1]},
        "them_demo": {"rounds": demo[0], "won": demo[1]},
        "them_faceit": {"played": faceit[0], "won": faceit[1]} if faceit else None,
        "them_recent": {"played": recent[0], "won": recent[1]} if recent else None,
    }


def test_shrink_pulls_thin_samples_to_half():
    assert V.shrink(0, 0, 40) == 0.5
    assert V.shrink(10, 10, 40) == pytest.approx(30 / 50)
    assert V.shrink(100, 100, 40) > V.shrink(10, 10, 40)


def test_edge_uses_their_demos_only_with_enough_rounds():
    e = V.edge(row("de_nuke", 1, us=(100, 60), demo=(10, 9), faceit=(5, 1)), CFG, 7)
    assert e["their_source"] == "faceit"  # 10 demo rounds < their_demo_min_rounds
    assert any("FACEIT" in r for r in e["reasons"])
    e2 = V.edge(row("de_nuke", 1, us=(100, 60), demo=(100, 70)), CFG, 7)
    assert e2["their_source"] == "demos" and e2["theirs"] > 0
    assert e2["score"] < V.edge(row("de_nuke", 1, us=(100, 60), demo=(100, 40)), CFG, 7)["score"]


def test_edge_penalises_maps_we_have_hardly_played():
    none = V.edge(row("de_dust2", None), CFG, 7)
    assert none["thin_penalty"] == pytest.approx(CFG.thin_penalty * 100)
    assert "we have no stored rounds here" in none["reasons"]
    assert none["score"] < 0


def test_pool_bonus_favours_our_first_map():
    a = V.edge(row("a", 1, us=(50, 25)), CFG, 4)
    b = V.edge(row("b", 4, us=(50, 25)), CFG, 4)
    assert a["pool_bonus"] > b["pool_bonus"] > 0


def test_sequence_cut_or_extended_to_the_pool():
    bo3 = CFG.formats["bo3"]
    assert len(V.sequence(bo3, 7)) == 6
    assert len(V.sequence(bo3, 5)) == 4
    ext = V.sequence(bo3, 9)
    assert len(ext) == 8 and ext[6:] == [("first", "ban"), ("second", "ban")]


ROWS = [
    row("de_nuke", 1, us=(150, 90), faceit=(30, 12)),
    row("de_mirage", 2, us=(80, 40), demo=(60, 30), faceit=(18, 10)),
    row("de_ancient", 3, us=(100, 55), demo=(140, 80), faceit=(23, 16)),
    row("de_dust2", 4, demo=(190, 100), faceit=(27, 16)),
    row("de_inferno", None, us=(40, 20), faceit=(13, 8)),
]


def test_walk_bo1_bans_our_worst_and_leaves_one_map():
    res = V.walk(ROWS, CFG.formats["bo1"], "us", [], CFG)
    assert len(res["steps"]) == 4 and res["left"]
    assert res["steps"][0]["actor"] == "us" and res["steps"][0]["map"] == "de_dust2"  # no rounds of ours
    assert res["steps"][1]["actor"] == "them" and res["steps"][1]["assumed"]
    assert res["played"] == [res["left"]]
    assert res["assumed_steps"] == [2, 4]


def test_walk_bo3_picks_our_best_and_respects_overrides():
    res = V.walk(ROWS, CFG.formats["bo3"], "them", [], CFG)
    first_us = res["steps"][1]
    assert first_us["actor"] == "us" and first_us["action"] == "ban"
    ours_pick = next(s for s in res["steps"] if s["actor"] == "us" and s["action"] == "pick")
    assert ours_pick["map"] == "de_nuke"  # 60 % of 150 rounds, pool #1
    assert res["steps"][0]["map"] == "de_inferno"  # their hint: the map they play least
    # their first ban really was Nuke: the walkthrough follows and our pick moves on
    res2 = V.walk(ROWS, CFG.formats["bo3"], "them", ["de_nuke"], CFG)
    assert res2["steps"][0]["set_by_user"] and not res2["steps"][0]["assumed"]
    pick2 = next(s for s in res2["steps"] if s["actor"] == "us" and s["action"] == "pick")
    assert pick2["map"] != "de_nuke"
    assert "de_nuke" not in res2["played"]


def test_walk_ignores_a_map_already_gone():
    res = V.walk(ROWS, CFG.formats["bo1"], "us", ["de_dust2", "de_dust2"], CFG)
    assert res["notes"] and res["steps"][1]["map"] != "de_dust2"


def test_their_hint_uses_only_their_records():
    h = V.their_hint(ROWS, [r["map"] for r in ROWS], "ban", CFG)
    assert h["map"] == "de_inferno"  # played least on FACEIT (13)
    p = V.their_hint(ROWS, [r["map"] for r in ROWS], "pick", CFG)
    assert p["map"] == "de_ancient"  # 16-7


def test_side_choice_needs_our_side_rounds():
    r = row("de_nuke", 1, us=(100, 55))
    assert V.side_choice(r, CFG) is None
    r["us"].update({"CT": {"rounds": 50, "won": 35}, "T": {"rounds": 50, "won": 20}})
    r["them_demo"].update({"CT": {"rounds": 40, "won": 20}, "T": {"rounds": 40, "won": 20}})
    sc = V.side_choice(r, CFG)
    assert sc["start"] == "CT" and sc["by_side"]["CT"]["n_ours"] == 50


def test_side_rounds_and_match_records():
    tr = pl.DataFrame(
        {
            "match_id": ["m1"] * 4 + ["m2"] * 2,
            "round_num": [1, 2, 3, 4, 1, 2],
            "map_name": ["de_nuke"] * 4 + ["de_mirage"] * 2,
            "side": ["CT", "CT", "T", "T", "T", "CT"],
            "won": [True, False, True, True, False, False],
        }
    )
    out = MP.side_rounds(tr)
    assert out["de_nuke"] == {"rounds": 4, "won": 3, "CT": {"rounds": 2, "won": 1}, "T": {"rounds": 2, "won": 2}}
    matches = pl.DataFrame(
        {"match_id": ["m1", "m2"], "map_name": ["de_nuke", "de_mirage"], "score_a": [13, 5], "score_b": [7, 13]}
    )
    pairs = pl.DataFrame({"match_id": ["m1", "m2"], "team_key": ["B", "B"]})
    rec = MP.match_records(matches, pairs)
    assert rec == {"de_nuke": {"matches": 1, "matches_won": 0}, "de_mirage": {"matches": 1, "matches_won": 1}}


def test_map_pool_from_faceit_voting():
    d = {"voting": {"map": {"entities": [{"class_name": "de_nuke"}, {"game_map_id": "mirage"}, {"x": 1}]}}}
    assert FS.map_pool_of(d) == ["de_nuke", "de_mirage"]
    assert FS.map_pool_of({}) == []


def test_markdown_lists_steps_and_labels_faceit():
    res = V.walk(ROWS, CFG.formats["bo3"], "us", [], CFG)
    maps = []
    for r in ROWS:
        maps.append({**r, "edge": res["edges"][r["map"]], "side_choice": None})
        maps[-1]["us"].setdefault("matches", 0)
        maps[-1]["them_demo"].setdefault("matches", 0)
    p = {
        "us": "Night Owls",
        "opponent": "Comets",
        "format": "bo3",
        "first": "us",
        "pool": {"maps": [r["map"] for r in ROWS], "source": "test"},
        "maps": maps,
        "veto": {k: v for k, v in res.items() if k != "edges"},
        "sample": {"us": None, "them": None},
        "notes": ["from FACEIT, scoreboard only"],
    }
    md = MP.markdown(p)
    assert "| 1 | Night Owls | ban" in md and "Decider" in md
    assert "assumed" in md and "scoreboard only" in md
