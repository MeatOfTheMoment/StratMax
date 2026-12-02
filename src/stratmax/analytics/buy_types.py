"""Simple buy-type classification (Phase 1): pistol / eco / force / full from team equipment value at freeze end."""

from __future__ import annotations

import polars as pl

from stratmax.settings.analysis import SimpleBuyTypes

BUY_TYPES = ("pistol", "eco", "force", "full")


def classify_simple(team_rounds: pl.DataFrame, rounds: pl.DataFrame, cfg: SimpleBuyTypes) -> pl.DataFrame:
    """team_rounds: match_id, round_num, team_key, equip_value_freeze_end_total.
    rounds: match_id, round_num, half, is_overtime. Returns team_rounds with `buy_type`."""
    firsts = (
        rounds.filter(~pl.col("is_overtime"))
        .group_by("match_id", "half")
        .agg(pl.col("round_num").min().alias("round_num"))
        .with_columns(is_pistol=pl.lit(True))
        .select("match_id", "round_num", "is_pistol")
    )
    tr = team_rounds.join(firsts, on=["match_id", "round_num"], how="left")
    value = pl.col("equip_value_freeze_end_total")
    return tr.with_columns(
        buy_type=pl.when(pl.col("is_pistol").fill_null(False))
        .then(pl.lit("pistol"))
        .when(value < cfg.eco_below)
        .then(pl.lit("eco"))
        .when(value < cfg.full_from)
        .then(pl.lit("force"))
        .otherwise(pl.lit("full"))
    ).drop("is_pistol")


# --- full classification (Phase 5a, D-085) ---------------------------------------------------------------------

FULL_BUY_TYPES = ("pistol", "bonus", "full_eco", "semi_eco", "force", "half_buy", "full_buy")
# Older filter names still accepted: the simple "eco" covers both ecos, "full" is a full buy.
FILTER_ALIASES = {"eco": ("full_eco", "semi_eco"), "full": ("full_buy",)}


def pistol_and_bonus(rounds: pl.DataFrame, bonus_rounds: int) -> pl.DataFrame:
    """match_id, round_num, team_key, kind ('pistol' for both teams, 'bonus' for the pistol winner after it)."""
    reg = rounds.filter(~pl.col("is_overtime"))
    pistols = reg.group_by("match_id", "half").agg(pl.col("round_num").min().alias("round_num"))
    winners = pistols.join(rounds.select("match_id", "round_num", "winner_team_key"), on=["match_id", "round_num"])
    rows = []
    halves = {(m, h): r for m, h, r in pistols.select("match_id", "half", "round_num").iter_rows()}
    last_of_half = {
        (m, h): r for m, h, r in reg.group_by("match_id", "half").agg(pl.col("round_num").max()).iter_rows()
    }
    for (mid, _half), rn in halves.items():
        for tk in ("A", "B"):
            rows.append((mid, rn, tk, "pistol"))
    for mid, half, rn, winner in winners.select("match_id", "half", "round_num", "winner_team_key").iter_rows():
        if winner is None:
            continue
        for k in range(1, bonus_rounds + 1):
            if rn + k <= last_of_half[(mid, half)]:
                rows.append((mid, rn + k, winner, "bonus"))
    return pl.DataFrame(
        rows,
        schema={"match_id": pl.String, "round_num": pl.Int32, "team_key": pl.String, "kind": pl.String},
        orient="row",
    )


def classify_full(player_rounds: pl.DataFrame, rounds: pl.DataFrame, cfg) -> pl.DataFrame:
    """Full buy type per team-round, with the money behind it, mixed buys and the opponent's buy.

    player_rounds: match_id, round_num, team_key, steamid, money_start, money_spent, equip_value_round_start,
    equip_value_freeze_end.
    rounds: match_id, round_num, half, is_overtime, winner_team_key (knife rounds removed).
    cfg: settings.analysis.FullBuyTypes.
    """
    p = player_rounds.select(
        "match_id",
        "round_num",
        "team_key",
        "steamid",
        spent=pl.col("money_spent").fill_null(0),
        # Counted for the payer: carried into the round plus bought, so team totals count a dropped weapon once.
        equipment=pl.col("equip_value_round_start").fill_null(0) + pl.col("money_spent").fill_null(0),
        # Counted for the holder too (equipment at freeze end), so a player handed a weapon did not "save".
        held=pl.col("equip_value_freeze_end").fill_null(0),
        left=(pl.col("money_start") - pl.col("money_spent").fill_null(0)).clip(lower_bound=0),
    ).with_columns(
        bought=pl.max_horizontal("equipment", "held") >= cfg.player_bought_from,
        saved=(pl.col("spent") < cfg.player_saved_spent_below)
        & (pl.col("left") >= cfg.player_saved_left_from)
        & (pl.max_horizontal("equipment", "held") < cfg.player_bought_from),  # kept money without gear
    )
    t = p.group_by("match_id", "round_num", "team_key").agg(
        players=pl.len().cast(pl.Int32),
        equipment_total=pl.col("equipment").sum().cast(pl.Int64),
        spent_total=pl.col("spent").sum().cast(pl.Int64),
        left_total=pl.col("left").sum().cast(pl.Int64),
        players_bought=pl.col("bought").sum().cast(pl.Int32),
        players_saved=pl.col("saved").sum().cast(pl.Int32),
    )
    t = t.with_columns(
        equipment_avg=(pl.col("equipment_total") / pl.col("players")).round(0),
        spent_avg=(pl.col("spent_total") / pl.col("players")).round(0),
        left_avg=(pl.col("left_total") / pl.col("players")).round(0),
    )
    kinds = pistol_and_bonus(rounds, cfg.bonus_rounds_after_pistol_win)
    t = t.join(kinds, on=["match_id", "round_num", "team_key"], how="left")
    t = t.with_columns(
        buy_type=pl.when(pl.col("kind").is_not_null())
        .then(pl.col("kind"))
        .when(pl.col("equipment_avg") >= cfg.full_buy_from)
        .then(pl.lit("full_buy"))
        .when(pl.col("spent_avg") < cfg.full_eco_spent_below)
        .then(pl.lit("full_eco"))
        .when(pl.col("left_avg") <= cfg.force_left_max)
        .then(pl.lit("force"))
        .when(pl.col("equipment_avg") < cfg.semi_eco_below)
        .then(pl.lit("semi_eco"))
        .otherwise(pl.lit("half_buy")),
    ).with_columns(
        mixed_buy=(pl.col("players_bought") > 0)
        & (pl.col("players_saved") > 0)
        & ~pl.col("buy_type").is_in(["pistol", "bonus"]),
    )
    opp = t.select(
        "match_id",
        "round_num",
        team_key=pl.when(pl.col("team_key") == "A").then(pl.lit("B")).otherwise(pl.lit("A")),
        opp_buy_type=pl.col("buy_type"),
        opp_equipment_avg=pl.col("equipment_avg"),
    )
    t = t.join(opp, on=["match_id", "round_num", "team_key"], how="left").with_columns(
        matchup=pl.concat_str(pl.col("buy_type"), pl.lit(" vs "), pl.col("opp_buy_type").fill_null("?"))
    )
    return t.drop("kind").sort("match_id", "round_num", "team_key")
