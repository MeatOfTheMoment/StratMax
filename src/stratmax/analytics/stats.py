"""Player statistics.

Definitions follow awpy's documented ones (docs/DECISIONS.md D-033) so results can be checked against awpy on demos
without a backup restore: enemy kills only, damage capped at the victim's previous health, assists include
teammates whose flash is still blinding the victim, a trade is a revenge kill within 5.25 s (awpy's flags), a clutch
starts when a player becomes the last survivor of their side with an opponent alive.

Everything is built from one row per player-round ("facts"); any split (map, side, buy type, match type, match) is
a filter on those rows followed by `aggregate`.
"""

from __future__ import annotations

import polars as pl

from stratmax.settings.analysis import Rating

UTILITY_DAMAGE_WEAPONS = ("hegrenade", "inferno", "molotov", "incgrenade", "incendiary")
KEYS = ["match_id", "round_num"]


def capped_damage(damages: pl.DataFrame) -> pl.DataFrame:
    """Each hit capped at the victim's previous health in the round (100 for the first hit). All hits, including
    team and world damage, update the health; the caller decides which hits count."""
    d = damages.with_row_index("_ord").sort("match_id", "round_num", "victim_steamid", "tick", "_ord")
    prev = pl.col("health_post").shift(1).over(["match_id", "round_num", "victim_steamid"]).fill_null(100)
    return d.with_columns(
        capped=pl.min_horizontal(pl.col("dmg_health").cast(pl.Int64), prev.cast(pl.Int64)).clip(lower_bound=0)
    )


def _enemy(df: pl.DataFrame, a: str = "attacker", v: str = "victim") -> pl.Expr:
    return (
        pl.col(f"{a}_steamid").is_not_null()
        & (pl.col(f"{a}_steamid") != pl.col(f"{v}_steamid"))
        & (pl.col(f"{a}_side") != pl.col(f"{v}_side"))
    )


def kill_assists(kills: pl.DataFrame, blinds: pl.DataFrame, tick_rates: pl.DataFrame) -> pl.DataFrame:
    """One row per (kill, assisting player) with `flash`. Kills need a `_kid` column."""
    ek = kills.filter(_enemy(kills))
    rec = ek.filter(
        pl.col("assister_steamid").is_not_null()
        & (pl.col("assister_side") == pl.col("attacker_side"))
        & (pl.col("assister_steamid") != pl.col("attacker_steamid"))
    ).select("_kid", *KEYS, steamid=pl.col("assister_steamid"), flash=pl.col("assist_flash").fill_null(False))
    if blinds.height:
        b = blinds.join(tick_rates, on="match_id", how="left").select(
            *KEYS,
            "victim_steamid",
            flasher=pl.col("attacker_steamid"),
            flasher_side=pl.col("attacker_side"),
            b_tick=pl.col("tick"),
            b_end=pl.col("tick") + (pl.col("duration") * pl.col("tick_rate")),
        )
        bl = (
            ek.select("_kid", *KEYS, "victim_steamid", "attacker_steamid", "attacker_side", "tick")
            .join(b, on=[*KEYS, "victim_steamid"])
            .filter(
                (pl.col("flasher_side") == pl.col("attacker_side"))
                & (pl.col("flasher") != pl.col("attacker_steamid"))
                & (pl.col("b_tick") <= pl.col("tick"))
                & (pl.col("tick") <= pl.col("b_end"))
            )
            .select("_kid", *KEYS, steamid=pl.col("flasher"), flash=pl.lit(True))
        )
        rec = pl.concat([rec, bl])
    return rec.group_by("_kid", *KEYS, "steamid").agg(pl.col("flash").any())


def clutches(player_rounds: pl.DataFrame, kills: pl.DataFrame, rounds: pl.DataFrame) -> pl.DataFrame:
    """(match_id, round_num, steamid, clutch_vs, clutch_won) for each clutch situation."""
    roster: dict[tuple, dict[str, set[int]]] = {}
    team_of: dict[tuple, dict[str, str]] = {}
    for mid, rn, sid, side, tk in player_rounds.select(*KEYS, "steamid", "side", "team_key").iter_rows():
        roster.setdefault((mid, rn), {"T": set(), "CT": set()})[side].add(int(sid))
        team_of.setdefault((mid, rn), {})[side] = tk
    info = {(m, r): (e, w) for m, r, e, w in rounds.select(*KEYS, "end_tick", "winner_team_key").iter_rows()}
    by_round: dict[tuple, list] = {}
    side_name = {"terrorist": "T", "counter-terrorist": "CT"}
    for mid, rn, tick, vid, vside in (
        kills.sort("tick").select(*KEYS, "tick", "victim_steamid", "victim_side").iter_rows()
    ):
        by_round.setdefault((mid, rn), []).append((tick, vid, side_name.get(vside)))
    rows = []
    for key, sides in roster.items():
        if key not in info:
            continue
        end_tick, winner = info[key]
        alive = {s: set(p) for s, p in sides.items()}
        done = {"T": False, "CT": False}
        for tick, vid, vside in by_round.get(key, []):
            if tick > end_tick:
                break
            if vside in alive:
                alive[vside].discard(int(vid) if vid is not None else -1)
            for s, other in (("T", "CT"), ("CT", "T")):
                if not done[s] and len(sides[s]) > 1 and len(alive[s]) == 1 and alive[other]:
                    (pid,) = alive[s]
                    done[s] = True
                    rows.append((key[0], key[1], pid, len(alive[other]), team_of[key].get(s) == winner))
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int32,
            "steamid": pl.UInt64,
            "clutch_vs": pl.Int32,
            "clutch_won": pl.Boolean,
        },
        orient="row",
    )


