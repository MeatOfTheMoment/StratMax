"""Phase 5a: economy rule resolution, the loss-bonus rule, money checks and the full buy types (D-084, D-085)."""

from __future__ import annotations

from pathlib import Path

import polars as pl

from stratmax.analytics.buy_types import classify_full
from stratmax.analytics.economy import LossBonus, is_half_start, loss_levels, money_checks
from stratmax.settings.analysis import FullBuyTypes, load_buy_types
from stratmax.settings.gamedata import load_economy_rules, resolve_economy_rules

ROOT = Path(__file__).resolve().parents[2]
RULES = load_economy_rules(ROOT / "config")


# --- rule resolution --------------------------------------------------------------------------------------------


def test_defaults_without_convars_keep_the_defaults_id():
    rs = resolve_economy_rules(RULES, {"mp_startmoney": "800", "mp_maxrounds": "24"})
    assert rs.overrides == [] and rs.ruleset_id == RULES.id
    assert rs.convars_seen == {"mp_startmoney": "800"}
    assert rs.as_json()["match"]["start_money"] == 800


def test_demo_convars_override_defaults_and_rebuild_the_ladder():
    rs = resolve_economy_rules(
        RULES,
        {"mp_startmoney": "1000", "cash_team_loser_bonus": "1500", "cash_team_loser_bonus_consecutive_rounds": "400"},
    )
    assert rs.rules.v("match", "start_money") == 1000
    assert rs.rules.v("round_loss", "ladder") == [1500, 1900, 2300, 2700, 3100]
    assert {o["key"] for o in rs.overrides} == {"match.start_money", "round_loss.ladder"}
    assert rs.ruleset_id.startswith(RULES.id + "+")
    # the defaults object is not changed
    assert RULES.v("match", "start_money") == 800


def test_kill_rewards_by_weapon():
    assert RULES.kill_reward("awp") == 100
    assert RULES.kill_reward("mac10") == 600
    assert RULES.kill_reward("knife_karambit") == 1500
    assert RULES.kill_reward("ak47") == 300  # not listed: kill_default


# --- loss bonus -------------------------------------------------------------------------------------------------


def _levels(results: str) -> list[int]:
    """Loss levels paid for a W/L string within one half."""
    lb = LossBonus.from_rules(RULES)
    out = []
    for c in results:
        if c == "W":
            lb.win()
        else:
            out.append(lb.lose())
    return out


def test_loss_bonus_rule_from_real_sequences():
    # Seen in the stored matches (D-084): first loss pays level 2, consecutive losses go up, capped at 5.
    assert _levels("LLLLLLL") == [2, 3, 4, 5, 5, 5, 5]
    # one win after a loss: one level below that loss
    assert _levels("LLLLWL") == [2, 3, 4, 5, 4]
    # two wins: two levels below
    assert _levels("LLLLWWL") == [2, 3, 4, 5, 3]
    # wins at the start of a half: level 1
    assert _levels("WWWWL") == [1]
    assert _levels("WLWL") == [1, 1]
    assert _levels("LWL") == [2, 1]


def test_half_starts_including_overtime_halves():
    starts = [n for n in range(1, 31) if is_half_start(n, 24, 6)]
    assert starts == [1, 13, 25, 28]


def test_loss_levels_reset_every_half():
    winners = ["B"] * 4 + ["A"] + ["B"] * 7 + ["B"] * 12 + ["B"]  # rounds 1..25, team A loses most
    rounds = pl.DataFrame({"round_num": list(range(1, 26)), "winner_team_key": winners})
    lv = loss_levels(rounds, RULES, 24).filter(pl.col("team_key") == "A")
    by_round = dict(zip(lv["round_num"], lv["loss_level"], strict=True))
    assert by_round[1] == 2 and by_round[4] == 5 and by_round[6] == 4
    assert by_round[13] == 2 and by_round[25] == 2  # second half and overtime start fresh


# --- money checks -----------------------------------------------------------------------------------------------


