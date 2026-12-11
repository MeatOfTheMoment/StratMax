"""Zones, buy types, timing summaries, habits and the glossary."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

from stratmax.analytics import habits, timings
from stratmax.analytics.buy_types import classify_simple
from stratmax.glossary import glossary, lookup
from stratmax.maps.zones import PolygonZone, ZoneMap, load_zone_map, points_in_polygon
from stratmax.settings.analysis import SimpleBuyTypes, Tendencies, Thresholds, load_analysis, load_buy_types

ROOT = Path(__file__).resolve().parents[2]


def test_points_in_polygon():
    sq = ((0, 0), (10, 0), (10, 10), (0, 10))
    res = points_in_polygon(np.array([5.0, 15.0, 0.5]), np.array([5.0, 5.0, 9.5]), sq)
    assert res.tolist() == [True, False, True]


def test_polygon_beats_place_name_and_respects_height():
    zm = ZoneMap(
        "de_test",
        "2026-01-01",
        places={"Outside": {"zone": "outside", "name": "Outside"}},
        polygons=[PolygonZone("silo_top", "Silo top", ((0, 0), (10, 0), (10, 10), (0, 10)), 100, 200)],
    )
    df = pl.DataFrame(
        {
            "X": [5.0, 5.0, 50.0, 1.0],
            "Y": [5.0, 5.0, 50.0, 1.0],
            "Z": [150.0, 0.0, 0.0, 0.0],
            "last_place_name": ["Outside", "Outside", "Outside", "Nowhere"],
        }
    )
    out = zm.assign(df)
    assert out["zone"].to_list() == ["silo_top", "outside", "outside", "Nowhere"]  # unlisted place: game name (D-065)
    assert out["zone_source"].to_list() == ["polygon", "place", "place", "game_place"]


def test_maps_without_zone_file_use_game_place_names(tmp_path):
    zm = load_zone_map(tmp_path, "de_ancient")
    assert not zm.has_file
    out = zm.assign(pl.DataFrame({"X": [0.0], "Y": [0.0], "Z": [0.0], "last_place_name": ["Mid"]}))
    assert out.row(0, named=True)["zone"] == "Mid" and out.row(0, named=True)["zone_source"] == "game_place"


def test_nuke_zone_file_covers_all_measured_place_names():
    zm = load_zone_map(ROOT / "mapdata", "de_nuke", date(2026, 11, 19))
    assert zm.has_file and len(zm.places) == 29
    assert zm.places["BombsiteA"]["site"] == "A"
    assert len({p["zone"] for p in zm.places.values()}) == 29


def test_buy_types_pistol_rounds_and_thresholds():
    rounds = pl.DataFrame(
        {
            "match_id": ["m"] * 5,
            "round_num": [1, 2, 13, 14, 25],
            "half": [1, 1, 2, 2, 3],
            "is_overtime": [False, False, False, False, True],
        }
    )
    tr = pl.DataFrame(
        {
            "match_id": ["m"] * 5,
            "round_num": [1, 2, 13, 14, 25],
            "team_key": ["A"] * 5,
            "equip_value_freeze_end_total": [4000, 4999, 3000, 19999, 20000],
        }
    )
    out = classify_simple(tr, rounds, SimpleBuyTypes())
    assert out.sort("round_num")["buy_type"].to_list() == ["pistol", "eco", "pistol", "force", "full"]


def test_config_files_load():
    a = load_analysis(ROOT / "config")
    assert a.confidence.rounds.level(10) == "insufficient" and a.confidence.rounds.level(250) == "high"
    assert load_buy_types(ROOT / "config").simple.full_from == 20000


def test_summarize_reports_median_spread_and_confidence():
    df = pl.DataFrame({"zone": ["a"] * 6 + ["b"], "seconds": [1.0, 2, 3, 4, 5, 6, 9]})
    out = timings.summarize(df, ["zone"], "seconds", Thresholds(insufficient_below=2, low_below=5, medium_below=10))
    a = out.filter(pl.col("zone") == "a").row(0, named=True)
    assert a["median"] == 3.5 and a["n"] == 6 and a["confidence"] == "medium"
    assert out.filter(pl.col("zone") == "b")["confidence"][0] == "insufficient"


def test_first_contacts_and_team_first():
    dmg = pl.DataFrame(
        {
            "match_id": ["m", "m"],
            "round_num": [1, 1],
            "tick": [300, 500],
            "attacker_steamid": [1, 2],
            "attacker_side": ["CT", "CT"],
            "victim_steamid": [3, 3],
            "victim_side": ["T", "T"],
        },
        schema_overrides={"attacker_steamid": pl.UInt64, "victim_steamid": pl.UInt64},
    )
    pr = pl.DataFrame(
        {"match_id": ["m"] * 3, "round_num": [1] * 3, "steamid": [1, 2, 3], "team_key": ["A", "A", "B"]},
        schema_overrides={"steamid": pl.UInt64},
    )
    rounds = pl.DataFrame({"match_id": ["m"], "round_num": [1], "freeze_end_tick": [100], "end_tick": [1000]})
    fc = timings.first_contacts(dmg, pr, rounds, pl.DataFrame({"match_id": ["m"], "tick_rate": [100.0]}))
    got = {r["steamid"]: (r["first_contact_s"], r["team_first_contact"]) for r in fc.to_dicts()}
    assert got == {1: (2.0, True), 2: (4.0, False), 3: (2.0, True)}


def test_zone_entries_and_setup_positions():
    zs = pl.DataFrame(
        {
            "match_id": ["m"] * 4,
            "round_num": [1] * 4,
            "steamid": [1] * 4,
            "side": ["CT"] * 4,
            "tick": [100, 200, 300, 400],
            "seconds": [0.0, 10.0, 20.0, 30.0],
            "zone": ["spawn", "ramp", "ramp", "b_site"],
        }
    )
    e = timings.zone_entries(zs).sort("seconds")
    assert e.select("zone", "seconds").rows() == [("spawn", 0.0), ("ramp", 10.0), ("b_site", 30.0)]
    s = habits.setup_positions(zs, 20, ["side"])
    assert s.row(0, named=True)["zone"] == "ramp" and s.row(0, named=True)["share"] == 1.0
    shares = habits.zone_time_shares(zs, ["side"])
    assert shares.filter(pl.col("zone") == "ramp")["share"][0] == 0.5


def test_tendency_labels():
    cfg = Tendencies(entry_from=0.25, support_below=0.12)
    assert habits.tendency(8, 30, cfg)["label"] == "entry"
    assert habits.tendency(2, 30, cfg)["label"] == "support"
    assert habits.tendency(5, 30, cfg)["label"] == "mixed"


def test_glossary_defines_every_reported_metric():
    g = glossary()
    for key in (
        "kills",
        "deaths",
        "assists",
        "adr",
        "kast_pct",
        "headshot_pct",
        "sm_rating",
        "opening_duel",
        "trade_kill",
        "clutch",
        "utility_damage",
        "time_to_death_s",
        "round_win_pct",
    ):
        assert key in g["metrics"], key
    for key in ("pistol", "bonus", "full_eco", "semi_eco", "force", "half_buy", "full_buy", "mixed_buy", "simple"):
        assert key in g["buy_types"], key
    assert "confidence" in g["general"] and "reach_zone" in g["timings"]
    assert "kast_pct" in lookup("kast")["metrics"]


def test_polygon_within_only_refines_its_places():
    zm = ZoneMap(
        "de_test",
        "2026-01-01",
        places={"Outside": {"zone": "outside"}, "Lobby": {"zone": "lobby"}},
        polygons=[PolygonZone("red", "Outside Red", ((0, 0), (10, 0), (10, 10), (0, 10)), -500, 0, ("Outside",))],
    )
    df = pl.DataFrame(
        {"X": [5.0, 5.0], "Y": [5.0, 5.0], "Z": [-400.0, -400.0], "last_place_name": ["Outside", "Lobby"]}
    )
    assert zm.assign(df)["zone"].to_list() == ["red", "lobby"]


def test_nuke_owner_callouts_are_in_the_zone_file():
    import pytest

    zm = load_zone_map(ROOT / "mapdata", "de_nuke")
    if not zm.polygons:
        pytest.skip("the public copy ships no drawn zones: each user draws their own")
    names = {p.name for p in zm.polygons}
    assert {"Zywoo", "Blue", "Elige", "Top Mini", "Garage", "Secret", "Outside Red"} <= names
    assert zm.places["Roof"]["name"] == "T Roof"
    # A spot on top of the Mini structure (the game says "Silo" there) is Top Mini; inside at ground level is Mini.
    df = pl.DataFrame(
        {"X": [700.0, 700.0], "Y": [-1650.0, -1650.0], "Z": [-230.0, -416.0], "last_place_name": ["Silo", "Mini"]}
    )
    assert zm.assign(df)["zone"].to_list() == ["top_mini", "mini"]


def test_round_clock_to_tick():
    import pytest

    from stratmax.services.analysis import AnalysisError
    from stratmax.services.replay import resolve_moment

    info = {
        "tick_rate": 64.0,
        "round_seconds": 115.2,
        "round": {
            "round_num": 3,
            "start_tick": 15013,
            "freeze_end_tick": 16293,
            "end_tick": 22180,
            "official_end_tick": 22628,
        },
    }
    assert resolve_moment(info, 6.0, None) == 16293 + 384
    tick = resolve_moment(info, None, "1:49")  # the game shows 1:49 while 109.0-109.99 s are left
    left = 115.2 - (tick - 16293) / 64
    assert 109.0 <= left < 110.0
    with pytest.raises(AnalysisError):
        resolve_moment(info, 500, None)
    with pytest.raises(AnalysisError):
        resolve_moment(info, None, "one forty")


def test_utility_usage_names_throw_position_clearly():
    throws = pl.DataFrame(
        {"type": ["smoke", "smoke", "he"], "seconds": [10.0, 12.0, 5.0], "zone": ["ramp", "ramp", "lobby"]}
    )
    out = habits.utility_usage(throws, 2, [])
    assert "thrown_from_zones" in out.columns and "top_zones" not in out.columns
    assert "STOOD" in glossary()["habits"]["utility_usage"]


def test_first_throws_are_not_the_median_of_all_throws():
    """Two rounds, one player throwing flashes early and late (D-097)."""
    th = Thresholds(insufficient_below=1, low_below=5, medium_below=10)
    throws = pl.DataFrame(
        {
            "match_id": ["m"] * 6,
            "round_num": [1, 1, 1, 2, 2, 3],
            "steamid": [1, 2, 2, 1, 2, 1],
            "type": ["flashbang", "flashbang", "flashbang", "flashbang", "smoke", "flashbang"],
            "tick": [1100, 1300, 1900, 1400, 1200, 2500],  # the last one after the round ended
        },
        schema_overrides={"steamid": pl.UInt64},
    ).with_columns(freeze_end_tick=1000, end_tick=2000, seconds=(pl.col("tick") - 1000) / 100)
    team = timings.first_throws(throws, [])
    assert sorted(team.select("round_num", "type", "seconds", "thrown").rows()) == [
        (1, "flashbang", 1.0, 3),
        (2, "flashbang", 4.0, 1),
        (2, "smoke", 2.0, 1),
    ]
    rows = {r["type"]: r for r in timings.summarize_first_throws(team, 4, th)}
    flash = rows["flashbang"]
    assert flash["median"] == 2.5 and flash["n"] == 2 and flash["rounds"] == 4
    assert flash["thrown_in_share"] == 0.5 and flash["throws_per_round"] == 1.0
    assert timings.summarize_first_throws(team.clear(), 4, th) == []
    mine = timings.first_throws(throws.filter(pl.col("steamid") == 2), ["steamid"])
    assert mine.filter(pl.col("type") == "flashbang")["seconds"].to_list() == [3.0]


def test_flash_before_contact_counts_rounds_without_a_flash():
    th = Thresholds(insufficient_below=1, low_below=5, medium_below=10)
    first = pl.DataFrame(
        {
            "match_id": ["m"] * 4,
            "round_num": [1, 2, 3, 5],
            "type": ["flashbang", "flashbang", "smoke", "flashbang"],
            "seconds": [5.0, 12.0, 1.0, 1.0],
        }
    )
    contacts = pl.DataFrame(  # round 2: flash after contact, 3: only a smoke, 4: no flash, 5: no contact, 6: none
        {"match_id": ["m"] * 5, "round_num": [1, 2, 3, 4, 5], "first_contact_s": [10.0, 10.0, 10.0, 8.0, None]}
    )
    got = timings.flash_before_contact(first, contacts, [], th)
    assert got == {"rounds_with_contact": 4, "flash_first": 1, "share": 0.25, "confidence": "low"}
    assert timings.flash_before_contact(first, contacts.clear(), [], th)["share"] is None
