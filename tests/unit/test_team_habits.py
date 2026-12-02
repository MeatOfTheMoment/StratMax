"""Phase 3c: zone areas, setups and stacks, site hits, executes, retake vs save (small fixtures, no demos)."""

from __future__ import annotations

from pathlib import Path

import polars as pl

from stratmax.analytics import team as T
from stratmax.maps.zones import load_zone_map

ROOT = Path(__file__).resolve().parents[2]


def level(kind: str, n: int) -> str:
    return "insufficient" if n < 3 else "low"


def test_zone_areas_sites_and_unknown_place_fallback(tmp_path):
    folder = tmp_path / "de_test"
    folder.mkdir()
    (folder / "zones@2026-01-01.yaml").write_text(
        "map: de_test\nplaces:\n"
        "  BombsiteA: {zone: a_site, name: A Site, site: A, area: A}\n"
        "  Outside: {zone: outside, name: Outside, area: outside}\n"
        "polygons:\n"
        "  - {zone: red, name: Red, within: [Outside], z: [-10, 10], polygon: [[0, 0], [10, 0], [10, 10], [0, 10]]}\n",
        encoding="utf-8",
    )
    zm = load_zone_map(tmp_path, "de_test")
    assert zm.area_of() == {"a_site": "A", "outside": "outside", "red": "outside"}  # the spot inherits its area
    assert zm.site_of() == {"a_site": "A"}
    df = pl.DataFrame({"X": [5.0, 50.0], "Y": [5.0, 50.0], "Z": [0.0, 0.0], "last_place_name": ["Outside", "NewRoom"]})
    out = zm.assign(df)
    assert out["zone"].to_list() == ["red", "NewRoom"]  # a place missing from the file keeps the game's name
    assert out["zone_source"].to_list() == ["polygon", "game_place"]


def test_real_zone_files_have_areas_for_every_place():
    for m in ("de_nuke", "de_ancient"):
        zm = load_zone_map(ROOT / "mapdata", m)
        assert zm.has_file
        missing = [s["zone"] for s in zm.places.values() if "area" not in s]
        assert missing == [], (m, missing)
        assert set(zm.site_of().values()) == {"A", "B"}


def _snap(rows):
    return pl.DataFrame(rows, schema=["match_id", "round_num", "team_key", "side", "steamid", "zone"], orient="row")


def test_formations_and_stacks():
    areas = {"a": "A", "a2": "A", "b": "B", "m": "mid"}
    snap = _snap(
        [("m", 1, "A", "CT", i, z) for i, z in enumerate(["a", "a", "a2", "b", "m"])]
        + [("m", 2, "A", "CT", i, z) for i, z in enumerate(["a", "b", "b", "m"])]
    )
    f = T.formations(snap, areas).sort("round_num")
    assert f["formation"].to_list() == ["A3 B1 mid1", "A1 B2 mid1"]
    assert f["stack"].to_list() == ["A", None]
    assert f["alive_at_setup"].to_list() == [5, 4]
    form = f.with_columns(full_team=pl.col("alive_at_setup") == 5)
    s = T.summarize_setups(form, level)["CT"]
    assert s["rounds"] == 1 and s["rounds_with_someone_dead_before_setup"] == 1
    assert s["stacks"]["A"]["rounds"] == 1
    assert {z["zone"]: z["rounds"] for z in s["zones_held"]} == {"a": 2, "b": 2, "m": 2, "a2": 1}


def _zs(rows):
    return pl.DataFrame(
        rows, schema=["match_id", "round_num", "steamid", "team_key", "side", "tick", "seconds", "zone"], orient="row"
    )


