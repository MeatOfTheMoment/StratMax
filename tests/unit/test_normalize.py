"""Pure normalization logic on small hand-built frames."""

from __future__ import annotations

import polars as pl
import pytest

from stratmax.ingest import normalize as N
from stratmax.settings.gamedata import PriceTable

AWPY_ROUND_SCHEMA = {
    "round_num": pl.Int32,
    "start_tick": pl.Int32,
    "freeze_end_tick": pl.Int32,
    "end_tick": pl.Int32,
    "official_end_tick": pl.Int32,
    "winner": pl.Int32,
    "winner_side": pl.String,
    "reason": pl.Int32,
    "reason_name": pl.String,
    "is_knife_round": pl.Boolean,
}

PRICES = PriceTable(
    id="test",
    prices={
        "vest": 650,
        "vesthelm": 1000,
        "helmet": 350,
        "defuser": 400,
        "ak47": 2700,
        "m4a1": 2900,
        "m4a1_silencer": 2900,
        "smokegrenade": 300,
        "hegrenade": 300,
        "flashbang": 200,
        "deagle": 700,
    },
    verified={},
    by_defindex={
        7: "ak47",
        16: "m4a1",
        60: "m4a1_silencer",
        50: "vest",
        51: "vesthelm",
        55: "defuser",
        45: "smokegrenade",
        44: "hegrenade",
        43: "flashbang",
        1: "deagle",
        4: "glock",
    },
    slots={"ak47": "primary", "m4a1": "primary", "deagle": "secondary", "glock": "secondary"},
)


def rounds_frame(rows):
    return pl.DataFrame(rows, schema=AWPY_ROUND_SCHEMA, orient="row")


# --- teams -------------------------------------------------------------------------------------------------------


def test_team_assignment_handles_halftime_swap_and_standin():
    rows = []
    a, b = [1, 2, 3, 4, 5], [6, 7, 8, 9, 10]
    for r in (1, 2):
        rows += [(r, s, "CT") for s in a] + [(r, s, "T") for s in b]
    # halftime: sides swap; in round 3 player 5 is replaced by stand-in 11
    rows += [(3, s, "T") for s in [1, 2, 3, 4, 11]] + [(3, s, "CT") for s in b]
    df = pl.DataFrame(rows, schema={"round_num": pl.Int32, "steamid": pl.UInt64, "side": pl.String}, orient="row")
    teams, ct = N.team_assignment(df)
    assert ct == {1: "A", 2: "A", 3: "B"}
    r3 = dict(teams.filter(pl.col("round_num") == 3).select("steamid", "team_key").iter_rows())
    assert r3[11] == "A"  # the stand-in plays for team A
    assert {r3[s] for s in b} == {"B"}


# --- rounds and restores -----------------------------------------------------------------------------------------


def events(rows):
    return pl.DataFrame(
        rows,
        schema={
            "tick": pl.Int32,
            "event": pl.String,
            "winner": pl.String,
            "reason": pl.String,
            "total_rounds_played": pl.Int32,
        },
        orient="row",
    )


def test_reconcile_rounds_handles_backup_restore():
    # Rounds 1-2 played, round 3 played and then voided by a restore to round 3, then round 3 replayed.
    ev = events(
        [
            (20, "round_end", "T", "ct_killed", 1),  # warmup round before the match starts: ignored, not a restore
            (50, "begin_new_match", None, None, None),
            (100, "round_officially_ended", None, None, None),
            (200, "round_freeze_end", None, None, None),
            (1000, "round_end", "CT", "t_killed", 1),
            (1100, "round_officially_ended", None, None, None),
            (1200, "round_freeze_end", None, None, None),
            (2000, "round_end", "T", "bomb_exploded", 2),
            (2100, "round_officially_ended", None, None, None),
            (2200, "round_freeze_end", None, None, None),
            (3000, "round_end", "CT", "bomb_defused", 3),
            (3100, "round_officially_ended", None, None, None),
            (5000, "round_officially_ended", None, None, None),
            (5000, "round_end", None, None, 2),  # restore
            (5300, "round_freeze_end", None, None, None),
            (6000, "round_end", "T", "ct_killed", 3),
            (6100, "round_officially_ended", None, None, None),
        ]
    )
    # awpy only reports the replayed round 3 (it drops rounds before the restore), without a start tick.
    awpy = rounds_frame([(3, None, 5300, 6000, 6100, 2, "terrorist", 9, "terrorists_win", False)])
    rec = N.reconcile_rounds(awpy, ev)
    assert rec.rounds["round_num"].to_list() == [1, 2, 3]
    assert rec.rounds["source"].to_list() == ["events", "events", "awpy+events"]
    assert rec.rounds.filter(pl.col("round_num") == 3)["start_tick"][0] == 5000
    assert rec.rounds.filter(pl.col("round_num") == 2)["reason_name"][0] == "target_bombed"
    assert rec.restores == [{"tick": 5000, "restored_to_round": 3, "voided_rounds": [3]}]


def test_assign_round_drops_ticks_in_voided_time():
    r = rounds_frame(
        [
            (1, 0, 100, 1000, 1100, 3, "counter-terrorist", 8, "ct_win", False),
            (2, 5000, 5300, 6000, 6000, 2, "terrorist", 9, "terrorists_win", False),  # last round: official == end
        ]
    )
    df = pl.DataFrame({"tick": [50, 1050, 1100, 3000, 5500, 6000, 6200]})
    out = N.assign_round(df, r)
    # 1100 is round 1's official end (it belongs to whatever starts there), 3000 is voided time,
    # the last round keeps a short window after its end tick.
    assert dict(out.select("tick", "round_num").iter_rows()) == {50: 1, 1050: 1, 5500: 2, 6000: 2, 6200: 2}


