"""D-152: FACEIT's removals after the last round are not deaths; every other death still counts."""

from __future__ import annotations

import polars as pl

from stratmax.analytics.stats import mark_match_end_deaths, without_server_slays


def _kills(match: bool) -> pl.DataFrame:
    df = pl.DataFrame(
        {
            "round_num": [29, 30, 30, 30, 30, 30],
            "tick": [100, 150, 210, 260, 300, 900],
            "attacker_steamid": [1, 2, 3, None, 4, 5],
            "victim_steamid": [2, 2, 6, 7, 4, 5],
            "weapon": ["ak47", "world", "ak47", "world", "world", "world"],
            "server_slay": [False, False, False, False, False, True],
        },
        schema_overrides={"attacker_steamid": pl.UInt64, "victim_steamid": pl.UInt64},
    )
    return df.with_columns(match_id=pl.lit("m1")) if match else df


def _rounds(match: bool) -> pl.DataFrame:
    df = pl.DataFrame({"round_num": [29, 30], "end_tick": [120, 220]})
    return df.with_columns(match_id=pl.lit("m1")) if match else df


def test_world_deaths_after_the_last_round_are_left_out():
    for match in (True, False):  # stored matches (match_id) and one demo at import
        out = mark_match_end_deaths(_kills(match), _rounds(match))
        # a fall in round 30 (150), a gun kill after the end (210, an exit frag) stay; world deaths after the
        # last round's end (260 with no attacker, 300 by themselves) are removals; 900 was already one
        assert out["server_slay"].to_list() == [False, False, False, True, True, True]
        assert without_server_slays(out)["tick"].to_list() == [100, 150, 210]
        assert out.height == 6 and out.columns == _kills(match).columns  # rows kept for the replay


def test_other_matches_use_their_own_last_round():
    k = pl.concat([_kills(True), _kills(True).with_columns(match_id=pl.lit("m2"))])
    r = pl.concat(
        [_rounds(True), _rounds(True).with_columns(match_id=pl.lit("m2"), end_tick=pl.lit(1000, dtype=pl.Int64))]
    )
    out = mark_match_end_deaths(k, r)
    assert out.filter(pl.col("match_id") == "m2")["server_slay"].to_list() == [False] * 5 + [True]


def test_without_a_server_slay_column_or_rounds():
    k = _kills(True).drop("server_slay")
    assert mark_match_end_deaths(k, _rounds(True))["server_slay"].sum() == 3  # 260, 300 and 900
    assert mark_match_end_deaths(k, pl.DataFrame()).equals(k)
