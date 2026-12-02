"""Phase 4a: duel detection, sides and context on small fixtures (line of sight is faked)."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from stratmax.analytics import duels as D

RATE = 64.0


def _dmg(rows):
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int64,
            "tick": pl.Int64,
            "attacker_steamid": pl.UInt64,
            "victim_steamid": pl.UInt64,
            "attacker_side": pl.String,
            "victim_side": pl.String,
            "weapon": pl.String,
            "dmg_health": pl.Int64,
        },
        orient="row",
    )


def _kills(rows):
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int64,
            "tick": pl.Int64,
            "attacker_steamid": pl.UInt64,
            "victim_steamid": pl.UInt64,
        },
        orient="row",
    )


def test_duels_split_by_gap_and_end_with_kills():
    dmg = _dmg(
        [
            ("m", 1, 100, 1, 9, "CT", "T", "ak47", 27),  # duel A: 1 hits 9, 9 hits back, 1 kills 9
            ("m", 1, 110, 9, 1, "T", "CT", "glock", 10),
            ("m", 1, 150, 1, 9, "CT", "T", "ak47", 73),
            ("m", 1, 2000, 2, 8, "CT", "T", "awp", 80),  # duel B: one hit, no kill -> disengaged
            ("m", 1, 2010, 2, 8, "CT", "T", "hegrenade", 20),  # utility never makes a duel
            ("m", 1, 3000, 3, 7, "CT", "T", "m4a1", 30),  # duel C, then 7 dies to someone else
            ("m", 1, 3000 + 64 * 4, 3, 7, "CT", "T", "m4a1", 30),  # more than 3 s later: a new duel
        ]
    )
    kills = _kills([("m", 1, 150, 1, 9), ("m", 1, 3010, 4, 7)])
    d = D.build_duels(dmg, kills, RATE)
    assert d.height == 4
    by_start = {r["start_tick"]: r for r in d.to_dicts()}
    assert by_start[100]["outcome"] == "kill" and by_start[100]["winner"] == 1 and by_start[100]["p1"] == 1
    assert by_start[2000]["outcome"] == "disengaged"
    assert by_start[3000]["outcome"] == "other"  # 7 was killed by 4 during the duel
    s = D.sides(d)
    a = s.filter((pl.col("start_tick") == 100) & (pl.col("steamid") == 1)).row(0, named=True)
    b = s.filter((pl.col("start_tick") == 100) & (pl.col("steamid") == 9)).row(0, named=True)
    assert (a["result"], b["result"]) == ("won", "lost")
    assert (a["dmg_dealt"], a["dmg_taken"], a["hit_first"], b["hit_first"]) == (100, 10, True, False)
    assert a["weapon"] == "ak47" and b["weapon"] == "glock"


def test_view_angle():
    src = np.array([0.0, 0.0, 0.0])
    assert D.view_angle(0.0, 0.0, src, np.array([100.0, 0.0, 0.0])) == pytest.approx(0.0, abs=1e-6)
    assert D.view_angle(0.0, 90.0, src, np.array([100.0, 0.0, 0.0])) == pytest.approx(90.0)
    assert D.view_angle(-45.0, 0.0, src, np.array([100.0, 0.0, 100.0])) == pytest.approx(0.0, abs=1e-6)  # up


def test_segment_hits_spheres():
    a, b = np.array([0.0, 0.0, 0.0]), np.array([1000.0, 0.0, 0.0])
    assert D.segment_hits_spheres(a, b, np.array([[500.0, 100.0, 0.0]]), 144.0)
    assert not D.segment_hits_spheres(a, b, np.array([[500.0, 300.0, 0.0]]), 144.0)
    assert not D.segment_hits_spheres(a, b, np.array([[1500.0, 0.0, 0.0]]), 144.0)


def test_context_fields():
    dmg = _dmg([("m", 1, 1000, 1, 9, "CT", "T", "ak47", 100)])
    sd = D.sides(D.build_duels(dmg, _kills([("m", 1, 1000, 1, 9)]), RATE))
    rows = []
    for tick in range(1000 - 140, 1010):
        # 1 at the origin looking along +x at 9 (1000 units away); teammate 2 nearby; teammate 3 far away
        rows.append((tick, 1, 0.0, 0.0, 0.0, 0.0, 0.0, 80, 100, 200.0, 0.0, False, True, "Mid", "AK-47"))
        rows.append((tick, 9, 1000.0, 0.0, 0.0, 0.0, 180.0, 100, 0, 0.0, 0.0, False, True, "Mid", "Glock-18"))
        rows.append((tick, 2, 0.0, 300.0, 0.0, 0.0, 0.0, 100, 100, 0.0, 0.0, False, True, "Mid", "M4A4"))
        rows.append((tick, 3, 0.0, 5000.0, 0.0, 0.0, 0.0, 100, 100, 0.0, 0.0, False, True, "Mid", "M4A4"))
    ticks = pl.DataFrame(rows, schema=list(D.TICK_COLS), orient="row")
    teams = pl.DataFrame(
        {"round_num": [1, 1, 1, 1], "steamid": [1, 2, 3, 9], "team_key": ["A", "A", "A", "B"]},
        schema_overrides={"steamid": pl.UInt64},
    )
    shots = pl.DataFrame({"steamid": [1], "tick": [990]}, schema_overrides={"steamid": pl.UInt64})
    blinds = pl.DataFrame(
        {"tick": [950], "duration": [2.0], "attacker_steamid": [2], "victim_steamid": [9]},
        schema_overrides={"attacker_steamid": pl.UInt64, "victim_steamid": pl.UInt64},
    )
    empty = pl.DataFrame(
        schema={"start_tick": pl.Int64, "end_tick": pl.Int64, "x": pl.Float64, "y": pl.Float64, "z": pl.Float64}
    )

    def everything_visible(starts, ends):
        return np.ones(len(ends), dtype=bool)

    out = D.context(sd, ticks, teams, shots, blinds, empty, empty, everything_visible, RATE)
    me = out.filter(pl.col("steamid") == 1).row(0, named=True)
    assert me["health"] == 80 and me["distance"] == pytest.approx(1000.0)
    assert me["exposed_to"] == 1 and me["trade_support"] == 1  # teammate 2 is in range, 3 is not
    assert me["alone"] is False and me["opponent_blinded_by_team"] is True and me["blinded"] is False
    assert me["speed_at_first_shot"] == pytest.approx(200.0)
    assert me["crosshair_angle"] == pytest.approx(0.9, abs=0.5)  # looking at the eyes, measured to the chest
    assert me["seen_seconds_before_hit"] == pytest.approx(2.0, abs=0.1)
    assert me["weapon_held"] == "AK-47" and me["place"] == "Mid"
    blocked = D.context(sd, ticks, teams, shots, blinds, empty, empty, lambda s, e: np.zeros(len(e), bool), RATE)
    assert blocked.filter(pl.col("steamid") == 1)["exposed_to"][0] == 0
    no_geometry = D.context(sd, ticks, teams, shots, blinds, empty, empty, None, RATE)
    assert "exposed_to" not in no_geometry.columns  # left out, not guessed