def _match():
    rounds = pl.DataFrame(
        {
            "round_num": [1, 2],
            "start_tick": [0, 1000],
            "freeze_end_tick": [100, 1100],
            "end_tick": [900, 1900],
            "official_end_tick": [999, 1999],
            "winner_team_key": ["A", "A"],
            "reason": ["ct_win", "ct_win"],
            "bomb_planted": [False, True],
            "is_overtime": [False, False],
            "is_knife": [False, False],
        }
    )
    rows = []
    for rn in (1, 2):
        for tk, side, base in (("A", "CT", 10), ("B", "T", 20)):
            for i in range(5):
                rows.append((rn, base + i, tk, side))
    pr = pl.DataFrame(rows, schema=["round_num", "steamid", "team_key", "side"], orient="row").with_columns(
        pl.col("steamid").cast(pl.UInt64)
    )
    kills = pl.DataFrame(
        {
            "round_num": [1, 1, 1, 1, 1, 2, 2],
            "tick": [200, 300, 400, 500, 600, 1200, 1300],
            "attacker_steamid": [10, 10, 11, 12, 13, 14, 20],
            "victim_steamid": [20, 21, 22, 23, 24, 20, 21],
            "attacker_side": ["counter-terrorist"] * 5 + ["counter-terrorist", "terrorist"],
            "victim_side": ["terrorist"] * 7,
            "weapon": ["mp9", "usp_silencer", "awp", "knife", "glock", "deagle", "glock"],
        },
        schema_overrides={"attacker_steamid": pl.UInt64, "victim_steamid": pl.UInt64},
    )
    bomb = pl.DataFrame(
        {"round_num": [2], "tick": [1250], "event": ["finish_plant"], "steamid": [22]},
        schema_overrides={"steamid": pl.UInt64},
    )
    income = {10: 900, 11: 100, 12: 1500, 13: 300, 14: 300, 20: 0, 22: 300}  # round 2: 20 team-killed for 0
    pr = pr.with_columns(
        money_start=pl.when(pl.col("round_num") == 1).then(800).otherwise(pl.col("steamid").cast(pl.Int64) * 100),
        in_round_income=pl.struct("round_num", "steamid").map_elements(
            lambda s: (
                (income.get(s["steamid"], 0) if s["round_num"] == 1 and s["steamid"] < 14 else 0)
                + (income.get(s["steamid"], 0) if s["round_num"] == 2 and s["steamid"] in (14, 20, 22) else 0)
            ),
            return_dtype=pl.Int64,
        ),
        round_end_payment=pl.when(pl.col("team_key") == "A").then(3250).otherwise(None),
        # CTs get 50 per Terrorist death after the round: 5 deaths in round 1, 2 in round 2
        post_round_payment=pl.when(pl.col("team_key") == "A")
        .then(pl.when(pl.col("round_num") == 1).then(250).otherwise(100))
        .otherwise(0),
        survived=pl.lit(False),
        spend_explained=pl.lit(True),
    )
    # losers: pistol loss pays 1900, then 2400 + 600 plant bonus
    pr = pr.with_columns(
        round_end_payment=pl.when(pl.col("team_key") == "B")
        .then(pl.when(pl.col("round_num") == 1).then(1900).otherwise(3000))
        .otherwise(pl.col("round_end_payment"))
    )
    pr = pr.with_columns(money_end=pl.col("money_start") + pl.col("in_round_income") + pl.col("round_end_payment"))
    ends = {(1, int(s)): int(e) for s, e in pr.filter(pl.col("round_num") == 1).select("steamid", "money_end").rows()}
    pr = pr.with_columns(
        money_start=pl.when(pl.col("round_num") == 2)
        .then(pl.col("steamid").map_elements(lambda s: ends[(1, s)], return_dtype=pl.Int64))
        .otherwise(pl.col("money_start"))
    )
    return rounds, pr, kills, bomb


def test_money_checks_explain_a_clean_match():
    rounds, pr, kills, bomb = _match()
    c = money_checks(rounds, pr, kills, bomb, RULES, 24)
    failed = c.filter(~pl.col("ok"))
    assert failed.height == 0, failed.to_dicts()
    names = set(c["check_name"])
    assert {"start_money", "kill_rewards", "win_reward", "loss_bonus", "ct_post_round_payment"} <= names
    loss = c.filter(pl.col("check_name") == "loss_bonus").sort("round_num")
    assert loss["expected"].to_list() == ["1900", "3000"]  # 2400 + 600 plant bonus