def mark_match_end_deaths(kills: pl.DataFrame, rounds: pl.DataFrame) -> pl.DataFrame:
    """Mark as `server_slay` the "world" self-deaths after the end of the match's last round (D-152).

    FACEIT removes the players through the world when the match is over, a few at a time, so the D-034 rule (4 or
    more on one tick) misses most of them. A "world" death with no other attacker after the last counted round's
    end_tick is such a removal: it is not a death. The rows stay (the replay and round timeline show them); only
    the counts leave them out. Works on one match or many (per match_id when both frames have one).
    """
    if kills.height == 0 or rounds.height == 0 or "end_tick" not in rounds.columns:
        return kills
    by = ["match_id"] if "match_id" in kills.columns and "match_id" in rounds.columns else []
    if by:
        last = rounds.group_by(by).agg(_last_end=pl.col("end_tick").max())
        k = kills.join(last, on=by, how="left")
    else:
        k = kills.with_columns(_last_end=pl.lit(rounds["end_tick"].max()))
    world_self = (pl.col("weapon") == "world") & (
        pl.col("attacker_steamid").is_null() | (pl.col("attacker_steamid") == pl.col("victim_steamid"))
    )
    end = (world_self & (pl.col("tick") > pl.col("_last_end"))).fill_null(False)
    slay = pl.col("server_slay").fill_null(False) if "server_slay" in k.columns else pl.lit(False)
    return k.with_columns(server_slay=slay | end).drop("_last_end")


def without_server_slays(kills: pl.DataFrame) -> pl.DataFrame:
    """Drop deaths marked at ingest as the server removing players (backup restore, match end; D-034)."""
    if "server_slay" in kills.columns:
        return kills.filter(~pl.col("server_slay").fill_null(False))
    return kills


