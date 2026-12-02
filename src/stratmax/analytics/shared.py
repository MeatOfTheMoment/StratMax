"""Shared history (Phase 7a): how one player and his teammates played together, from rounds on the same team.

Everything here only describes rounds in which both were on the same team; results are observations with n.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from stratmax.analytics.stats import kill_assists, without_server_slays

KEYS = ["match_id", "round_num"]


def shared_rounds(player_rounds: pl.DataFrame, sid: int, mates: list[int]) -> pl.DataFrame:
    """One row per round and teammate: match_id, round_num, team_key, side, mate."""
    cols = [*KEYS, "team_key", "side"]
    me = player_rounds.filter(pl.col("steamid") == sid).select(cols)
    them = player_rounds.filter(pl.col("steamid").is_in(mates) & (pl.col("steamid") != sid)).select(
        *KEYS, "team_key", mate=pl.col("steamid")
    )
    return me.join(them, on=[*KEYS, "team_key"]).sort(*KEYS, "mate")


def _deaths(kills: pl.DataFrame) -> pl.DataFrame:
    """Deaths to an enemy: who died, to whom, when."""
    return without_server_slays(kills).filter(
        pl.col("attacker_steamid").is_not_null() & (pl.col("attacker_side") != pl.col("victim_side"))
    )


def trades(kills: pl.DataFrame, shared: pl.DataFrame, sid: int, tick_rates: pl.DataFrame, window_s: float) -> dict:
    """mate -> how often each avenged the other: the killer of one was killed by the other within `window_s`.

    `deaths` counts only deaths while the other one was still alive (a dead teammate can't trade)."""
    k = _deaths(kills).join(tick_rates, on="match_id", how="left")
    first_death = without_server_slays(kills).group_by(*KEYS, "victim_steamid").agg(died=pl.col("tick").min())

    def one_way(victim: str, avenger: str) -> pl.DataFrame:
        pairs = shared.with_columns(me=pl.lit(sid, dtype=pl.UInt64)).select(
            *KEYS, "mate", victim=pl.col(victim), avenger=pl.col(avenger)
        )
        d = pairs.join(
            k.select(*KEYS, "tick", "tick_rate", victim="victim_steamid", killer="attacker_steamid"),
            on=[*KEYS, "victim"],
        )
        d = d.join(first_death.rename({"victim_steamid": "avenger"}), on=[*KEYS, "avenger"], how="left").filter(
            pl.col("died").is_null() | (pl.col("died") > pl.col("tick"))
        )
        rev = k.select(*KEYS, avenger="attacker_steamid", killer="victim_steamid", rev_tick="tick")
        d = d.join(rev, on=[*KEYS, "avenger", "killer"], how="left").with_columns(
            traded=(
                (pl.col("rev_tick") > pl.col("tick"))
                & (pl.col("rev_tick") - pl.col("tick") <= window_s * pl.col("tick_rate"))
            ).fill_null(False)
        )
        return d.group_by("mate").agg(deaths=pl.len(), traded=pl.col("traded").sum())

    out: dict[int, dict[str, dict[str, int]]] = {}
    for key, victim, avenger in (("player_traded_mate", "mate", "me"), ("mate_traded_player", "me", "mate")):
        for mate, deaths, traded in one_way(victim, avenger).iter_rows():
            out.setdefault(int(mate), {})[key] = {"deaths": int(deaths), "traded": int(traded)}
    return out


def flash_help(kills: pl.DataFrame, blinds: pl.DataFrame, shared: pl.DataFrame, sid: int, tick_rates: pl.DataFrame):
    """mate -> flash assists for each other (a flash that blinded the victim of the other's kill)."""
    out: dict[int, dict[str, int]] = {}
    k = without_server_slays(kills).with_row_index("_kid")
    assists = kill_assists(k, blinds, tick_rates).filter(pl.col("flash")) if k.height else pl.DataFrame()
    if assists.height == 0:
        return out
    a = assists.join(k.select("_kid", killer="attacker_steamid"), on="_kid")
    for key, who, for_whom in (("player_for_mate", "me", "mate"), ("mate_for_player", "mate", "me")):
        pairs = shared.with_columns(me=pl.lit(sid, dtype=pl.UInt64)).select(
            *KEYS, "mate", steamid=pl.col(who), killer=pl.col(for_whom)
        )
        for mate, n in pairs.join(a, on=[*KEYS, "steamid", "killer"]).group_by("mate").len().iter_rows():
            out.setdefault(int(mate), {})[key] = int(n)
    return out


def team_flashes(blinds: pl.DataFrame, shared: pl.DataFrame, sid: int, min_s: float) -> dict[int, dict[str, int]]:
    """mate -> how often one blinded the other for at least `min_s` seconds."""
    out: dict[int, dict[str, int]] = {}
    if blinds.height == 0:
        return out
    b = blinds.filter(pl.col("duration") >= min_s)
    for key, who, whom in (("player_blinded_mate", "me", "mate"), ("mate_blinded_player", "mate", "me")):
        pairs = shared.with_columns(me=pl.lit(sid, dtype=pl.UInt64)).select(
            *KEYS, "mate", attacker_steamid=pl.col(who), victim_steamid=pl.col(whom)
        )
        for mate, n in (
            pairs.join(b, on=[*KEYS, "attacker_steamid", "victim_steamid"]).group_by("mate").len().iter_rows()
        ):
            out.setdefault(int(mate), {})[key] = int(n)
    return out


def spacing(positions: pl.DataFrame, shared: pl.DataFrame, sid: int, rounds: pl.DataFrame, near: float) -> dict:
    """mate -> distance between the two while both were alive in live play: median and share within `near` units."""
    out: dict[int, dict[str, Any]] = {}
    if positions.height == 0 or shared.height == 0:
        return out
    live = (
        positions.filter(pl.col("health") > 0)
        .join(rounds.select(*KEYS, "freeze_end_tick", "end_tick"), on=KEYS)
        .filter((pl.col("tick") >= pl.col("freeze_end_tick")) & (pl.col("tick") <= pl.col("end_tick")))
        .select(*KEYS, "tick", "steamid", "x", "y", "z")
    )
    me = live.filter(pl.col("steamid") == sid).drop("steamid")
    them = live.rename({"steamid": "mate", "x": "mx", "y": "my", "z": "mz"})
    d = (
        shared.select(*KEYS, "mate")
        .join(me, on=KEYS)
        .join(them, on=[*KEYS, "mate", "tick"])
        .with_columns(
            dist=(
                (pl.col("x") - pl.col("mx")) ** 2
                + (pl.col("y") - pl.col("my")) ** 2
                + (pl.col("z") - pl.col("mz")) ** 2
            ).sqrt()
        )
    )
    g = d.group_by("mate").agg(
        median=pl.col("dist").median(),
        near=(pl.col("dist") <= near).mean(),
        rounds=pl.struct(KEYS).n_unique(),
    )
    for r in g.to_dicts():
        out[int(r["mate"])] = {
            "median_distance": round(float(r["median"])),
            "share_of_time_within_trade_range": round(float(r["near"]), 3),
            "rounds": int(r["rounds"]),
        }
    return out


def round_results(shared: pl.DataFrame, rounds: pl.DataFrame) -> pl.DataFrame:
    """Per teammate and side: rounds together and rounds won."""
    s = shared.join(rounds.select(*KEYS, "winner_team_key"), on=KEYS)
    return (
        s.group_by("mate", "side")
        .agg(rounds=pl.len(), won=(pl.col("team_key") == pl.col("winner_team_key")).sum())
        .sort("mate", "side")
    )
