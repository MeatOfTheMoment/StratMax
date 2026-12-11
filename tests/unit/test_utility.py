"""Phase 14 (D-143): utility finder, the pure parts (throw paths, grouping repeated throws, group summaries)."""

from __future__ import annotations

import polars as pl
import pytest

from stratmax.analytics import utility as U


def traj(rows):
    """(entity, round, tick, type, x, y) trajectory rows of one match."""
    return pl.DataFrame(
        [
            {
                "match_id": "m",
                "round_num": r,
                "tick": t,
                "start_tick": 100 * e,
                "entity_id": e,
                "entity_serial": 1,
                "thrower_steamid": 7,
                "thrower_side": "terrorist",
                "type": ty,
                "x": float(x),
                "y": float(y),
                "z": 0.0,
            }
            for e, r, t, ty, x, y in rows
        ]
    )


def test_norm_types():
    assert U.norm_types(None) == ["smoke", "molotov", "flashbang", "he"]
    assert U.norm_types("flash, incendiary,smoke,flash") == ["flashbang", "molotov", "smoke"]
    with pytest.raises(ValueError):
        U.norm_types("decoy")


def test_throw_paths_first_and_last_point_and_no_decoys():
    g = traj(
        [
            (1, 1, 100, "smoke", 0, 0),
            (1, 1, 110, "smoke", 50, 50),
            (1, 1, 130, "smoke", 500, 400),
            (2, 1, 200, "decoy", 0, 0),
        ]
    )
    p = U.throw_paths(g)
    assert p.height == 1
    r = p.row(0, named=True)
    assert (r["x0"], r["y0"], r["x1"], r["y1"]) == (0.0, 0.0, 500.0, 400.0)
    assert r["tick"] == 100 and r["land_tick"] == 130 and r["type"] == "smoke"


def throws(rows):
    """(round, type, x0, y0, x1, y1, won)"""
    return pl.DataFrame(
        [
            {
                "match_id": "m",
                "round_num": r,
                "tick": 10 * i,
                "type": ty,
                "x0": float(a),
                "y0": float(b),
                "z0": 0.0,
                "x1": float(c),
                "y1": float(d),
                "z1": 0.0,
                "won": w,
                "secs": 5.0 + i,
                "thrower": "p",
            }
            for i, (r, ty, a, b, c, d, w) in enumerate(rows)
        ]
    )


def test_group_throws_needs_both_ends_close_and_same_type():
    t = throws(
        [
            (1, "smoke", 0, 0, 1000, 1000, True),
            (2, "smoke", 30, 20, 1040, 990, False),  # same throw
            (3, "smoke", 30, 20, 1600, 990, True),  # same spot, other landing
            (4, "molotov", 0, 0, 1000, 1000, True),  # other type
            (5, "smoke", 10, 10, 1010, 1010, True),  # same throw again
        ]
    )
    g = U.group_throws(t, 120, 150)
    groups = g["group"].to_list()
    assert groups[0] == groups[1] == groups[4] == 0  # the biggest group is number 0
    assert len({groups[2], groups[3], groups[0]}) == 3


def test_group_summary_counts_a_round_once():
    t = throws(
        [
            (1, "flashbang", 0, 0, 100, 100, True),
            (1, "flashbang", 0, 0, 100, 100, True),  # two flashes in the same round
            (2, "flashbang", 0, 0, 100, 100, False),
        ]
    )
    s = U.group_summary(U.group_throws(t, 120, 150), lambda n: "low")
    assert s[0]["count"] == 3 and s[0]["rounds"] == 2 and s[0]["won"] == 1 and s[0]["win_pct"] == 50.0
    assert s[0]["throwers"] == [{"name": "p", "count": 3}]


def test_empty_inputs():
    assert U.throw_paths(pl.DataFrame()).height == 0
    assert U.group_summary(pl.DataFrame(), lambda n: "x") == []