def test_build_rounds_scores_and_halves():
    r = rounds_frame(
        [
            (1, 0, 10, 100, 110, 3, "counter-terrorist", 8, "ct_win", False),
            (2, 110, 120, 200, 210, 2, "terrorist", 9, "terrorists_win", False),
            (3, 210, 220, 300, 310, 3, "counter-terrorist", 8, "ct_win", False),
        ]
    )
    empty_k = pl.DataFrame(schema={"round_num": pl.Int32, "tick": pl.Int32, "victim_side": pl.String})
    empty_b = pl.DataFrame(schema={"round_num": pl.Int32, "tick": pl.Int32, "event": pl.String})
    out = N.build_rounds(r, {1: "A", 2: "A", 3: "B"}, empty_k, empty_b, max_rounds=2)
    assert out["winner_team_key"].to_list() == ["A", "B", "B"]
    assert out["score_a_before"].to_list() == [0, 1, 1]
    assert out["score_b_before"].to_list() == [0, 0, 1]
    assert out["half"].to_list() == [1, 1, 2]
    assert out["is_overtime"].to_list() == [False, False, True]


# --- purchases ---------------------------------------------------------------------------------------------------


def test_purchases_from_spending_and_pickups():
    r = rounds_frame([(1, 100, 1000, 5000, 5100, 3, "counter-terrorist", 8, "ct_win", False)])
    spend = pl.DataFrame(
        [
            (100, 1, 0, -2000),  # round start reset
            (200, 1, 3900, 3900),  # M4A1-S + vest+helmet on one tick
            (300, 1, 3250, -650),  # sells a smoke? no: sells the... refund of 650
            (310, 1, 3900, 650),  # re-buys without a pickup event
            (400, 1, 4300, 400),  # kit
            (500, 1, 0, -4300),  # sells everything back (not a round start)
            (200, 2, 350, 350),  # helmet upgrade (vest already owned)
        ],
        schema={"tick": pl.Int32, "steamid": pl.UInt64, "spent_after": pl.Int32, "delta": pl.Int32},
        orient="row",
    )
    pickups = pl.DataFrame(
        [
            (200, 1, "m4a1", 60),
            (200, 1, "vesthelm", 51),
            (400, 1, "defuser", 55),
            (200, 2, "vesthelm", 51),
            (200, 1, "knife", 42),
        ],
        schema={"tick": pl.Int32, "steamid": pl.UInt64, "item": pl.String, "defindex": pl.Int32},
        orient="row",
    )
    p = N.reconstruct_purchases(spend, pickups, r, PRICES)
    rows = p.select("steamid", "tick", "item", "price", "source").rows()
    assert (1, 200, "m4a1_silencer", 2900, "pickup_match") in rows  # defindex 60 names the M4A1-S
    assert (1, 200, "vesthelm", 1000, "pickup_match") in rows
    assert (1, 400, "defuser", 400, "pickup_match") in rows
    assert (1, 500, None, -4300, "refund") in rows  # a sell-back to zero mid-round is a refund, not a reset
    assert (2, 200, "helmet", 350, "pickup_match") in rows
    assert not any(t == 100 for _, t, *_ in rows)  # the round-start reset is not a purchase
    assert p.filter(pl.col("steamid") == 1)["price"].sum() == 0  # everything was sold back


def test_canonical_item_uses_defindex():
    assert N.canonical_item("m4a1", 60, PRICES) == "m4a1_silencer"
    assert N.canonical_item("m4a1", 16, PRICES) == "m4a1"
    assert N.canonical_item("weird", None, PRICES) == "weird"


# --- identity ----------------------------------------------------------------------------------------------------


def test_fingerprint_ignores_player_order_but_not_results():
    r = pl.DataFrame({"round_num": [1, 2], "winner_side": ["CT", "T"], "reason": ["ct_win", "target_bombed"]})
    f1 = N.fingerprint("de_nuke", [3, 1, 2], r, 24)
    f2 = N.fingerprint("de_nuke", [1, 2, 3, 3], r, 24)
    f3 = N.fingerprint("de_nuke", [1, 2, 3], r.with_columns(pl.lit("CT").alias("winner_side")), 24)
    assert f1 == f2
    assert f1 != f3
    assert N.match_id_from_fingerprint(f1).startswith("m_") and len(N.match_id_from_fingerprint(f1)) == 18


@pytest.mark.parametrize("ticks,window,expected", [([10], 2, [8, 9, 10, 11, 12]), ([1], 3, [0, 1, 2, 3, 4])])
def test_history_window_ticks(ticks, window, expected):
    assert N.history_window_ticks(ticks, window) == expected


def test_coaches_are_not_players():
    """A coach stands on the team's side in the demo, marked by coaching_team (D-094); checked per sample."""
    from stratmax.ingest import normalize

    samples = pl.DataFrame(
        {
            "tick": [1, 1, 1, 2, 2],
            "steamid": [10, 11, 12, 11, 12],
            "coaching_team": [0, None, 3, 0, 0],  # 12 coaches at tick 1 and plays at tick 2
        },
        schema={"tick": pl.Int32, "steamid": pl.UInt64, "coaching_team": pl.Int32},
    )
    kept = normalize.without_coaches(samples)
    assert kept.select("tick", "steamid").rows() == [(1, 10), (1, 11), (2, 11), (2, 12)]
    old = samples.drop("coaching_team")  # a demo without the field
    assert normalize.without_coaches(old).equals(old)
