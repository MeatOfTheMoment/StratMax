"""Loadouts and what they returned (Phase 5c, D-087): purchase effectiveness per player, and team economy habits.

Pure functions on Polars frames.

A player-round's *loadout* is what the player played the round with after buying:
- primary: the last primary weapon bought this round, else one carried into the round, else one picked up from a
  teammate during the buy (a drop), else "pistol only";
- armor: vesthelm / vest / none (bought or carried), kit for CTs, and the grenades bought.
The loadout label is primary + armor ("ak47 + helmet"); grenades are reported as an average per loadout.
The economy level is "low" for every buy type but full_buy (pistol, bonus, ecos, force, half-buy) and "high" for a
full buy, as the brief asks ("low vs high economy").
"""

from __future__ import annotations

from typing import Any

import polars as pl

KEYS = ["match_id", "round_num"]
NADES = ("flashbang", "smokegrenade", "hegrenade", "molotov", "incendiary", "decoy")


def loadouts(
    player_rounds: pl.DataFrame,
    purchases: pl.DataFrame,
    transfers: pl.DataFrame,
    slots: dict[str, str],
    buy_end_ticks: pl.DataFrame,
) -> pl.DataFrame:
    """One row per player-round: primary, how it was got (bought / carried / dropped / none), armor, kit, grenades.

    player_rounds: match_id, round_num, steamid, side, primary_start, armor_start, helmet_start, kit_start,
      armor_bought, kit_bought, money_spent
    purchases: match_id, round_num, steamid, seq, item, price
    transfers: match_id, round_num, tick, action, steamid, item, original_owner (item_transfers)
    buy_end_ticks: match_id, round_num, buy_end_tick (freeze end + buy time)
    """
    bought = purchases.filter((pl.col("price") > 0) & pl.col("item").is_not_null())
    prim = (
        bought.filter(pl.col("item").replace_strict(slots, default="other") == "primary")
        .sort("seq")
        .group_by(*KEYS, "steamid")
        .agg(primary_bought=pl.col("item").last())
    )
    nades = (
        bought.filter(pl.col("item").is_in(NADES))
        .group_by(*KEYS, "steamid")
        .agg(grenades=pl.len().cast(pl.Int32), grenade_list=pl.col("item").sort())
    )
    if transfers.height:
        got = (
            transfers.join(buy_end_ticks, on=KEYS)
            .filter(
                (pl.col("action") == "pickup")
                & (pl.col("tick") <= pl.col("buy_end_tick"))
                & pl.col("original_owner").is_not_null()
                & (pl.col("original_owner") != pl.col("steamid"))
                & (pl.col("item").replace_strict(slots, default="other") == "primary")
            )
            .sort("tick")
            .group_by(*KEYS, "steamid")
            .agg(primary_dropped=pl.col("item").last(), dropped_by=pl.col("original_owner").last())
        )
    else:
        got = pl.DataFrame(
            schema={
                "match_id": pl.String,
                "round_num": pl.Int32,
                "steamid": pl.UInt64,
                "primary_dropped": pl.String,
                "dropped_by": pl.UInt64,
            }
        )
    pr = player_rounds.select(
        *KEYS,
        pl.col("steamid").cast(pl.UInt64),
        "side",
        "primary_start",
        "armor_start",
        "helmet_start",
        "kit_start",
        "armor_bought",
        "kit_bought",
        "money_spent",
    )
    out = (
        pr.join(prim.with_columns(pl.col("steamid").cast(pl.UInt64)), on=[*KEYS, "steamid"], how="left")
        .join(nades.with_columns(pl.col("steamid").cast(pl.UInt64)), on=[*KEYS, "steamid"], how="left")
        .join(got.with_columns(pl.col("steamid").cast(pl.UInt64)), on=[*KEYS, "steamid"], how="left")
    )
    return out.with_columns(
        primary=pl.coalesce("primary_dropped", "primary_bought", "primary_start").fill_null("pistol only"),
        primary_source=pl.when(pl.col("primary_dropped").is_not_null())
        .then(pl.lit("dropped"))
        .when(pl.col("primary_bought").is_not_null())
        .then(pl.lit("bought"))
        .when(pl.col("primary_start").is_not_null())
        .then(pl.lit("carried"))
        .otherwise(pl.lit("none")),
        armor=pl.when(
            pl.col("armor_bought").is_in(["vesthelm", "helmet"])
            | ((pl.col("armor_start").fill_null(0) > 0) & pl.col("helmet_start").fill_null(False))
        )
        .then(pl.lit("vesthelm"))
        .when((pl.col("armor_bought") == "vest") | (pl.col("armor_start").fill_null(0) > 0))
        .then(pl.lit("vest"))
        .otherwise(pl.lit("none")),
        kit=pl.col("kit_bought").fill_null(False) | pl.col("kit_start").fill_null(False),
        grenades=pl.col("grenades").fill_null(0),
    ).with_columns(
        loadout=pl.concat_str(
            pl.col("primary"),
            pl.lit(" + "),
            pl.col("armor").replace({"vesthelm": "helmet", "vest": "vest", "none": "no armor"}),
        )
    )


