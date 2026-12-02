"""Heatmaps and the round overlay (Phase 9c, D-105): pure functions on small frames.

- score situations of a team-round (ahead, behind, tied, match point for either side);
- "holding" samples (standing nearly still);
- game positions to radar pixels and the radar level (Nuke and other two-level maps);
- binning positions into radar cells;
- per-round tracks for the overlay, with time measured from freeze end or from the bomb plant.
"""

from __future__ import annotations

from typing import Any

import polars as pl

SCORE_SITUATIONS = {
    "any": "every round",
    "ahead": "rounds the team started ahead on the scoreboard",
    "behind": "rounds the team started behind",
    "tied": "rounds that started with the score level",
    "match_point_ours": "rounds where one more round win would win the team the match",
    "match_point_theirs": "rounds where one more round win would win the match for the opponent",
    "match_point": "match point for either team",
}
KINDS = {
    "kills": "where the players stood when they got a kill",
    "deaths": "where they died",
    "positions": "where they were, one sample per player every second while alive after freeze end",
    "holding": "where they stood nearly still (holding a position) while alive after freeze end",
}
ALIGNS = {"freeze_end": "seconds after freeze end", "plant": "seconds from the bomb plant (negative = before it)"}


def score_filter(rounds: pl.DataFrame, situation: str | None) -> pl.DataFrame:
    """Rounds (columns us, them, mp_ours, mp_theirs) in one score situation."""
    s = situation or "any"
    if s not in SCORE_SITUATIONS:
        raise ValueError(f"score must be one of {', '.join(SCORE_SITUATIONS)}, not {s!r}")
    cond = {
        "any": pl.lit(True),
        "ahead": pl.col("us") > pl.col("them"),
        "behind": pl.col("us") < pl.col("them"),
        "tied": pl.col("us") == pl.col("them"),
        "match_point_ours": pl.col("mp_ours"),
        "match_point_theirs": pl.col("mp_theirs"),
        "match_point": pl.col("mp_ours") | pl.col("mp_theirs"),
    }[s]
    return rounds.filter(cond)


def holding(samples: pl.DataFrame, max_speed: float) -> pl.DataFrame:
    """Samples whose horizontal speed (velocity_X, velocity_Y) is at most `max_speed` units per second."""
    speed = (pl.col("velocity_X").fill_null(0) ** 2 + pl.col("velocity_Y").fill_null(0) ** 2).sqrt()
    return samples.filter(speed <= max_speed)


def to_radar(
    df: pl.DataFrame, pos_x: float, pos_y: float, scale: float, lower_below: float | None, prefix: str = ""
) -> pl.DataFrame:
    """Adds px, py (radar pixels on the 1024 px image) and level ("upper"/"lower") from <prefix>x/y/z columns."""
    x, y, z = (pl.col(f"{prefix}{c}") for c in ("x", "y", "z")) if prefix else (pl.col(c) for c in ("X", "Y", "Z"))
    level = (
        pl.when(z < lower_below).then(pl.lit("lower")).otherwise(pl.lit("upper"))
        if lower_below is not None
        else pl.lit("upper")
    )
    return df.with_columns(px=(x - pos_x) / scale, py=(pos_y - y) / scale, level=level)


def bin_cells(df: pl.DataFrame, cell_px: int, weight: float = 1.0) -> dict[str, list[list[float]]]:
    """Counts per radar cell and level: {"upper": [[cx, cy, value], ...], "lower": [...]}. cx, cy are cell indexes
    (pixel // cell_px); cells outside the 1024 px radar are dropped."""
    out: dict[str, list[list[float]]] = {"upper": [], "lower": []}
    if df.height == 0:
        return out
    n = 1024 // cell_px
    g = (
        df.with_columns(cx=(pl.col("px") // cell_px).cast(pl.Int32), cy=(pl.col("py") // cell_px).cast(pl.Int32))
        .filter(pl.col("cx").is_between(0, n - 1) & pl.col("cy").is_between(0, n - 1))
        .group_by("level", "cx", "cy")
        .agg(v=pl.len() * weight)
        .sort("level", "cy", "cx")
    )
    for level, cx, cy, v in g.select("level", "cx", "cy", "v").iter_rows():
        out[level].append([int(cx), int(cy), round(float(v), 3)])
    return out


def peak(cells: dict[str, list[list[float]]]) -> float:
    return max((c[2] for rows in cells.values() for c in rows), default=0.0)


def align_ticks(rounds: pl.DataFrame, plants: pl.DataFrame, align: str) -> pl.DataFrame:
    """Each round's zero tick: freeze end, or the bomb plant (rounds without a plant are dropped).

    rounds: match_id, round_num, freeze_end_tick, ...; plants: match_id, round_num, tick, (x, y, z, bombsite)."""
    if align not in ALIGNS:
        raise ValueError(f"align must be one of {', '.join(ALIGNS)}, not {align!r}")
    if align == "freeze_end":
        return rounds.with_columns(zero_tick=pl.col("freeze_end_tick"))
    first = (
        plants.sort("tick")
        .group_by("match_id", "round_num")
        .first()
        .select("match_id", "round_num", pl.col("tick").alias("zero_tick"))
    )
    return rounds.join(first, on=["match_id", "round_num"], how="inner")


def tracks(
    ticks: pl.DataFrame, zero_tick: int, from_tick: int, to_tick: int, tick_rate: float, players: list[int]
) -> dict[str, Any]:
    """One round's positions for the overlay: `t` (seconds from the zero tick, one entry per stored sample) and
    per player [x, y, z] or None (dead or no position) at each entry. `ticks` is already one round, thinned."""
    t = ticks.filter(pl.col("tick").is_between(from_tick, to_tick) & pl.col("steamid").is_in(players))
    grid = sorted(t["tick"].unique().to_list())
    at = {tk: i for i, tk in enumerate(grid)}
    out: dict[str, list] = {str(s): [None] * len(grid) for s in players}
    for tk, sid, x, y, z, alive in t.select("tick", "steamid", "X", "Y", "Z", "is_alive").iter_rows():
        if alive and x is not None and y is not None:
            out[str(sid)][at[tk]] = [round(x), round(y), round(z or 0)]
    return {"t": [round((tk - zero_tick) / tick_rate, 2) for tk in grid], "players": out}


__all__ = [
    "ALIGNS",
    "KINDS",
    "SCORE_SITUATIONS",
    "align_ticks",
    "bin_cells",
    "holding",
    "peak",
    "score_filter",
    "to_radar",
    "tracks",
]
