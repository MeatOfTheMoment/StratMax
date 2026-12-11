"""Timing patterns: when players reach zones, throw utility and make first contact (seconds after freeze end).

Every summary reports the median, the spread (25th-75th percentile), the number of rounds measured (n) and a
confidence level, so thin results are flagged instead of hidden.
"""

from __future__ import annotations

import polars as pl

from stratmax.maps.zones import ZoneMap
from stratmax.settings.analysis import Thresholds

KEYS = ["match_id", "round_num"]
THROW_NOTE = (
    "first_throw = the first grenade of that type in a round; every_throw = all throws together, so its median is NOT "
    "when the first one goes out"
)


def live_zone_samples(
    samples: pl.DataFrame, rounds: pl.DataFrame, tick_rates: pl.DataFrame, zones: dict[str, ZoneMap], maps: pl.DataFrame
) -> pl.DataFrame:
    """Position samples during live play (freeze end to round end) with `seconds` and a `zone`.

    `zones` maps map_name -> ZoneMap; `maps` has match_id, map_name. Empty place names (mid-air) take the player's
    previous place in the round."""
    if samples.height == 0:
        return samples
    s = (
        samples.join(rounds.select(*KEYS, "freeze_end_tick", "end_tick"), on=KEYS)
        .filter((pl.col("tick") >= pl.col("freeze_end_tick")) & (pl.col("tick") <= pl.col("end_tick")))
        .join(tick_rates, on="match_id", how="left")
        .with_columns(seconds=(pl.col("tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate"))
        .sort("match_id", "round_num", "steamid", "tick")
        .with_columns(
            last_place_name=pl.when(pl.col("last_place_name") == "").then(None).otherwise(pl.col("last_place_name"))
        )
        .with_columns(pl.col("last_place_name").forward_fill().over(["match_id", "round_num", "steamid"]))
        .join(maps.select("match_id", "map_name"), on="match_id", how="left")
    )
    parts = []
    for map_name, part in s.partition_by("map_name", as_dict=True).items():
        zm = zones[map_name[0] if isinstance(map_name, tuple) else map_name]
        parts.append(zm.assign(part))
    return pl.concat(parts) if parts else s


def zone_entries(zs: pl.DataFrame) -> pl.DataFrame:
    """First time each player reached each zone in each round."""
    return (
        zs.filter(pl.col("zone").is_not_null()).group_by(*KEYS, "steamid", "zone").agg(seconds=pl.col("seconds").min())
    )


def throws_in_play(
    throws: pl.DataFrame, rounds: pl.DataFrame, tick_rates: pl.DataFrame, zs: pl.DataFrame | None = None
) -> pl.DataFrame:
    """Grenade throws with `seconds` after freeze end and the thrower's zone (from the nearest earlier sample)."""
    t = (
        throws.join(rounds.select(*KEYS, "freeze_end_tick", "end_tick"), on=KEYS)
        .join(tick_rates, on="match_id", how="left")
        .with_columns(
            seconds=(pl.col("tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate"),
            steamid=pl.col("thrower_steamid").cast(pl.UInt64),
        )
    )
    if zs is not None and zs.height:
        z = zs.select("match_id", "steamid", pl.col("tick").alias("ztick"), "zone").sort("ztick")
        t = (
            t.sort("tick")
            .join_asof(
                z,
                left_on="tick",
                right_on="ztick",
                by=["match_id", "steamid"],
                strategy="backward",
                check_sortedness=False,
            )
            .drop("ztick")
        )
    return t


def first_throws(throws: pl.DataFrame, by: list[str]) -> pl.DataFrame:
    """The first throw of each grenade type per round and `by` (a team: [], a player: ["steamid"]), live play only.

    `throws` comes from `throws_in_play`. A team's value is its first throw of the round, not the median of all its
    throws, which says when utility is thrown on the whole (D-097)."""
    live = throws.filter((pl.col("tick") >= pl.col("freeze_end_tick")) & (pl.col("tick") <= pl.col("end_tick")))
    return live.group_by(*KEYS, *by, "type").agg(seconds=pl.col("seconds").min(), thrown=pl.len())


def summarize_first_throws(first: pl.DataFrame, n_rounds: int, thresholds: Thresholds) -> list[dict]:
    """Per type: median first throw (over rounds with one), in how many of `n_rounds`, and throws per round."""
    counts = {r["type"]: r for r in first.group_by("type").agg(pl.col("thrown").sum(), rounds=pl.len()).to_dicts()}
    out = []
    for r in summarize(first, ["type"], "seconds", thresholds).to_dicts():
        c = counts[r["type"]]
        out.append(
            {
                **r,
                "rounds": n_rounds,
                "thrown_in_share": round(c["rounds"] / n_rounds, 3) if n_rounds else None,
                "throws_per_round": round(c["thrown"] / n_rounds, 2) if n_rounds else None,
            }
        )
    return out


def flash_before_contact(first: pl.DataFrame, contacts: pl.DataFrame, by: list[str], thresholds: Thresholds) -> dict:
    """In how many rounds with a first contact a flash was thrown before it. `contacts`: one row per round (and `by`)
    with first_contact_s; rounds without a contact don't count, rounds without a flash count as "no"."""
    c = contacts.filter(pl.col("first_contact_s").is_not_null())
    f = first.filter(pl.col("type") == "flashbang").select(*KEYS, *by, flash_s="seconds")
    j = c.join(f, on=[*KEYS, *by], how="left")
    n, yes = j.height, j.filter(pl.col("flash_s") < pl.col("first_contact_s")).height
    return {
        "rounds_with_contact": n,
        "flash_first": yes,
        "share": round(yes / n, 3) if n else None,
        "confidence": thresholds.level(n),
    }


def first_contacts(
    damages: pl.DataFrame, player_rounds: pl.DataFrame, rounds: pl.DataFrame, tick_rates: pl.DataFrame
) -> pl.DataFrame:
    """Per player-round: seconds to the player's first enemy damage dealt or taken, and whether that was their
    team's first contact of the round (the team's earliest enemy damage dealt or taken)."""
    enemy = damages.filter(
        pl.col("attacker_steamid").is_not_null() & (pl.col("attacker_side") != pl.col("victim_side"))
    )
    dealt = enemy.select(*KEYS, "tick", steamid=pl.col("attacker_steamid"))
    taken = enemy.select(*KEYS, "tick", steamid=pl.col("victim_steamid"))
    ev = pl.concat([dealt, taken]).with_columns(pl.col("steamid").cast(pl.UInt64))
    pr = player_rounds.select(*KEYS, "steamid", "team_key")
    first = ev.group_by(*KEYS, "steamid").agg(first_tick=pl.col("tick").min())
    out = (
        pr.join(first, on=[*KEYS, "steamid"], how="left")
        .join(rounds.select(*KEYS, "freeze_end_tick", "end_tick"), on=KEYS)
        .join(tick_rates, on="match_id", how="left")
    )
    team_first = out.group_by(*KEYS, "team_key").agg(team_first_tick=pl.col("first_tick").min())
    out = out.join(team_first, on=[*KEYS, "team_key"], how="left").with_columns(
        first_contact_s=pl.when(pl.col("first_tick") <= pl.col("end_tick"))
        .then((pl.col("first_tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate"))
        .otherwise(None),
        team_first_contact=(pl.col("first_tick") == pl.col("team_first_tick")).fill_null(False),
    )
    return out.select(*KEYS, "steamid", "first_contact_s", "team_first_contact")


def summarize(df: pl.DataFrame, by: list[str], value: str, thresholds: Thresholds) -> pl.DataFrame:
    """Median, 25th/75th percentile and n of `value` per group, with a confidence level."""
    if df.height == 0:
        return pl.DataFrame(
            schema={
                **{b: df.schema.get(b, pl.String) for b in by},
                "median": pl.Float64,
                "p25": pl.Float64,
                "p75": pl.Float64,
                "n": pl.UInt32,
                "confidence": pl.String,
            }
        )
    g = (
        df.filter(pl.col(value).is_not_null())
        .group_by(by)
        .agg(
            median=pl.col(value).median(),
            p25=pl.col(value).quantile(0.25, interpolation="linear"),
            p75=pl.col(value).quantile(0.75, interpolation="linear"),
            n=pl.len(),
        )
    )
    return g.with_columns(
        confidence=pl.col("n").map_elements(lambda n: thresholds.level(int(n)), return_dtype=pl.String)
    ).sort(["median", *by], nulls_last=True)  # ties: by group name (D-150)
