"""Player statistics on a tiny hand-built match: 2 rounds, 2v2 (players 1, 2 = CT team A; 3, 4 = T team B)."""

from __future__ import annotations

import polars as pl
import pytest

from stratmax.analytics.stats import aggregate, capped_damage, clutches, player_round_facts
from stratmax.ingest.normalize import mark_server_slays
from stratmax.settings.analysis import Rating

M = "m_test"
RATING = Rating(
    kast=0.0073,
    kpr=0.3591,
    dpr=-0.5329,
    impact=0.2372,
    adr=0.0032,
    const=0.1587,
    impact_kpr=2.13,
    impact_apr=0.42,
    impact_const=-0.41,
)
SIDE = {1: "counter-terrorist", 2: "counter-terrorist", 3: "terrorist", 4: "terrorist", None: None}


def player_rounds():
    rows = [(M, r, s, "CT" if s < 3 else "T", "A" if s < 3 else "B") for r in (1, 2) for s in (1, 2, 3, 4)]
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int32,
            "steamid": pl.UInt64,
            "side": pl.String,
            "team_key": pl.String,
        },
        orient="row",
    )


def rounds():
    return pl.DataFrame(
        {
            "match_id": [M, M],
            "round_num": [1, 2],
            "winner_team_key": ["A", "B"],
            "freeze_end_tick": [100, 2100],
            "end_tick": [1000, 3000],
        },
        schema_overrides={"round_num": pl.Int32},
    )


def kills(rows):
    """rows: (round, tick, attacker, victim, headshot, is_trade, victim_traded, assister, assist_flash, weapon)"""
    out = []
    for rn, tick, a, v, hs, tr, vt, asst, af, w in rows:
        out.append(
            {
                "match_id": M,
                "round_num": rn,
                "tick": tick,
                "attacker_steamid": a,
                "attacker_side": SIDE[a],
                "victim_steamid": v,
                "victim_side": SIDE[v],
                "headshot": hs,
                "is_trade": tr,
                "victim_traded": vt,
                "assister_steamid": asst,
                "assister_side": SIDE[asst],
                "assist_flash": af,
                "weapon": w,
            }
        )
    return pl.DataFrame(
        out,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int32,
            "tick": pl.Int32,
            "attacker_steamid": pl.UInt64,
            "attacker_side": pl.String,
            "victim_steamid": pl.UInt64,
            "victim_side": pl.String,
            "headshot": pl.Boolean,
            "is_trade": pl.Boolean,
            "victim_traded": pl.Boolean,
            "assister_steamid": pl.UInt64,
            "assister_side": pl.String,
            "assist_flash": pl.Boolean,
            "weapon": pl.String,
        },
    )


def damages(rows):
    """rows: (round, tick, attacker, victim, dmg, health_post, weapon)"""
    return pl.DataFrame(
        [
            {
                "match_id": M,
                "round_num": rn,
                "tick": t,
                "attacker_steamid": a,
                "attacker_side": SIDE[a],
                "victim_steamid": v,
                "victim_side": SIDE[v],
                "dmg_health": d,
                "health_post": hp,
                "weapon": w,
            }
            for rn, t, a, v, d, hp, w in rows
        ],
        schema={
            "match_id": pl.String,
            "round_num": pl.Int32,
            "tick": pl.Int32,
            "attacker_steamid": pl.UInt64,
            "attacker_side": pl.String,
            "victim_steamid": pl.UInt64,
            "victim_side": pl.String,
            "dmg_health": pl.Int32,
            "health_post": pl.Int32,
            "weapon": pl.String,
        },
    )


def blinds(rows):
    """rows: (round, tick, flasher, victim, duration_s)"""
    return pl.DataFrame(
        [
            {
                "match_id": M,
                "round_num": rn,
                "tick": t,
                "attacker_steamid": a,
                "attacker_side": SIDE[a],
                "victim_steamid": v,
                "victim_side": SIDE[v],
                "duration": d,
            }
            for rn, t, a, v, d in rows
        ],
        schema={
            "match_id": pl.String,
            "round_num": pl.Int32,
            "tick": pl.Int32,
            "attacker_steamid": pl.UInt64,
            "attacker_side": pl.String,
            "victim_steamid": pl.UInt64,
            "victim_side": pl.String,
            "duration": pl.Float64,
        },
    )


THROWS = pl.DataFrame(
    {
        "match_id": [M],
        "round_num": [1],
        "tick": [150],
        "thrower_steamid": [2],
        "thrower_side": ["counter-terrorist"],
        "type": ["flashbang"],
    },
    schema_overrides={"round_num": pl.Int32, "thrower_steamid": pl.UInt64},
)
TICKS = pl.DataFrame({"match_id": [M], "tick_rate": [64.0]})


