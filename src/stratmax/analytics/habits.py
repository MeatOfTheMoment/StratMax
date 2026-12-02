"""First habit metrics: where players spend their rounds, where they set up, how they use utility, and whether
they tend to take the opening duel. All shares come with the number of rounds they are based on."""

from __future__ import annotations

import polars as pl

from stratmax.settings.analysis import Tendencies

KEYS = ["match_id", "round_num"]


def zone_time_shares(zs: pl.DataFrame, by: list[str]) -> pl.DataFrame:
    """Share of a player's live, alive time spent in each zone (samples are evenly spaced, so counts = time)."""
    z = zs.filter(pl.col("zone").is_not_null())
    g = z.group_by([*by, "zone"]).agg(samples=pl.len(), rounds=pl.struct(KEYS).n_unique())
    return g.with_columns(share=pl.col("samples") / pl.col("samples").sum().over(by)).sort(
        [*by, "share"], descending=[False] * len(by) + [True]
    )


def setup_positions(zs: pl.DataFrame, setup_seconds: float, by: list[str]) -> pl.DataFrame:
    """Zone each player was in `setup_seconds` after freeze end (first sample at or after that time, if alive),
    as a share of the rounds where the player was still alive then."""
    at = (
        zs.filter((pl.col("seconds") >= setup_seconds) & pl.col("zone").is_not_null())
        .sort("tick")
        .group_by(*KEYS, "steamid", maintain_order=True)
        .first()
    )
    if "side" not in at.columns and "side" in by:
        raise ValueError("samples need a side column to split by side")
    g = at.group_by([*by, "zone"]).agg(rounds=pl.len())
    return g.with_columns(
        share=pl.col("rounds") / pl.col("rounds").sum().over(by), of_rounds=pl.col("rounds").sum().over(by)
    ).sort([*by, "share"], descending=[False] * len(by) + [True])


def utility_usage(throws: pl.DataFrame, rounds_played: int, by: list[str]) -> pl.DataFrame:
    """Per grenade type: count, per round, median throw time, and the most common zones thrown from."""
    if throws.height == 0:
        return pl.DataFrame()
    g = throws.group_by([*by, "type"]).agg(
        thrown=pl.len(),
        median_seconds=pl.col("seconds").median(),
        thrown_from_zones=pl.col("zone").drop_nulls().value_counts(sort=True).head(3)
        if "zone" in throws.columns
        else pl.lit(None),
    )
    return g.with_columns(per_round=pl.col("thrown") / max(rounds_played, 1)).sort("thrown", descending=True)


def tendency(opening_attempts: int, rounds: int, cfg: Tendencies) -> dict:
    """Provisional entry / support label from the share of rounds with an opening duel (the round's first kill)."""
    share = opening_attempts / rounds if rounds else None
    if share is None:
        label = None
    elif share >= cfg.entry_from:
        label = "entry"
    elif share < cfg.support_below:
        label = "support"
    else:
        label = "mixed"
    return {
        "label": label,
        "opening_duel_share": share,
        "rounds": rounds,
        "provisional": True,
        "note": "thresholds in config/analysis.yaml are provisional until benchmarks exist (Phase 4)",
    }
