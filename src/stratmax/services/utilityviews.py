"""Utility finder on the heatmaps page (Phase 14, D-143): a team's or player's grenades on one map, thrown-from to
landing, with repeated throws grouped and the round win % behind them.

Rounds come from the page's shared filters (`mapviews.select_rounds`, with its benchmark gate, D-105), then a round
time window and grenade types. Only stored tables are read; notes never.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from stratmax.analytics import heatmap as H
from stratmax.analytics import utility as U
from stratmax.queries.load import load_frames
from stratmax.services.analysis import Analysis, AnalysisError
from stratmax.services.core import App
from stratmax.services.mapviews import ROUND_KEYS, MapFilters, _i64, _match_list, _sample, select_rounds


def _num(v: str | float | None, what: str) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except ValueError as exc:
        raise AnalysisError(f"{what} must be a number of seconds, not {v!r}") from exc


def utility(
    app: App,
    f: MapFilters,
    types: str | None = None,
    from_s: float | str | None = None,
    to_s: float | str | None = None,
) -> dict[str, Any]:
    from stratmax.services.review import map_info

    try:
        kinds = U.norm_types(types)
    except ValueError as exc:
        raise AnalysisError(str(exc)) from exc
    lo, hi = _num(from_s, "from"), _num(to_s, "to")
    a = Analysis(app)
    cfg = a.cfg.review
    sel = select_rounds(app, f)
    mi = map_info(f.map_name)
    radar = (mi["pos_x"], mi["pos_y"], mi["scale"], mi["lower_below"])
    used = sel.fr.matches.filter(pl.col("match_id").is_in(sel.rounds["match_id"].unique().to_list()))
    gfr = load_frames(app.layout, used, ("grenades",), app.timeout)
    paths = _i64(U.throw_paths(gfr.tables.get("grenades", pl.DataFrame())))
    keys = sel.rounds.select(
        *ROUND_KEYS, "team_key", "side", "freeze_end_tick", "end_tick", "tick_rate", "won", "demo_round", "us", "them"
    )
    pr = _i64(sel.fr.player_rounds).select(
        *ROUND_KEYS, pl.col("steamid").cast(pl.UInt64).alias("thrower_steamid"), "team_key"
    )
    t = paths.with_columns(pl.col("thrower_steamid").cast(pl.UInt64)).join(pr, on=[*ROUND_KEYS, "thrower_steamid"])
    t = t.join(keys, on=[*ROUND_KEYS, "team_key"])
    if sel.steamid is not None:
        t = t.filter(pl.col("thrower_steamid") == sel.steamid)
    t = t.filter((pl.col("tick") >= pl.col("freeze_end_tick")) & (pl.col("tick") <= pl.col("end_tick")))
    t = t.with_columns(secs=((pl.col("tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate")).round(1))
    if lo is not None:
        t = t.filter(pl.col("secs") >= lo)
    if hi is not None:
        t = t.filter(pl.col("secs") <= hi)
    counts_all = dict(t.group_by("type").len().iter_rows())
    t = t.filter(pl.col("type").is_in(kinds))
    notes = list(sel.notes)
    cap = cfg.utility_max_throws
    if t.height > cap:
        notes.append(f"{t.height} throws fit; the newest {cap} are drawn (narrow the filters to see the others)")
        newest = sel.rounds.select(*ROUND_KEYS).with_row_index("_o")
        t = t.join(newest, on=ROUND_KEYS).sort("_o", "tick").head(cap).drop("_o")
    t = U.group_throws(t, cfg.utility_throw_tolerance, cfg.utility_land_tolerance)
    t = t.with_columns(thrower=pl.col("thrower_steamid").cast(pl.Int64).replace_strict(sel.names, default=None))
    t = H.to_radar(t.with_columns(_x=pl.col("x0"), _y=pl.col("y0"), _z=pl.col("z0")), *radar, prefix="_").rename(
        {"px": "tpx", "py": "tpy", "level": "tlevel"}
    )
    t = H.to_radar(t.with_columns(_x=pl.col("x1"), _y=pl.col("y1"), _z=pl.col("z1")), *radar, prefix="_").rename(
        {"px": "lpx", "py": "lpy", "level": "llevel"}
    )
    lv = a.cfg.confidence.rounds.level
    groups = U.group_summary(t, lv)
    pos = (
        t.group_by("group")
        .agg(
            tpx=pl.col("tpx").mean(),
            tpy=pl.col("tpy").mean(),
            tlevel=pl.col("tlevel").mode().first(),
            lpx=pl.col("lpx").mean(),
            lpy=pl.col("lpy").mean(),
            llevel=pl.col("llevel").mode().first(),
        )
        .rows_by_key("group", named=True, unique=True)
    )
    for g in groups:
        p = pos[g["id"]]
        g.update({k: (round(v, 1) if isinstance(v, float) else v) for k, v in p.items()})
    rounds_info = {
        f"{r['match_id']}:{r['round_num']}": {
            "won": bool(r["won"]),
            "side": r["side"],
            "cs2_round": r["demo_round"],
            "score": [int(r["us"]), int(r["them"])],
            "played_at": r["played_at"].date().isoformat() if r["played_at"] else None,
            "opponent": r["opponent"],
        }
        for r in sel.rounds.select(
            *ROUND_KEYS, "won", "side", "demo_round", "us", "them", "played_at", "opponent"
        ).to_dicts()
    }
    throws = [
        [
            r["type"],
            round(r["tpx"], 1),
            round(r["tpy"], 1),
            r["tlevel"],
            round(r["lpx"], 1),
            round(r["lpy"], 1),
            r["llevel"],
            r["match_id"],
            int(r["round_num"]),
            r["secs"],
            r["thrower"],
            bool(r["won"]),
            int(r["group"]),
        ]
        for r in t.sort("match_id", "round_num", "tick").to_dicts()
    ]
    repeated = [g for g in groups if g["count"] >= 2]
    notes += [
        "thrown from = where the grenade was first seen; landing = where it went off or stopped (awpy trajectories)",
        f"repeated throws: same type, throw spot within {cfg.utility_throw_tolerance:g} and landing within "
        f"{cfg.utility_land_tolerance:g} units (config/analysis.yaml, review); win % counts each round once",
    ]
    if lo is not None or hi is not None:
        notes.append(f"only throws {lo or 0:g} to {'the end' if hi is None else f'{hi:g} s'} after freeze end")
    return {
        "map": f.map_name,
        "who": {"name": sel.name, "player": sel.steamid is not None, "my_team": sel.is_my_team},
        "filters": {**f.described(), "types": kinds, "from": lo, "to": hi},
        "sample": _sample(a, sel, len(throws)),
        "types": {k: {"label": U.TYPES[k], "throws": int(counts_all.get(k, 0)), "shown": k in kinds} for k in U.TYPES},
        # type, thrown px, py, level, landing px, py, level, match, round, s after freeze end, thrower, won, group
        "throws": throws,
        "groups": groups,
        "repeated": len(repeated),
        "rounds": rounds_info,
        "matches": _match_list(sel),
        "notes": notes,
    }