@pytest.fixture
def facts():
    k = kills(
        [
            # round 1: 1 kills 3 (headshot, 2 flashed 3 just before); 4 kills 1; 2 trades 4 -> 2 is last CT alive? no:
            (1, 200, 1, 3, True, False, False, None, None, "ak47"),
            (1, 300, 4, 1, False, False, True, None, None, "ak47"),
            (1, 330, 2, 4, False, True, False, None, None, "m4a1"),
            # round 2: 3 kills 1, 3 kills 2 (T wins); a kill after the round end does not count for clutches
            (2, 2200, 3, 1, False, False, False, 4, False, "ak47"),
            (2, 2300, 3, 2, True, False, False, None, None, "ak47"),
            (2, 3100, 3, 4, False, False, False, None, None, "ak47"),  # team kill after the round: not a kill
        ]
    )
    d = damages(
        [
            (1, 190, 1, 3, 40, 60, "ak47"),
            (1, 200, 1, 3, 120, 0, "ak47"),  # second hit capped at 60
            (1, 290, 4, 1, 100, 0, "ak47"),
            (1, 330, 2, 4, 150, 0, "m4a1"),
            (2, 2150, 1, 3, 60, 40, "hegrenade"),
            (2, 2200, 3, 1, 100, 0, "ak47"),
            (2, 2300, 3, 2, 100, 0, "ak47"),
        ]
    )
    b = blinds([(1, 190, 2, 3, 1.0)])  # 2's flash blinds 3 for 64 ticks: active at tick 200
    return player_round_facts(player_rounds(), rounds(), k, d, b, THROWS, TICKS)


def row(facts, sid, rn=None):
    f = facts.filter(pl.col("steamid") == sid)
    if rn is not None:
        f = f.filter(pl.col("round_num") == rn)
    return f.to_dicts()[0] if rn is not None else f


def test_capped_damage():
    d = capped_damage(damages([(1, 1, 1, 3, 40, 60, "x"), (1, 2, 1, 3, 120, 0, "x")]))
    assert d["capped"].to_list() == [40, 60]


def test_kills_deaths_assists_and_flash_assist(facts):
    r1 = row(facts, 1, 1)
    assert (r1["kills"], r1["deaths"], r1["hs_kills"], r1["opening_kill"]) == (1, 1, 1, 1)
    p2 = row(facts, 2, 1)
    assert (p2["assists"], p2["flash_assists"], p2["trade_kills"]) == (1, 1, 1)  # flash still active at the kill
    assert row(facts, 4, 2)["assists"] == 1  # recorded assister
    assert row(facts, 3, 1)["opening_death"] == 1


def test_kast_and_trades(facts):
    assert row(facts, 1, 1)["kast"]  # kill
    assert row(facts, 1, 1)["traded_deaths"] == 1
    assert row(facts, 2, 1)["kast"]  # survived and assisted
    assert not row(facts, 1, 2)["kast"]  # died, no kill/assist, not traded


def test_damage_and_utility(facts):
    assert row(facts, 1, 1)["damage"] == 100
    r2 = row(facts, 1, 2)
    assert r2["damage"] == 60 and r2["utility_damage"] == 60


def test_team_kill_is_not_a_kill(facts):
    assert row(facts, 3, 2)["kills"] == 2


def test_clutch_detection_and_post_round_kills(facts):
    # Round 1: after 4 kills 1, player 2 is the last CT alive vs 1 T -> 1v1, won (A won round 1).
    r = row(facts, 2, 1)
    assert (r["clutch_vs"], r["clutch_won"]) == (1, True)
    # Round 2: after 3 kills 1, player 2 is last CT vs 2 Ts -> 1v2, lost.
    r = row(facts, 2, 2)
    assert (r["clutch_vs"], r["clutch_won"]) == (2, False)
    # The team kill after the round end does not make player 3 a clutcher.
    assert row(facts, 3, 2)["clutch_vs"] is None


def test_clutch_needs_more_than_one_player():
    pr = player_rounds().filter(pl.col("steamid") != 2)
    cl = clutches(pr, kills([(1, 200, 3, 1, False, False, False, None, None, "ak47")]), rounds())
    assert 1 not in cl["steamid"].to_list()  # player 1 was alone all round: not a clutch


def test_aggregate_and_rating(facts):
    agg = aggregate(facts, RATING).filter(pl.col("steamid") == 2).to_dicts()[0]
    assert agg["rounds"] == 2 and agg["kills"] == 1 and agg["deaths"] == 1
    assert agg["kast"] == pytest.approx(50.0)
    assert agg["flashes_thrown"] == 1 and agg["enemies_flashed"] == 1
    assert agg["clutches_played"] == 2 and agg["clutch_1v1_won"] == 1
    kpr, dpr, apr = 0.5, 0.5, 0.5
    impact = 2.13 * kpr + 0.42 * apr - 0.41
    expected = 0.0073 * 50 + 0.3591 * kpr - 0.5329 * dpr + 0.2372 * impact + 0.0032 * agg["adr"] + 0.1587
    assert agg["sm_rating"] == pytest.approx(expected)


def test_server_slays_are_marked_and_not_deaths():
    k = kills(
        [(1, 900, s, s, False, False, False, None, None, "world") for s in (1, 2, 3, 4)]
        + [(2, 2500, 1, 1, False, False, False, None, None, "world")]
    )
    marked = mark_server_slays(k.drop("match_id").with_columns(match_id=pl.lit(M)))
    assert marked.filter(pl.col("round_num") == 1)["server_slay"].all()
    assert not marked.filter(pl.col("round_num") == 2)["server_slay"].any()  # a single fall death stays a death
    f = player_round_facts(player_rounds(), rounds(), marked, damages([]), blinds([]), THROWS, TICKS)
    assert row(f, 1, 1)["deaths"] == 0 and row(f, 1, 2)["deaths"] == 1