def test_money_checks_flag_unexplained_money():
    rounds, pr, kills, bomb = _match()
    pr = pr.with_columns(
        in_round_income=pl.when((pl.col("round_num") == 1) & (pl.col("steamid") == 11))
        .then(300)  # an AWP kill pays 100, not 300
        .otherwise(pl.col("in_round_income"))
    )
    c = money_checks(rounds, pr, kills, bomb, RULES, 24)
    bad = c.filter(~pl.col("ok"))
    assert bad.select("round_num", "check_name").rows() == [(1, "kill_rewards")]
    assert "100->300" in bad["detail"][0]


def test_money_checks_count_each_dead_terrorist_once_and_stop_at_the_money_limit():
    """D-149: a Terrorist who dies twice pays the CTs once; players at $16,000 get less and don't fail a check."""
    rounds, pr, kills, bomb = _match()
    again = kills.filter(pl.col("victim_steamid") == 24).with_columns(tick=pl.lit(700), attacker_steamid=pl.lit(24))
    kills = pl.concat([kills, again.cast(kills.schema)])  # round 1: player 24 dies a second time (a reconnect)
    at_limit = (pl.col("round_num") == 1) & pl.col("steamid").is_in([10, 11])
    pr = pr.with_columns(
        money_before_end=pl.when(at_limit).then(16000).otherwise(None),
        money_end=pl.when(at_limit).then(16000).otherwise(pl.col("money_end")),
        post_round_payment=pl.when(at_limit).then(0).otherwise(pl.col("post_round_payment")),
        in_round_income=pl.when(at_limit & (pl.col("steamid") == 10)).then(200).otherwise(pl.col("in_round_income")),
    )
    c = money_checks(rounds, pr, kills, bomb, RULES, 24)
    post = c.filter(pl.col("check_name") == "ct_post_round_payment").sort("round_num")
    assert post["expected"].to_list() == ["250", "100"] and post["ok"].all()
    assert c.filter(pl.col("check_name") == "kill_rewards")["ok"].all()  # 900 expected, 200 paid up to the limit


# --- full buy types ---------------------------------------------------------------------------------------------


def _team_round(rn: int, tk: str, start: list[int], spent: list[int], carried: list[int], held=None) -> list[tuple]:
    held = held or [c + s for c, s in zip(carried, spent, strict=True)]
    return [("m", rn, tk, 100 * (1 if tk == "A" else 2) + i, start[i], spent[i], carried[i], held[i]) for i in range(5)]


def _classify(rows: list[tuple], winners: dict[int, str]) -> pl.DataFrame:
    pr = pl.DataFrame(
        rows,
        schema=[
            "match_id",
            "round_num",
            "team_key",
            "steamid",
            "money_start",
            "money_spent",
            "equip_value_round_start",
            "equip_value_freeze_end",
        ],
        orient="row",
    )
    rounds = pl.DataFrame(
        {
            "match_id": "m",
            "round_num": sorted(winners),
            "half": [1] * len(winners),
            "is_overtime": [False] * len(winners),
            "winner_team_key": [winners[r] for r in sorted(winners)],
        }
    )
    return classify_full(pr, rounds, FullBuyTypes())


def test_full_buy_types_cover_every_kind():
    rows = []
    rows += _team_round(1, "A", [800] * 5, [700] * 5, [200] * 5)  # pistol
    rows += _team_round(1, "B", [800] * 5, [650] * 5, [200] * 5)
    rows += _team_round(2, "A", [3900] * 5, [3600] * 5, [800] * 5)  # bonus (A won the pistol)
    rows += _team_round(2, "B", [2000] * 5, [100] * 5, [200] * 5)  # full eco
    rows += _team_round(3, "A", [5000] * 5, [4500] * 5, [600] * 5)  # full buy
    rows += _team_round(3, "B", [2400] * 5, [2000] * 5, [200] * 5)  # force: kept 400
    rows += _team_round(4, "A", [4000] * 5, [900] * 5, [200] * 5)  # semi-eco: 1100 equipment, kept 3100
    rows += _team_round(4, "B", [5000] * 5, [2300] * 5, [200] * 5)  # half-buy: 2500 equipment, kept 2700
    t = _classify(rows, {1: "A", 2: "A", 3: "A", 4: "B"})
    got = {(r, k): b for r, k, b in t.select("round_num", "team_key", "buy_type").rows()}
    assert got == {
        (1, "A"): "pistol",
        (1, "B"): "pistol",
        (2, "A"): "bonus",
        (2, "B"): "full_eco",
        (3, "A"): "full_buy",
        (3, "B"): "force",
        (4, "A"): "semi_eco",
        (4, "B"): "half_buy",
    }
    m = t.filter((pl.col("round_num") == 3) & (pl.col("team_key") == "B"))
    assert m["matchup"][0] == "force vs full_buy" and m["opp_buy_type"][0] == "full_buy"