def test_site_hits_plant_entry_and_none():
    site_of = {"a_site": "A", "b_site": "B"}
    zs = _zs(
        [
            ("m", 1, 1, "A", "T", 640, 10.0, "a_site"),  # round 1: two on A, plant at B later
            ("m", 1, 2, "A", "T", 704, 11.0, "a_site"),
            ("m", 1, 3, "A", "T", 1280, 20.0, "b_site"),
            ("m", 2, 1, "A", "T", 960, 15.0, "b_site"),  # round 2: two on B, no plant
            ("m", 2, 2, "A", "T", 1024, 16.0, "b_site"),
            ("m", 3, 1, "A", "T", 960, 15.0, "b_site"),  # round 3: only one on B
        ]
    )
    entries = T.site_entries(zs, site_of)
    assert sorted(entries.select("round_num", "site", "seconds").rows()) == [(1, "A", 11.0), (2, "B", 16.0)]
    t_rounds = pl.DataFrame({"match_id": ["m"] * 3, "round_num": [1, 2, 3], "team_key": ["A"] * 3})
    plants = pl.DataFrame({"match_id": ["m"], "round_num": [1], "tick": [1920], "bombsite": ["B"]})
    ti = pl.DataFrame(
        {"match_id": ["m"] * 3, "round_num": [1, 2, 3], "freeze_end_tick": [0] * 3, "tick_rate": [64.0] * 3}
    )
    hits = T.site_hits(t_rounds, plants, entries, ti).sort("round_num")
    assert hits["hit_site"].to_list() == ["B", "B", None]
    assert hits["hit_source"].to_list() == ["plant", "entry", "none"]
    assert hits["hit_seconds"].to_list() == [30.0, 16.0, None]  # B was never entered by two before the plant


def test_execute_composition():
    site_of = {"a_site": "A"}
    hits = pl.DataFrame(
        {
            "match_id": ["m"],
            "round_num": [1],
            "team_key": ["A"],
            "hit_site": ["A"],
            "hit_source": ["plant"],
            "hit_seconds": [40.0],
        }
    )
    zs = _zs(
        [("m", 1, i, "A", "T", 0, 41.0 + i, "a_site") for i in range(1, 4)] + [("m", 1, 4, "A", "T", 0, 60.0, "a_site")]
    )
    throws = pl.DataFrame(
        {
            "match_id": ["m"] * 4,
            "round_num": [1] * 4,
            "team_key": ["A"] * 4,
            "seconds": [30.0, 35.0, 39.0, 10.0],  # the last one is too early to count
            "type": ["smoke", "flashbang", "molotov", "smoke"],
        }
    )
    ex = T.execute_composition(hits, zs, throws, site_of).row(0, named=True)
    assert ex["players_on_site"] == 3  # player 4 arrived 20 s after the hit
    assert (ex["smokes"], ex["flashes"], ex["molotovs"], ex["he"]) == (1, 1, 1, 0)


def test_post_plant_retake_save_caught():
    ct = pl.DataFrame({"match_id": ["m"] * 4, "round_num": [1, 2, 3, 4], "team_key": ["A"] * 4})
    plants = pl.DataFrame({"match_id": ["m"] * 4, "round_num": [1, 2, 3, 4], "tick": [100] * 4, "bombsite": ["B"] * 4})
    pr = pl.DataFrame(
        {
            "match_id": ["m"] * 8,
            "round_num": [1, 1, 2, 2, 3, 3, 4, 4],
            "steamid": [1, 9, 1, 9, 1, 9, 1, 9],
            "team_key": ["A", "B"] * 4,
        }
    )
    kills = pl.DataFrame(
        {
            "match_id": ["m", "m", "m"],
            "round_num": [3, 4, 1],
            "tick": [150, 50, 160],
            "attacker_steamid": [9, 9, 9],
            "victim_steamid": [1, 1, 1],
        }
    )
    damages = pl.DataFrame(
        {"match_id": ["m"], "round_num": [3], "tick": [150], "attacker_steamid": [9], "victim_steamid": [1]}
    )
    rounds = pl.DataFrame(
        {"match_id": ["m"] * 4, "round_num": [1, 2, 3, 4], "end_tick": [300] * 4, "winner_team_key": ["B"] * 4}
    )
    zs = _zs([("m", 1, 1, "A", "CT", 140, 0.0, "b_site")])  # round 1: CT walked onto B after the plant, then died
    pp = T.post_plant(ct, plants, pr, kills, damages, rounds, zs, {"b_site": "B"}).sort("round_num")
    assert pp["decision"].to_list() == ["retake", "save", "caught", "nobody_alive"]
    assert pp["ct_alive"].to_list() == [1, 1, 1, 0]
    s = T.summarize_post_plant(pp, level)["all"]
    assert (s["retake"]["rounds"], s["save"]["rounds"], s["caught"]["rounds"], s["nobody_alive"]) == (1, 1, 1, 1)