def economy_level(buy_type: str | None) -> str:
    return "high" if buy_type == "full_buy" else "low"


def _block(g: pl.DataFrame, level) -> dict[str, Any]:
    n = g.height
    spent = int(g["money_spent"].fill_null(0).sum())
    ok, od = int(g["opening_kill"].sum()), int(g["opening_death"].sum())
    saved = g.filter(pl.col("survived") & ~pl.col("won_round") & (pl.col("primary_source") != "none")).height
    return {
        "rounds": n,
        "confidence": level(n),
        "kills_per_round": round(float(g["kills"].mean()), 2),
        "damage_per_round": round(float(g["damage"].mean()), 1),
        "opening_duels": {"won": ok, "lost": od},
        "survival_pct": round(float(g["survived"].mean()) * 100, 1),
        "weapons_saved": saved,
        "utility_damage_per_round": round(float(g["utility_damage"].mean()), 1),
        "flash_assists": int(g["flash_assists"].sum()),
        "damage_per_1000": round(float(g["damage"].sum()) / spent * 1000, 1) if spent else None,
        "money_spent_per_round": round(spent / n) if n else None,
        "round_win_pct": round(float(g["won_round"].mean()) * 100, 1),
    }


def effectiveness(f: pl.DataFrame, level, min_rounds: int) -> dict[str, Any]:
    """Per economy level and loadout: what the player's rounds returned, with best and worst loadouts.

    f: player-round facts (kills, damage, opening_kill/death, survived, utility_damage, flash_assists, won_round)
       joined with loadouts (loadout, primary, primary_source, money_spent) and buy_type.
    Best/worst = highest/lowest damage per round among loadouts with at least `min_rounds` rounds.
    """
    f = f.with_columns(economy=pl.col("buy_type").map_elements(economy_level, return_dtype=pl.String))
    out: dict[str, Any] = {}
    for (eco,), g in sorted(f.group_by(["economy"]), key=lambda x: x[0][0]):
        loads = []
        for (ld,), h in g.group_by(["loadout"]):
            loads.append(
                {"loadout": ld, **_block(h, level), "grenades_per_round": round(float(h["grenades"].mean()), 1)}
            )
        loads.sort(key=lambda x: (-x["rounds"], x["loadout"]))
        ranked = [x for x in loads if x["rounds"] >= min_rounds]
        ranked.sort(key=lambda x: x["damage_per_round"])
        by_buy = {bt: _block(h, level) for (bt,), h in g.group_by(["buy_type"])}
        by_primary = {p: _block(h, level) for (p,), h in g.group_by(["primary"])}
        out[eco] = {
            "all": _block(g, level),
            "by_buy_type": dict(sorted(by_buy.items())),
            "by_primary": dict(sorted(by_primary.items(), key=lambda kv: -kv[1]["rounds"])),
            "loadouts": loads,
            "best_loadout": ranked[-1]["loadout"] if ranked else None,
            "worst_loadout": ranked[0]["loadout"] if len(ranked) > 1 else None,
            "ranked_on": f"damage per round, loadouts with at least {min_rounds} rounds",
        }
    return out


# --- team economy habits ----------------------------------------------------------------------------------------