def test_mixed_buy_and_dropped_weapons():
    winners = {1: "A", 2: "B", 3: "B"}
    rows = _team_round(1, "A", [800] * 5, [700] * 5, [200] * 5) + _team_round(1, "B", [800] * 5, [700] * 5, [200] * 5)
    rows += _team_round(2, "A", [4000] * 5, [3000] * 5, [200] * 5) + _team_round(2, "B", [800] * 5, [0] * 5, [200] * 5)
    # Round 3, team A: three players buy rifles, two keep $4,000 and buy nothing -> mixed buy.
    rows += _team_round(3, "A", [4500] * 5, [4000, 4000, 4000, 0, 0], [200] * 5)
    # Team B: one player pays for a rifle and drops it (held 0 after the drop); the receiver spent nothing but holds
    # the rifle at freeze end, so nobody "saved" and the team's equipment counts the rifle once.
    rows += _team_round(3, "B", [5000] * 5, [7600, 4000, 4000, 4000, 0], [200] * 5, held=[4000, 4200, 4200, 4200, 3600])
    t = _classify(rows, winners).filter(pl.col("round_num") == 3)
    a = t.filter(pl.col("team_key") == "A").row(0, named=True)
    b = t.filter(pl.col("team_key") == "B").row(0, named=True)
    assert a["mixed_buy"] and a["players_bought"] == 3 and a["players_saved"] == 2
    assert not b["mixed_buy"] and b["players_saved"] == 0
    assert b["equipment_total"] == 5 * 200 + 7600 + 3 * 4000
    assert b["buy_type"] == "full_buy"


def test_buy_type_config_loads_full_section():
    cfg = load_buy_types(ROOT / "config")
    assert cfg.full.full_buy_from == 4000 and cfg.simple.full_from == 20000


def test_overtime_half_starts_use_the_overtime_money():
    from stratmax.analytics.economy import with_overtime_money

    rounds = pl.DataFrame(
        {"match_id": "m", "round_num": [24, 25, 26, 27, 28], "is_overtime": [False, True, True, True, True]}
    )
    pr = pl.DataFrame(
        {"match_id": "m", "round_num": [24, 25, 26, 27, 28], "money_start": [3000, 4000, 9000, 8000, 700]}
    )
    out = with_overtime_money(pr, rounds, 12500, 6)
    assert out.sort("round_num")["money_start"].to_list() == [3000, 12500, 9000, 8000, 12500]


# --- buy decisions (Phase 5b, D-086) ----------------------------------------------------------------------------


def _er(rows: list[dict]) -> pl.DataFrame:
    base = {
        "match_id": "m",
        "team_key": "A",
        "side": "T",
        "opp_buy_type": "full_buy",
        "own_score": 0,
        "opp_score": 0,
        "loss_level": 2,
        "loss_bonus": 1900,
        "carried_avg": 0,
        "next_carried_avg": 0,
        "opp_gear_lost": 0,
        "opp_next_buy_type": None,
        "next_buy_type": None,
        "next_money_avg": None,
        "prev_buy_type": None,
        "prev_won": None,
    }
    return pl.DataFrame([{**base, **r} for r in rows], infer_schema_length=None)