def player_round_facts(
    player_rounds: pl.DataFrame,
    rounds: pl.DataFrame,
    kills: pl.DataFrame,
    damages: pl.DataFrame,
    blinds: pl.DataFrame,
    throws: pl.DataFrame,
    tick_rates: pl.DataFrame,
) -> pl.DataFrame:
    """One row per (match_id, round_num, steamid) with everything the stats need."""
    pr = (
        player_rounds.select(*KEYS, "steamid", "side", "team_key")
        .join(rounds.select(*KEYS, "winner_team_key", "freeze_end_tick", "end_tick"), on=KEYS)
        .join(tick_rates, on="match_id", how="left")
    )
    kills = without_server_slays(kills)
    k = kills.with_row_index("_kid")
    ek = k.filter(_enemy(k))
    kc = ek.group_by(*KEYS, steamid=pl.col("attacker_steamid")).agg(
        kills=pl.len(), hs_kills=pl.col("headshot").sum(), trade_kills=pl.col("is_trade").sum()
    )
    dc = (
        k.filter(pl.col("victim_steamid").is_not_null())
        .group_by(*KEYS, steamid=pl.col("victim_steamid"))
        .agg(deaths=pl.len(), traded_deaths=pl.col("victim_traded").sum(), death_tick=pl.col("tick").min())
    )
    first = ek.sort("tick", "_kid").group_by(KEYS, maintain_order=True).first()
    ok = first.select(*KEYS, steamid=pl.col("attacker_steamid"), opening_kill=pl.lit(1))
    od = first.select(*KEYS, steamid=pl.col("victim_steamid"), opening_death=pl.lit(1))
    asst = (
        kill_assists(k, blinds, tick_rates)
        .group_by(*KEYS, "steamid")
        .agg(assists=pl.len(), flash_assists=pl.col("flash").sum())
    )
    dmg = capped_damage(damages)
    ed = dmg.filter(_enemy(dmg))
    dd = ed.group_by(*KEYS, steamid=pl.col("attacker_steamid")).agg(
        damage=pl.col("capped").sum(),
        utility_damage=pl.col("capped").filter(pl.col("weapon").is_in(UTILITY_DAMAGE_WEAPONS)).sum(),
    )
    bf = blinds.filter(_enemy(blinds)) if blinds.height else blinds
    fl = (
        bf.group_by(*KEYS, steamid=pl.col("attacker_steamid")).agg(
            enemies_flashed=pl.len(), flash_duration=pl.col("duration").sum()
        )
        if bf.height
        else None
    )
    ft = (
        throws.filter(pl.col("type") == "flashbang")
        .group_by(*KEYS, steamid=pl.col("thrower_steamid"))
        .agg(flashes_thrown=pl.len())
        if throws.height
        else None
    )
    cl = clutches(player_rounds, kills, rounds)

    out = pr
    for part in (kc, dc, ok, od, asst, dd, fl, ft, cl):
        if part is not None and part.height:
            part = part.with_columns(pl.col("steamid").cast(pl.UInt64))
            out = out.join(part, on=[*KEYS, "steamid"], how="left")
    ints = [
        "kills",
        "hs_kills",
        "trade_kills",
        "deaths",
        "traded_deaths",
        "opening_kill",
        "opening_death",
        "assists",
        "flash_assists",
        "damage",
        "utility_damage",
        "enemies_flashed",
        "flashes_thrown",
    ]
    for c in [*ints, "flash_duration", "death_tick", "clutch_vs", "clutch_won"]:
        if c not in out.columns:
            out = out.with_columns(pl.lit(None).alias(c))
    out = out.with_columns([pl.col(c).fill_null(0).cast(pl.Int64) for c in ints]).with_columns(
        flash_duration=pl.col("flash_duration").fill_null(0.0).cast(pl.Float64),
        survived=pl.col("deaths") == 0,
        won_round=pl.col("team_key") == pl.col("winner_team_key"),
        death_seconds=pl.when(pl.col("death_tick") <= pl.col("end_tick"))
        .then((pl.col("death_tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate"))
        .otherwise(None),
    )
    return out.with_columns(
        kast=(pl.col("kills") > 0) | (pl.col("assists") > 0) | pl.col("survived") | (pl.col("traded_deaths") > 0)
    ).drop("death_tick", "winner_team_key")


def aggregate(facts: pl.DataFrame, rating: Rating, by: tuple[str, ...] = ("steamid",)) -> pl.DataFrame:
    """Sum player-round facts into stats (one row per group)."""
    g = facts.group_by(list(by)).agg(
        rounds=pl.len(),
        matches=pl.col("match_id").n_unique(),
        kills=pl.col("kills").sum(),
        deaths=pl.col("deaths").sum(),
        assists=pl.col("assists").sum(),
        flash_assists=pl.col("flash_assists").sum(),
        hs_kills=pl.col("hs_kills").sum(),
        damage=pl.col("damage").sum(),
        kast_rounds=pl.col("kast").sum(),
        opening_kills=pl.col("opening_kill").sum(),
        opening_deaths=pl.col("opening_death").sum(),
        trade_kills=pl.col("trade_kills").sum(),
        traded_deaths=pl.col("traded_deaths").sum(),
        multikill_2k=(pl.col("kills") == 2).sum(),
        multikill_3k=(pl.col("kills") == 3).sum(),
        multikill_4k=(pl.col("kills") == 4).sum(),
        multikill_5k=(pl.col("kills") >= 5).sum(),
        clutches_played=pl.col("clutch_vs").is_not_null().sum(),
        clutches_won=pl.col("clutch_won").fill_null(False).sum(),
        **{f"clutch_1v{i}_played": (pl.col("clutch_vs") == i).sum() for i in range(1, 6)},
        **{f"clutch_1v{i}_won": ((pl.col("clutch_vs") == i) & pl.col("clutch_won")).sum() for i in range(1, 6)},
        utility_damage=pl.col("utility_damage").sum(),
        enemies_flashed=pl.col("enemies_flashed").sum(),
        flash_duration=pl.col("flash_duration").sum(),
        flashes_thrown=pl.col("flashes_thrown").sum(),
        time_to_death_median=pl.col("death_seconds").median(),
        deaths_timed=pl.col("death_seconds").is_not_null().sum(),
        rounds_won=pl.col("won_round").sum(),
    )
    r = pl.col("rounds")
    g = g.with_columns(
        kd=pl.when(pl.col("deaths") > 0).then(pl.col("kills") / pl.col("deaths")).otherwise(None),
        kpr=pl.col("kills") / r,
        dpr=pl.col("deaths") / r,
        apr=pl.col("assists") / r,
        adr=pl.col("damage") / r,
        kast=pl.col("kast_rounds") / r * 100,
        headshot_pct=pl.when(pl.col("kills") > 0).then(pl.col("hs_kills") / pl.col("kills") * 100).otherwise(0.0),
        opening_attempts=pl.col("opening_kills") + pl.col("opening_deaths"),
        utility_damage_per_round=pl.col("utility_damage") / r,
    ).with_columns(
        opening_win_pct=pl.when(pl.col("opening_attempts") > 0)
        .then(pl.col("opening_kills") / pl.col("opening_attempts") * 100)
        .otherwise(None),
        clutch_win_pct=pl.when(pl.col("clutches_played") > 0)
        .then(pl.col("clutches_won") / pl.col("clutches_played") * 100)
        .otherwise(None),
        impact=rating.impact_kpr * pl.col("kpr") + rating.impact_apr * pl.col("apr") + rating.impact_const,
    )
    return g.with_columns(
        sm_rating=rating.kast * pl.col("kast")
        + rating.kpr * pl.col("kpr")
        + rating.dpr * pl.col("dpr")
        + rating.impact * pl.col("impact")
        + rating.adr * pl.col("adr")
        + rating.const
    )
