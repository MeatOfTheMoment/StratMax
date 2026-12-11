"""Fights by zone, and fights at low-contrast spots against the rest of the map (Phase 3b vision check, D-059).

A fight won is an enemy kill by the player, a fight lost is the player's death to an enemy. The player's zone is the
one at their nearest earlier position sample (every 0.25 s). Low-contrast spots are a per-map data list
(`mapdata/<map>/low_contrast.yaml`) marked by the owner; nothing here judges colours itself.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import polars as pl

KEYS = ["match_id", "round_num"]


def player_fights(kills: pl.DataFrame, player_rounds: pl.DataFrame, sid: int) -> pl.DataFrame:
    """match_id, round_num, tick, steamid, won for one player's fights against enemies (server slays removed)."""
    team = player_rounds.select(*KEYS, pl.col("steamid").cast(pl.UInt64), "team_key")
    k = (
        kills.select(
            *KEYS, "tick", pl.col("attacker_steamid").cast(pl.UInt64), pl.col("victim_steamid").cast(pl.UInt64)
        )
        .join(
            team.rename({"steamid": "attacker_steamid", "team_key": "at"}), on=[*KEYS, "attacker_steamid"], how="left"
        )
        .join(team.rename({"steamid": "victim_steamid", "team_key": "vt"}), on=[*KEYS, "victim_steamid"], how="left")
        .filter(pl.col("at").is_not_null() & pl.col("vt").is_not_null() & (pl.col("at") != pl.col("vt")))
    )
    won = k.filter(pl.col("attacker_steamid") == sid).select(*KEYS, "tick", won=pl.lit(True))
    lost = k.filter(pl.col("victim_steamid") == sid).select(*KEYS, "tick", won=pl.lit(False))
    return pl.concat([won, lost]).with_columns(steamid=pl.lit(sid, dtype=pl.UInt64))


def with_zone(fights: pl.DataFrame, zs: pl.DataFrame) -> pl.DataFrame:
    """Fights with the player's zone at the nearest earlier position sample of the same round."""
    if fights.height == 0 or zs.height == 0:
        return fights.with_columns(zone=pl.lit(None, dtype=pl.String))
    z = zs.select(
        "match_id",
        pl.col("round_num").cast(pl.Int64),
        pl.col("steamid").cast(pl.UInt64),
        ztick=pl.col("tick"),
        zone="zone",
    ).sort("ztick")
    return (
        fights.with_columns(pl.col("round_num").cast(pl.Int64))
        .sort("tick")
        .join_asof(
            z,
            left_on="tick",
            right_on="ztick",
            by=["match_id", "round_num", "steamid"],
            strategy="backward",
            check_sortedness=False,
        )
        .drop("ztick")
    )


def rate(df: pl.DataFrame, level: Callable[[str, int], str]) -> dict[str, Any]:
    n = df.height
    won = int(df["won"].sum()) if n else 0
    return {
        "fights": n,
        "won": won,
        "win_pct": round(won / n * 100, 1) if n else None,
        "confidence": level("events", n),
    }


def compare_spots(fz: pl.DataFrame, spots: set[str], level: Callable[[str, int], str]) -> dict[str, Any]:
    """Fight win rate at the marked spots vs everywhere else, plus a per-spot breakdown."""
    at = fz.filter(pl.col("zone").is_in(sorted(spots)))
    rest = fz.filter(~pl.col("zone").is_in(sorted(spots)) | pl.col("zone").is_null())
    per = [
        {
            "zone": z,
            **rate(at.filter(pl.col("zone") == z), level),
            "fights_in": fight_rows(at.filter(pl.col("zone") == z)),
        }
        for z in sorted(spots)
        if at.filter(pl.col("zone") == z).height
    ]
    return {"at_low_contrast_spots": rate(at, level), "elsewhere": rate(rest, level), "by_spot": per}


def fight_rows(df: pl.DataFrame) -> list[dict[str, Any]]:
    """The fights themselves, so every number can be traced to its rounds: match, round, side, opponent, result and
    seconds after freeze end (whichever of these columns the frame has)."""
    rows = []
    for r in df.sort("match_id", "round_num", "tick").to_dicts():
        d: dict[str, Any] = {"match_id": r["match_id"], "round": int(r["round_num"])}
        if r.get("side") is not None:
            d["side"] = r["side"]
        if r.get("opponent") is not None:
            d["opponent"] = r["opponent"]
        d["result"] = "won" if r["won"] else "lost"
        if r.get("seconds") is not None:
            d["seconds_after_freeze_end"] = round(float(r["seconds"]), 1)
        rows.append(d)
    return rows


def by_zone(
    fz: pl.DataFrame,
    level: Callable[[str, int], str],
    min_fights: int = 3,
    zones: set[str] | None = None,
    with_fights: bool = True,
) -> list[dict[str, Any]]:
    """Fight win rate per zone (zones with at least `min_fights`, or exactly `zones` when given), each with the list
    of fights and the rounds they came from."""
    out = []
    for (zone,), g in fz.filter(pl.col("zone").is_not_null()).group_by(["zone"]):
        if zones is not None and zone not in zones:
            continue
        if zones is None and g.height < min_fights:
            continue
        row = {"zone": zone, **rate(g, level)}
        if with_fights:
            row["rounds"] = g.select("match_id", "round_num").n_unique()
            row["fights_in"] = fight_rows(g)
        out.append(row)
    return sorted(out, key=lambda r: (-r["fights"], r["zone"]))


__all__ = ["by_zone", "compare_spots", "fight_rows", "player_fights", "rate", "with_zone"]