def test_decisions_classify_and_simulate_the_other_choice():
    from stratmax.analytics.decisions import SimRules, decisions

    sim = SimRules(win_reward=3250, max_money=16000, full_buy_money=4000, force_left=500)
    er = _er(
        [
            {"round_num": 1, "buy_type": "pistol", "won": False, "money_avg": 800},
            # after the lost pistol: saved with 2,400 each, lost, next round full buy with 4,300
            {
                "round_num": 2,
                "buy_type": "full_eco",
                "won": False,
                "money_avg": 2400,
                "prev_buy_type": "pistol",
                "prev_won": False,
                "next_buy_type": "full_buy",
                "next_money_avg": 4300,
            },
            # short of a full buy at loss level 3: forced with 2,900, lost, next round a semi-eco
            {
                "round_num": 5,
                "buy_type": "force",
                "won": False,
                "money_avg": 2900,
                "loss_level": 3,
                "loss_bonus": 2400,
                "next_buy_type": "semi_eco",
                "next_money_avg": 2700,
            },
            # enough money (with a carried rifle): no decision
            {"round_num": 7, "buy_type": "full_buy", "won": True, "money_avg": 1500, "carried_avg": 3700},
            # bonus round: outcomes only
            {"round_num": 14, "buy_type": "bonus", "won": True, "money_avg": 3900, "opp_buy_type": "semi_eco"},
        ]
    )
    d = decisions(er, sim)
    by_round = {r["round_num"]: r for r in d.to_dicts()}
    assert set(by_round) == {2, 5, 14}
    r2 = by_round[2]
    assert (r2["decision"], r2["choice"]) == ("after_pistol_loss", "save")
    # forcing instead: keep 500, lose -> +1900 = 2400; win -> +3250 = 3750
    assert r2["alt_next_money_if_lost"] == 2400 and r2["alt_next_money_if_won"] == 3750
    assert r2["next_full_buy"] is True
    r5 = by_round[5]
    assert (r5["decision"], r5["choice"], r5["loss_level"]) == ("short_money", "buy", 3)
    # saving instead: 2900 + 2400 = 5300, enough for a full buy
    assert r5["alt_next_money_if_lost"] == 5300 and r5["alt_could_full_buy_if_lost"] is True
    assert r5["next_full_buy"] is False
    assert by_round[14]["decision"] == "bonus"


def test_failed_buy_kinds():
    from stratmax.analytics.decisions import SimRules, failed_buys

    er = _er(
        [
            {"round_num": 3, "buy_type": "full_buy", "won": False, "money_avg": 5000, "opp_buy_type": "semi_eco"},
            {
                "round_num": 4,
                "buy_type": "force",
                "won": False,
                "money_avg": 2900,
                "loss_bonus": 2400,
                "next_buy_type": "full_eco",
            },
            {"round_num": 5, "buy_type": "full_buy", "won": False, "money_avg": 5000, "next_buy_type": "full_buy"},
            {"round_num": 6, "buy_type": "full_buy", "won": True, "money_avg": 5000},
            {"round_num": 7, "buy_type": "full_eco", "won": False, "money_avg": 1000},
        ]
    )
    fb = failed_buys(er, SimRules())
    assert dict(fb.select("round_num", "kind").rows()) == {
        3: "weaker_opponent",
        4: "broke_economy",
        5: "lost_buy",
    }


def test_summary_compares_only_with_enough_rounds():
    from stratmax.analytics.decisions import summarize

    rows = []
    for i in range(6):
        for choice, won in (("save", i < 2), ("buy", i < 4)):
            rows.append(
                {
                    "match_id": "m",
                    "round_num": i,
                    "team_key": "A",
                    "decision": "short_money",
                    "choice": choice,
                    "won": won,
                    "loss_level": 3,
                    "opp_buy_type": "full_buy",
                    "next_full_buy": not won,
                    "next_money_avg": 4000,
                    "alt_next_money_if_lost": 3000,
                    "opp_gear_lost": 10000,
                    "opp_forced_weak": False,
                }
            )
    s = summarize(pl.DataFrame(rows), lambda n: "low", 5)
    assert len(s) == 1 and s[0]["loss_level"] == 3
    assert s[0]["choices"]["buy"]["won"] == 4 and s[0]["choices"]["save"]["won"] == 2
    assert "buying won 4 of 6" in s[0]["observation"]
    s = summarize(pl.DataFrame(rows), lambda n: "low", 7)
    assert "too few rounds" in s[0]["observation"]


# --- purchase effectiveness and team habits (Phase 5c, D-087) ---------------------------------------------------

SLOTS = {"ak47": "primary", "mac10": "primary", "awp": "primary", "deagle": "secondary", "glock": "secondary"}