def team_habits(
    er: pl.DataFrame, dec: pl.DataFrame, loads: pl.DataFrame, transfers: pl.DataFrame, level
) -> dict[str, Any]:
    """Force vs save per money level, favourite force buys, save quality, drops and reactions to pistol rounds.

    er: decisions.economy_rounds for the team; dec: decisions.decisions for the team;
    loads: loadouts (+ buy_type, team_key) of the team's player-rounds; transfers: drops picked up by teammates
    (match_id, round_num, giver, receiver, item) within the team.
    """
    habits: dict[str, Any] = {}
    sm = dec.filter(pl.col("decision") == "short_money") if dec.height else dec
    by_money = {}
    if sm.height:
        for (b,), g in sorted(sm.group_by(["money_bucket"]), key=lambda x: x[0][0]):
            buys = int((g["choice"] == "buy").sum())
            by_money[f"${b}-{b + 999}"] = {
                "rounds": g.height,
                "buy": buys,
                "save": g.height - buys,
                "buy_pct": round(buys / g.height * 100, 1),
                "confidence": level(g.height),
            }
    habits["force_vs_save_by_money"] = by_money or {"missing": "no rounds short of a full buy"}

    forces = loads.filter(pl.col("buy_type").is_in(["force", "half_buy"]))
    habits["favourite_force_buys"] = (
        [
            {"primary": p, "times": int(n)}
            for p, n in forces.group_by("primary")
            .len()
            .sort(["len", "primary"], descending=[True, False], nulls_last=True)
            .head(6)
            .rows()
        ]
        if forces.height
        else []
    )

    saves = er.filter(pl.col("buy_type").is_in(["full_eco", "semi_eco"]))
    lost = er.filter(~pl.col("won") & pl.col("buy_type").is_in(["force", "half_buy", "full_buy"]))
    habits["save_quality"] = {
        "eco_rounds": saves.height,
        "money_kept_per_player_in_ecos": round(float(saves["left_avg"].mean())) if saves.height else None,
        "lost_buy_rounds": lost.height,
        "equipment_kept_per_lost_buy_round": round(float(lost["gear_kept"].mean())) if lost.height else None,
        "confidence": level(saves.height + lost.height),
    }

    if transfers.height:
        pairs = (
            transfers.group_by("giver", "receiver")
            .agg(times=pl.len(), items=pl.col("item").unique().sort())
            .sort(["times", "giver", "receiver"], descending=[True, False, False])
        )
        habits["drops"] = {
            "total": transfers.height,
            "rounds_with_a_drop": transfers.select(*KEYS).n_unique(),
            "pairs": pairs.head(8).to_dicts(),
        }
    else:
        habits["drops"] = {"total": 0, "pairs": []}

    after_pistol = {}
    for kind, label in (("after_pistol_loss", "lost the pistol round"), ("bonus", "won the pistol round")):
        g = dec.filter(pl.col("decision") == kind) if dec.height else dec
        if g.height:
            after_pistol[label] = {
                "rounds": g.height,
                "choices": dict(g.group_by("buy_type").len().sort("buy_type").rows()),
                "won": int(g["won"].sum()),
                "next_round_buys": dict(
                    g.filter(pl.col("next_buy_type").is_not_null())
                    .group_by("next_buy_type")
                    .len()
                    .sort("next_buy_type")
                    .rows()
                ),
                "confidence": level(g.height),
            }
    habits["after_pistol_rounds"] = after_pistol or {"missing": "no pistol rounds in these matches"}
    return habits


DEFAULT_PISTOLS = ("glock", "hkp2000", "usp_silencer")


def team_drops(
    transfers: pl.DataFrame, team: pl.DataFrame, buy_end_ticks: pl.DataFrame, slots: dict[str, str]
) -> pl.DataFrame:
    """Weapons a teammate owned (bought) and another picked up during the buy (who paid vs who used).

    Only primaries and non-default pistols; each (round, giver, receiver, weapon) once, however often it was dropped
    and picked up again. team: match_id, round_num, steamid, team_key of the team's players.
    """
    if transfers.height == 0:
        return pl.DataFrame(
            schema={
                "match_id": pl.String,
                "round_num": pl.Int32,
                "giver": pl.UInt64,
                "receiver": pl.UInt64,
                "item": pl.String,
            }
        )
    t = team.select(*KEYS, pl.col("steamid").cast(pl.UInt64), "team_key")
    return (
        transfers.join(buy_end_ticks, on=KEYS)
        .filter(
            (pl.col("action") == "pickup")
            & (pl.col("tick") <= pl.col("buy_end_tick"))
            & pl.col("original_owner").is_not_null()
            & (pl.col("original_owner") != pl.col("steamid"))
            & pl.col("item").replace_strict(slots, default="other").is_in(["primary", "secondary"])
            & ~pl.col("item").is_in(DEFAULT_PISTOLS)
        )
        .select(
            *KEYS,
            giver=pl.col("original_owner").cast(pl.UInt64),
            receiver=pl.col("steamid").cast(pl.UInt64),
            item="item",
        )
        .join(t.rename({"steamid": "receiver"}), on=[*KEYS, "receiver"])
        .join(t.rename({"steamid": "giver", "team_key": "giver_team"}), on=[*KEYS, "giver"])
        .filter(pl.col("team_key") == pl.col("giver_team"))
        .drop("team_key", "giver_team")
        .unique()
    )
