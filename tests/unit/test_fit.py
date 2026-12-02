"""Phase 7b: the pure parts of the fit report (role labels, overlap, open spots, level mix, trial plan)."""

from __future__ import annotations

import polars as pl
import pytest

from stratmax.analytics import fit as F
from stratmax.settings.analysis import Fit

CFG = Fit()
ME, A, B, C = 1, 2, 3, 4


def _facts(rows):
    """(round, steamid, side, opening kill, opening death, trade kills, map)"""
    return pl.DataFrame(
        rows,
        schema={
            "round_num": pl.Int32,
            "steamid": pl.UInt64,
            "side": pl.String,
            "opening_kill": pl.Int64,
            "opening_death": pl.Int64,
            "trade_kills": pl.Int64,
            "map_name": pl.String,
        },
        orient="row",
    ).with_columns(match_id=pl.lit("m"), flash_assists=0)


def _per_round(col, values, dtype):
    return pl.DataFrame(
        {"match_id": ["m"] * len(values), "round_num": list(range(1, len(values) + 1)), "steamid": [ME] * len(values)}
        | {col: values},
        schema_overrides={"round_num": pl.Int32, "steamid": pl.UInt64, col: dtype},
    )


def test_role_evidence_judges_setup_areas_per_map():
    facts = _facts([(r, ME, "CT", int(r == 1), 0, 0, "de_nuke" if r <= 4 else "de_mirage") for r in range(1, 9)])
    area = _per_round("area", ["A"] * 4 + ["B"] * 4, pl.String)  # always A on Nuke, always B on Mirage
    prim = _per_round("primary", ["awp", "awp", "ak47", None, "ak47", "ak47", "ak47", "ak47"], pl.String)
    [e] = F.role_evidence(facts, prim, pl.DataFrame(), area, _per_round("thrown", [1] * 8, pl.Int64))
    assert e["rounds"] == 8 and e["opening_share"] == 0.125 and e["awp_share"] == 0.25 and e["flashes_per_round"] == 1
    assert e["top_area_share"] == 1.0 and e["alone_share"] is None
    got = {x["role"] for x in F.role_labels(e, CFG, 8)}
    assert got == {"support", "awp", "anchor"}
    assert F.role_labels(e, CFG, 9) == []  # too few rounds: no label at all


@pytest.mark.parametrize(
    ("side", "change", "role"),
    [
        ("T", {"opening_share": 0.3}, "entry"),
        ("T", {"trade_kills_per_round": 0.2}, "second"),
        ("T", {"alone_share": 0.6}, "lurker"),
        ("CT", {"top_area_share": 0.3}, "rotator"),
    ],
)
def test_role_labels(side, change, role):
    e = {
        "rounds": 50,
        "side": side,
        "opening_share": 0.2,
        "trade_kills_per_round": 0.1,
        "flashes_per_round": 0.3,
        "awp_share": 0.0,
        "alone_share": 0.2,
        "top_area": "A on de_nuke",
        "top_area_share": 0.5,
        "setup_rounds": 50,
    }
    assert F.role_labels(e, CFG, 20) == []
    assert [x["role"] for x in F.role_labels({**e, **change}, CFG, 20)] == [role]
    if role in ("lurker", "rotator"):  # only on their own side
        other = {"T": "CT", "CT": "T"}[side]
        assert F.role_labels({**e, **change, "side": other}, CFG, 20) == []


def test_overlap_and_open_zones():
    rows = [(ME, z) for z in ["ramp"] * 6 + ["hut"] * 4] + [(A, z) for z in ["ramp"] * 5 + ["heaven"] * 5]
    setups = pl.DataFrame(
        {
            "match_id": ["m"] * 20,
            "round_num": [*range(10), *range(10)],
            "steamid": [s for s, _ in rows],
            "map_name": ["de_nuke"] * 20,
            "side": ["CT"] * 20,
            "zone": [z for _, z in rows],
        },
        schema_overrides={"steamid": pl.UInt64},
    )
    sh = F.position_shares(setups)
    o = F.overlap(sh, ME, A, "de_nuke", "CT")
    assert o == {"overlap": 0.5, "n": 10, "n_other": 10, "shared_zones": ["ramp"]}
    assert F.overlap(sh, ME, B, "de_nuke", "CT") is None and F.overlap(sh, ME, A, "de_nuke", "T") is None
    assert F.open_zones(sh, ME, [A], "de_nuke", "CT", 0.2, 0.1) == [{"zone": "hut", "share": 0.4, "rounds": 4}]