def _loadout_inputs():
    pr = pl.DataFrame(
        {
            "match_id": "m",
            "round_num": [1, 1, 1],
            "steamid": [1, 2, 3],
            "side": "T",
            "primary_start": [None, "awp", None],
            "armor_start": [0, 100, 0],
            "helmet_start": [False, True, False],
            "kit_start": [False, False, False],
            "armor_bought": ["vesthelm", "none", "none"],
            "kit_bought": [False, False, False],
            "money_spent": [4100, 300, 0],
        },
        schema_overrides={"steamid": pl.UInt64, "round_num": pl.Int32},
    )
    purchases = pl.DataFrame(
        {
            "match_id": "m",
            "round_num": [1, 1, 1, 1, 1],
            "steamid": [1, 1, 1, 1, 2],
            "seq": [0, 1, 2, 3, 0],
            "item": ["mac10", "ak47", "vesthelm", "flashbang", "smokegrenade"],
            "price": [1050, 2700, 1000, 200, 300],
        },
        schema_overrides={"steamid": pl.UInt64, "round_num": pl.Int32},
    )
    # player 1 drops a second AK (bought for 2700) to player 3 during the buy time
    transfers = pl.DataFrame(
        {
            "match_id": "m",
            "round_num": [1, 1],
            "tick": [100, 5000],
            "action": ["pickup", "pickup"],
            "steamid": [3, 3],
            "item": ["ak47", "deagle"],
            "original_owner": [1, 2],
        },
        schema_overrides={"steamid": pl.UInt64, "original_owner": pl.UInt64, "round_num": pl.Int32},
    )
    ends = pl.DataFrame(
        {"match_id": "m", "round_num": [1], "buy_end_tick": [1300]}, schema_overrides={"round_num": pl.Int32}
    )
    return pr, purchases, transfers, ends


def test_loadouts_name_primary_source_armor_and_grenades():
    from stratmax.analytics.buys import loadouts

    pr, purchases, transfers, ends = _loadout_inputs()
    lo = {r["steamid"]: r for r in loadouts(pr, purchases, transfers, SLOTS, ends).to_dicts()}
    assert (lo[1]["primary"], lo[1]["primary_source"], lo[1]["armor"]) == ("ak47", "bought", "vesthelm")
    assert lo[1]["grenades"] == 1 and lo[1]["loadout"] == "ak47 + helmet"
    assert (lo[2]["primary"], lo[2]["primary_source"], lo[2]["armor"]) == ("awp", "carried", "vesthelm")
    # player 3 bought nothing but got an AK dropped during the buy (the deagle came after the buy time)
    assert (lo[3]["primary"], lo[3]["primary_source"], lo[3]["armor"]) == ("ak47", "dropped", "none")


def test_team_drops_count_paid_weapons_once():
    from stratmax.analytics.buys import team_drops

    _pr, _p, transfers, ends = _loadout_inputs()
    transfers = pl.concat([transfers, transfers.head(1)])  # the same drop seen twice
    team = pl.DataFrame(
        {"match_id": "m", "round_num": [1, 1, 1], "steamid": [1, 2, 3], "team_key": "A"},
        schema_overrides={"steamid": pl.UInt64, "round_num": pl.Int32},
    )
    d = team_drops(transfers, team, ends, SLOTS)
    assert d.select("giver", "receiver", "item").rows() == [(1, 3, "ak47")]


def test_effectiveness_splits_low_and_high_economy_and_ranks_loadouts():
    from stratmax.analytics.buys import effectiveness

    rows = []
    for i in range(6):
        rows.append(("full_buy", "ak47 + helmet", "ak47", 90.0, i < 4))
        rows.append(("full_buy", "m4a1 + vest", "m4a1", 60.0, i < 2))
        rows.append(("force", "mac10 + vest", "mac10", 40.0, False))
    f = pl.DataFrame(
        [
            {
                "buy_type": bt,
                "loadout": ld,
                "primary": p,
                "primary_source": "bought",
                "damage": dmg,
                "kills": 1,
                "opening_kill": 0,
                "opening_death": 0,
                "survived": False,
                "won_round": won,
                "utility_damage": 0,
                "flash_assists": 0,
                "money_spent": 4000,
                "grenades": 2,
            }
            for bt, ld, p, dmg, won in rows
        ]
    )
    e = effectiveness(f, lambda n: "low", 5)
    assert set(e) == {"high", "low"}
    assert e["high"]["best_loadout"] == "ak47 + helmet" and e["high"]["worst_loadout"] == "m4a1 + vest"
    assert e["high"]["all"]["rounds"] == 12 and e["low"]["all"]["rounds"] == 6
    assert e["low"]["worst_loadout"] is None  # only one loadout: nothing to compare
    assert e["high"]["all"]["damage_per_1000"] == 18.8
