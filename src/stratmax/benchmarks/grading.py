"""Grades against a benchmark (D-078): where a value falls among the benchmark's players or teams.

grade 0-100 = the share of benchmark players (or teams) this value beats, ties counting half, with the direction of
each KPI taken into account (fewer deaths per round is better). A reference is "thin" when it rests on fewer than
`min_players` players/teams or `min_matches` matches; thin references are shown but never written as a verdict.
Pure functions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import polars as pl


@dataclass(frozen=True)
class Kpi:
    key: str
    label: str
    higher_is_better: bool = True
    n_col: str = "rounds"  # column with the sample size behind the value
    kind: str = "rounds"  # confidence thresholds: rounds / events


PLAYER_KPIS = (
    Kpi("sm_rating", "SM rating"),
    Kpi("kpr", "kills per round"),
    Kpi("dpr", "deaths per round", higher_is_better=False),
    Kpi("adr", "ADR"),
    Kpi("kast_pct", "KAST %"),
    Kpi("headshot_pct", "headshot %", n_col="kills", kind="events"),
    Kpi("opening_win_pct", "opening duel win %", n_col="opening_attempts", kind="events"),
    Kpi("trade_kills_per_round", "trade kills per round"),
    Kpi("deaths_traded_pct", "deaths traded %", n_col="deaths", kind="events"),
    Kpi("utility_damage_per_round", "utility damage per round"),
    Kpi("flash_assists_per_round", "flash assists per round"),
    Kpi("enemies_flashed_per_round", "enemies flashed per round"),
    Kpi("duel_win_pct", "duel win %", n_col="duels_decided", kind="events"),
    Kpi("accurate_shot_pct", "shots at accurate speed %", n_col="shots", kind="events"),
)

TEAM_KPIS = (
    Kpi("round_win_pct_ct", "CT round win %", n_col="rounds_ct"),
    Kpi("round_win_pct_t", "T round win %", n_col="rounds_t"),
    Kpi("opening_win_pct", "opening duel win %", n_col="opening_attempts", kind="events"),
    Kpi("deaths_traded_pct", "deaths traded %", n_col="deaths", kind="events"),
    Kpi("kills_per_round", "kills per round"),
    Kpi("utility_damage_per_round", "utility damage per round"),
    Kpi("flash_assists_per_round", "flash assists per round"),
)


def player_kpis(agg: pl.DataFrame) -> pl.DataFrame:
    """KPI columns from `stats.aggregate` rows (plus duels_decided / duel_win_pct / shots / accurate_shot_pct if
    already joined)."""
    r = pl.col("rounds")
    out = agg.with_columns(
        kast_pct=pl.col("kast"),
        trade_kills_per_round=pl.col("trade_kills") / r,
        deaths_traded_pct=pl.when(pl.col("deaths") > 0).then(pl.col("traded_deaths") / pl.col("deaths") * 100),
        flash_assists_per_round=pl.col("flash_assists") / r,
        enemies_flashed_per_round=pl.col("enemies_flashed") / r,
    )
    for c, dt in (
        ("duel_win_pct", pl.Float64),
        ("duels_decided", pl.Int64),
        ("accurate_shot_pct", pl.Float64),
        ("shots", pl.Int64),
    ):
        if c not in out.columns:
            out = out.with_columns(pl.lit(None, dtype=dt).alias(c))
    return out


def grade(value: float | None, dist: list[float], higher_is_better: bool = True) -> float | None:
    if value is None or not dist:
        return None
    below = sum(1 for d in dist if d < value)
    ties = sum(1 for d in dist if d == value)
    share = (below + 0.5 * ties) / len(dist)
    return round((share if higher_is_better else 1 - share) * 100, 0)


def reference(
    value: float | None,
    dist: pl.Series,
    kpi: Kpi,
    players: int,
    matches: int,
    min_players: int,
    min_matches: int,
    preset: str,
) -> dict[str, Any]:
    d = [float(x) for x in dist.drop_nulls().to_list()]
    if not d:
        return {"missing": f"no {kpi.label} values in preset {preset} for these filters", "preset": preset}
    thin = len(d) < min_players or matches < min_matches
    s = pl.Series(d)
    return {
        "preset": preset,
        "median": round(float(s.median()), 2),
        "p25": round(float(s.quantile(0.25)), 2),
        "p75": round(float(s.quantile(0.75)), 2),
        "grade": grade(value, d, kpi.higher_is_better),
        "n": len(d),
        "matches": matches,
        "thin": thin,
    }


def verdict(label: str, value: float | None, ref: dict[str, Any], preset_name: str) -> str | None:
    """'trade rate 41: below Advanced (median 47, grade 28 of 100)' - only for references that aren't thin."""
    if value is None or "missing" in ref or ref.get("thin") or ref.get("grade") is None:
        return None
    g = ref["grade"]
    word = (
        "well above" if g >= 80 else "above" if g >= 60 else "around" if g > 40 else "below" if g > 20 else "far below"
    )
    return f"{label} {value:g}: {word} {preset_name} (median {ref['median']:g}, grade {g:.0f} of 100, n={ref['n']})"


__all__ = ["PLAYER_KPIS", "TEAM_KPIS", "Kpi", "grade", "player_kpis", "reference", "verdict"]