def test_alone_share_ignores_dead_teammates_and_opponents():
    pos = pl.DataFrame(
        {
            "match_id": ["m"] * 8,
            "round_num": [1] * 8,
            "tick": [100, 100, 100, 200, 200, 200, 300, 300],
            "steamid": [ME, A, C, ME, A, C, ME, A],
            "x": [0.0, 500.0, 10.0, 0.0, 2000.0, 10.0, 0.0, 100.0],
            "y": [0.0] * 8,
            "z": [0.0] * 8,
            "health": [100, 100, 100, 100, 100, 100, 100, 0],  # at tick 300 the teammate is dead: not counted
        },
        schema_overrides={"round_num": pl.Int32, "steamid": pl.UInt64},
    )
    pr = pl.DataFrame(
        {"match_id": ["m"] * 3, "round_num": [1] * 3, "steamid": [ME, A, C], "team_key": ["A", "A", "B"]},
        schema_overrides={"round_num": pl.Int32, "steamid": pl.UInt64},
    )
    rounds = pl.DataFrame(
        {"match_id": ["m"], "round_num": [1], "freeze_end_tick": [50], "end_tick": [1000]},
        schema_overrides={"round_num": pl.Int32},
    )
    got = {s: v for _, _, s, v in F.alone_shares(pos, pr, rounds, 800).rows()}
    assert got[ME] == 0.5 and C not in got


def test_level_mix_keeps_levels_apart():
    ms = [
        {"context": "with_us", "match_type": "official", "rounds": 24},
        {"context": "against_us", "match_type": "scrim", "rounds": 20},
        {"context": "benchmark", "match_type": "official", "rounds": 22, "presets": ["esea-advanced-na"]},
        {"context": "elsewhere", "match_type": "unknown", "rounds": 18},
    ]
    got = {x["level"]: x["rounds"] for x in F.level_mix(ms, "ESEA Main", {"esea-advanced-na": "ESEA Advanced NA"})}
    assert got == {
        "ESEA Main (your team's official matches, assumed level)": 24,
        "unknown level (scrim)": 20,
        "ESEA Advanced NA": 22,
        "unknown level (unknown)": 18,
    }


def test_compare_rows_and_outside_lineup():
    rows = {ME: {"x": 5.0}, A: {"x": 1.0}, B: {"x": 2.0}, C: {"x": None}}
    v = F.compare_rows(rows, ME, [A, B, C, 99], ["x"])["x"]
    assert v == {"player": 5.0, "lineup_low": 1.0, "lineup_median": 1.5, "lineup_high": 2.0, "players_compared": 2}
    assert F.outside_lineup({"x": v}, {"x": "thing"}, "high", 50) == []  # only two players compared
    three = {**v, "players_compared": 3}
    [line] = F.outside_lineup({"x": three}, {"x": "thing"}, "low", 50)
    assert "higher than all 3 others" in line and "n=50" in line
    assert F.outside_lineup({"x": three}, {"x": "thing"}, "insufficient", 5) == []
    assert F.outside_lineup({"x": {**three, "player": 1.5}}, {"x": "thing"}, "high", 50) == []


def test_trial_plan_comes_from_open_questions():
    maps = [{"map": "de_nuke", "rounds": 60}, {"map": "de_mirage", "rounds": 3}]
    conflict = {"map": "de_nuke", "side": "CT", "with": "X", "overlap": 0.7, "n": 30}
    plan = F.trial_plan("anchor", "B anchor", maps, [conflict], {"CT": ["entry"]}, 0, lambda n: n >= 20)
    text = " | ".join(plan)
    assert "don't show them as anchor" in text and "B anchor" in text and "de_mirage (3 rounds seen)" in text
    assert "de_nuke (" not in text and "same places as X" in text and "no rounds together" in text
    many = [{**conflict, "with": f"P{i}", "overlap": 0.5 + i / 100} for i in range(9)]
    busy = F.trial_plan("anchor", "B", maps, many, {}, 0, lambda n: n >= 20)
    assert len(busy) <= 8 and "comms" in busy[-1] and sum("same places" in x for x in busy) == 3
    assert "P8" in " ".join(busy) and "P0" not in " ".join(busy)
    calm = F.trial_plan("entry", None, maps[:1], [], {"T": ["entry"]}, 80, lambda n: n >= 20)
    assert len(calm) == 1 and "comms" in calm[0]


def test_consistency_without_matches():
    empty = pl.DataFrame({"sm_rating": []}, schema={"sm_rating": pl.Float64})
    assert F.consistency(empty) == {"matches": 0}
    got = F.consistency(pl.DataFrame({"sm_rating": [0.8, 1.0, 1.4]}))
    assert got == {"matches": 3, "median": 1.0, "lowest": 0.8, "highest": 1.4, "spread": 0.6}
