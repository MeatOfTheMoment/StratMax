"""Phase 4b: jumps and jump spots, counter-strafing, time to position, sound, routes, peek style (fixtures)."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from stratmax.analytics import movement as M


def _ticks(rows):
    return pl.DataFrame(
        rows,
        schema=["tick", "steamid", "round_num", "X", "Y", "Z", "velocity_Z", "is_airborne"],
        orient="row",
    )


def test_jumps_are_airborne_with_an_upward_push():
    rows = [(t, 1, 1, 0.0, 0.0, 0.0, 0.0, False) for t in range(0, 5)]
    rows += [(5, 1, 1, 0.0, 0.0, 5.0, 0.0, True), (6, 1, 1, 10.0, 0.0, 30.0, 285.0, True)]
    rows += [(t, 1, 1, 20.0, 0.0, 60.0, 0.0, True) for t in range(7, 20)]
    rows += [(t, 1, 1, 40.0, 0.0, 54.0, 0.0, False) for t in range(20, 25)]  # landed 54 units higher
    rows += [(t, 1, 1, 40.0, 0.0, 54.0 - (t - 25) * 10, -100.0, True) for t in range(25, 30)]  # a fall, not a jump
    rows += [(t, 1, 1, 40.0, 0.0, 0.0, 0.0, False) for t in range(30, 33)]
    j = M.jumps(_ticks(rows))
    assert j.height == 1
    r = j.row(0, named=True)
    assert (r["takeoff_tick"], r["land_tick"], r["gain"]) == (4, 20, 54.0)
    assert r["heading"] == pytest.approx(0.0)


def _jump(tick, x0, gain, heading=0.0, steamid=1, rnd=1, mid="m"):
    rad = np.radians(heading)
    return {
        "match_id": mid,
        "round_num": rnd,
        "steamid": steamid,
        "takeoff_tick": tick,
        "land_tick": tick + 40,
        "x0": x0,
        "y0": 0.0,
        "z0": 0.0,
        "x1": x0 + 60 * np.cos(rad),
        "y1": 60 * np.sin(rad),
        "z1": gain,
        "gain": gain,
        "peak_gain": 56.0,
        "heading": heading,
    }


def test_discover_spots_keeps_places_you_cannot_walk_up():
    climbs = pl.DataFrame(
        [_jump(i * 100, 0.0, 50.0) for i in range(6)] + [_jump(i * 100, 2000.0, 40.0) for i in range(6)]
    )
    # the spot at x=2000 is a slope: walking takes about as long as the jump, so it is dropped
    walk = lambda a, b: None if a[0] < 1000 else 70.0  # noqa: E731
    spots = M.discover_spots(climbs, min_climbs=6, walk=walk)
    assert len(spots) == 1 and spots[0]["takeoff"][0] == 0 and spots[0]["climbs_seen"] == 6
    assert M.discover_spots(climbs, min_climbs=7) == []


def test_judge_attempts_made_missed_retry_and_drops():
    spot = {"id": "j1", "takeoff": [0.0, 0.0, 0.0], "gain": 50.0, "heading": 0.0}
    js = pl.DataFrame(
        [
            _jump(100, 10.0, 2.0),  # miss: back on the ground at about the same height
            _jump(200, 10.0, 49.0),  # retry 100 ticks later (1.6 s) and made it
            _jump(5000, 10.0, -120.0),  # jumped down off the ledge: not an attempt
            _jump(6000, 10.0, 50.0, heading=180.0),  # wrong way: not an attempt
            _jump(7000, 500.0, 0.0),  # somewhere else
        ]
    )
    a = M.judge_attempts(js, [spot], 64.0).sort("takeoff_tick")
    assert a["made"].to_list() == [False, True]
    assert a["retry"].to_list() == [False, True]
    assert a["time_lost_s"].to_list()[1] == pytest.approx(100 / 64)


def test_shot_speeds_against_weapon_max_speed():
    shots = pl.DataFrame(
        {
            "round_num": [1, 1, 1],
            "tick": [10, 11, 12],
            "steamid": [1, 1, 1],
            "weapon": ["weapon_ak47", "weapon_ak47", "weapon_knife"],
        },
        schema_overrides={"steamid": pl.UInt64},
    )
    vel = pl.DataFrame(
        {"tick": [10, 11, 12], "steamid": [1, 1, 1], "velocity_X": [30.0, 150.0, 0.0], "velocity_Y": [40.0, 0.0, 0.0]},
        schema_overrides={"steamid": pl.UInt64},
    )
    s = M.shot_speeds(shots, vel, {"ak47": 215.0}, 0.34)
    assert s.height == 2  # knife is not a gun shot
    assert s["speed"].to_list() == [50.0, 150.0] and s["accurate"].to_list() == [True, False]


def _zs(rows):
    return pl.DataFrame(
        rows, schema=["match_id", "round_num", "steamid", "side", "tick", "seconds", "zone"], orient="row"
    )


def test_usual_zone_and_time_to_position():
    rows = []
    for rnd, reach in ((1, 10.0), (2, 12.0), (3, 30.0), (4, None)):
        for sec in (0.0, 5.0, 10.0, 12.0, 20.0, 30.0):
            zone = "a" if reach is not None and sec >= reach else "spawn"
            rows.append(("m", rnd, 1, "CT", int(sec * 64), sec, zone))
    zs = _zs(rows)
    u = M.usual_zones(zs, 20.0)
    assert u["usual_zone"].to_list() == ["a"] and u["of_rounds"].to_list() == [4]
    t = M.time_to_position(zs, u, 5.0).sort("round_num")
    assert t["reach_s"].to_list() == [10.0, 12.0, 30.0, None]
    assert t["late"].to_list() == [False, False, True, None]  # own median 12 s + 5 s margin


def test_loud_moments_near_enemies():
    rows = []
    for i, sec in enumerate([0.0, 0.25, 0.5, 3.0]):
        rows.append(("m", 1, 1, "A", i, sec, 0.0, 0.0, 0.0, 200.0))  # running
        rows.append(("m", 1, 9, "B", i, sec, 500.0 if sec < 3 else 5000.0, 0.0, 0.0, 0.0))  # enemy close, then far
    zs = pl.DataFrame(
        rows,
        schema=["match_id", "round_num", "steamid", "team_key", "tick", "seconds", "X", "Y", "Z", "speed"],
        orient="row",
    )
    hurt = pl.DataFrame({"match_id": ["m"], "round_num": [1], "steamid": [1], "seconds": [2.0]})
    out = M.loud_moments(zs, hurt, 150.0, 1100.0, 5.0).filter(pl.col("steamid") == 1).row(0, named=True)
    assert out["loud_moments"] == 1 and out["found_after"] == 1


def test_nav_length_is_pulled_straight():
    cents = {1: (100.0, 50.0, 0.0), 2: (200.0, -50.0, 0.0), 3: (300.0, 50.0, 0.0)}
    zigzag = M.nav_length(cents, [1, 2, 3], (0.0, 0.0, 0.0), (400.0, 0.0, 0.0))
    straight = M.nav_length(cents, [1, 2, 3], (0.0, 0.0, 0.0), (400.0, 0.0, 0.0), clear=lambda a, b: True)
    assert straight == pytest.approx(400.0) and zigzag > straight
    assert M.nav_length(cents, []) is None


def test_peek_style():
    assert M.peek_style(None, 0) is None
    assert M.peek_style(20, 0) == "holding"
    assert M.peek_style(200, 0) == "wide_swing"
    assert M.peek_style(90, 0) == "peek"
    assert M.peek_style(90, 3) == "jiggle"


def test_edit_jump_spot_by_number_keeps_header(tmp_path):
    from stratmax.maps.jumps import edit_jump_spot, load_jump_spots, write_jump_spots
    from stratmax.settings.loader import ConfigError

    spots = [
        {"takeoff": [0, 0, 0], "landing": [60, 0, 50], "gain": 50, "heading": 0, "climbs_seen": 8},
        {"takeoff": [500, 0, 0], "landing": [560, 0, 200], "gain": 200, "heading": 0, "climbs_seen": 9},
    ]
    path = write_jump_spots(tmp_path, "de_test", spots, 6)
    res = edit_jump_spot(tmp_path, "de_test", "1", name="Hut roof boost", purpose="get on the roof")
    assert res["action"] == "updated" and res["name"] == "Hut roof boost"
    edit_jump_spot(tmp_path, "de_test", "j2", kind="ladder")
    loaded, _v = load_jump_spots(tmp_path, "de_test")
    assert [s["name"] for s in loaded] == ["Hut roof boost", "Jump spot 2"]
    assert loaded[0]["purpose"] == "get on the roof" and loaded[1]["kind"] == "ladder"
    assert path.read_text(encoding="utf-8").startswith("# Jump spots on de_test")  # comments kept
    edit_jump_spot(tmp_path, "de_test", "hut roof boost", delete=True)  # by name
    assert [s["id"] for s in load_jump_spots(tmp_path, "de_test")[0]] == ["j2"]
    with pytest.raises(ConfigError, match="no jump spot"):
        edit_jump_spot(tmp_path, "de_test", "7", name="x")
    with pytest.raises(ConfigError, match="1 to 60"):
        edit_jump_spot(tmp_path, "de_test", "2", name="   ")


def test_jump_picture_draws_numbered_spots(tmp_path):
    from stratmax.maps.picture import jump_picture

    spots = [
        {"id": "j1", "name": "A", "takeoff": [600.0, -900.0, -416.0], "landing": [660.0, -900.0, -360.0], "gain": 56},
        {"id": "j2", "name": "B", "takeoff": [700.0, -1000.0, -760.0], "landing": [740.0, -1000.0, -710.0], "gain": 50},
    ]
    try:
        res = jump_picture("de_nuke", spots, tmp_path / "jumps.png")
    except FileNotFoundError, KeyError:
        pytest.skip("awpy radar images not installed")
    assert (tmp_path / "jumps.png").stat().st_size > 10_000 and res["spots"] == 2
