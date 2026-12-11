"""Utility finder (Phase 14, D-143): every grenade from where it was thrown to where it went off, and the throws that
repeat (same type, throw spot and landing within a tolerance), with how often those rounds were won. Pure functions.
"""

from __future__ import annotations

import math
from typing import Any

import polars as pl

# grenade types as stored (awpy) -> what the page calls them; decoys are left out
TYPES = {"smoke": "smoke", "molotov": "molotov / incendiary", "flashbang": "flash", "he": "HE"}
ALIASES = {"flash": "flashbang", "incendiary": "molotov", "molly": "molotov", "fire": "molotov", "hegrenade": "he"}


def norm_types(text: str | None) -> list[str]:
    """Grenade types from a comma list ("smoke,flash"); empty = every type. Unknown names raise ValueError."""
    out = []
    for t in (text or "").split(","):
        t = t.strip().lower()
        if not t:
            continue
        t = ALIASES.get(t, t)
        if t not in TYPES:
            raise ValueError(f"grenade type must be one of {', '.join(TYPES)}, not {t!r}")
        if t not in out:
            out.append(t)
    return out or list(TYPES)


def throw_paths(grenades: pl.DataFrame) -> pl.DataFrame:
    """One row per grenade from awpy's trajectory rows: the first point (thrown from) and the last (where it went
    off, or stopped). Columns: match_id, round_num, tick (thrown), land_tick, thrower_steamid, type, x0, y0, z0, x1,
    y1, z1."""
    cols = {
        "match_id": pl.String,
        "round_num": pl.Int64,
        "tick": pl.Int64,
        "land_tick": pl.Int64,
        "thrower_steamid": pl.UInt64,
        "type": pl.String,
        **{c: pl.Float64 for c in ("x0", "y0", "z0", "x1", "y1", "z1")},
    }
    if grenades.height == 0:
        return pl.DataFrame(schema=cols)
    g = grenades.filter(pl.col("type").is_in(list(TYPES)) & pl.col("x").is_not_null())
    out = (
        g.sort("tick")
        .group_by("match_id", "entity_id", "entity_serial", "start_tick", maintain_order=True)
        .agg(
            pl.col("round_num").first(),
            pl.col("thrower_steamid").first(),
            pl.col("type").first(),
            land_tick=pl.col("tick").last(),
            x0=pl.col("x").first(),
            y0=pl.col("y").first(),
            z0=pl.col("z").first(),
            x1=pl.col("x").last(),
            y1=pl.col("y").last(),
            z1=pl.col("z").last(),
        )
        .rename({"start_tick": "tick"})
    )
    return out.select(list(cols)).cast(cols)  # type: ignore[arg-type]


def _close(a: tuple[float, float, float], b: tuple[float, float, float], tol: float) -> bool:
    return math.dist(a, b) <= tol


def group_throws(throws: pl.DataFrame, throw_tol: float, land_tol: float) -> pl.DataFrame:
    """Adds `group`: throws of the same type whose throw spot and landing are both within the tolerances (units) of a
    group's running average join that group, in time order; the rest start a group of their own. Groups are numbered
    by size (0 = the most repeated)."""
    if throws.height == 0:
        return throws.with_columns(group=pl.lit(None, dtype=pl.Int64))
    rows = throws.with_row_index("_i").sort("type", "match_id", "round_num", "tick")
    groups: list[dict[str, Any]] = []
    assign: dict[int, int] = {}
    for r in rows.iter_rows(named=True):
        t = (r["x0"], r["y0"], r["z0"] or 0.0)
        land = (r["x1"], r["y1"], r["z1"] or 0.0)
        hit = None
        for k, g in enumerate(groups):
            if g["type"] != r["type"]:
                continue
            n = g["n"]
            ct = (g["t"][0] / n, g["t"][1] / n, g["t"][2] / n)
            cl = (g["l"][0] / n, g["l"][1] / n, g["l"][2] / n)
            if _close(t, ct, throw_tol) and _close(land, cl, land_tol):
                hit = k
                break
        if hit is None:
            groups.append({"type": r["type"], "n": 0, "t": [0.0, 0.0, 0.0], "l": [0.0, 0.0, 0.0]})
            hit = len(groups) - 1
        g = groups[hit]
        g["n"] += 1
        g["t"] = [a + b for a, b in zip(g["t"], t, strict=True)]
        g["l"] = [a + b for a, b in zip(g["l"], land, strict=True)]
        assign[r["_i"]] = hit
    order = sorted(range(len(groups)), key=lambda k: (-groups[k]["n"], k))
    rank = {k: i for i, k in enumerate(order)}
    return (
        throws.with_row_index("_i")
        .with_columns(group=pl.col("_i").replace_strict({i: rank[k] for i, k in assign.items()}, return_dtype=pl.Int64))
        .drop("_i")
    )


def group_summary(throws: pl.DataFrame, level) -> list[dict[str, Any]]:
    """Per group: type, count, rounds (a round counts once), rounds won and win %, median seconds, throwers.
    throws needs group, type, match_id, round_num, won, secs, thrower."""
    out = []
    if throws.height == 0:
        return out
    for (gid,), g in throws.sort("group").group_by(["group"], maintain_order=True):
        rounds = g.unique(["match_id", "round_num"])
        n, won = rounds.height, int(rounds["won"].sum())
        names = g["thrower"].drop_nulls().value_counts().sort(["count", "thrower"], descending=[True, False])
        out.append(
            {
                "id": int(gid),
                "type": g["type"][0],
                "count": g.height,
                "rounds": n,
                "won": won,
                "win_pct": round(won / n * 100, 1) if n else None,
                "confidence": level(n),
                "median_s": round(float(g["secs"].median()), 1),
                "throwers": [{"name": a, "count": int(b)} for a, b in names.iter_rows()][:5],
            }
        )
    return out
