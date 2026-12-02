"""Movement (Phase 4b, D-072..D-074): jumps and jump spots, time to position, counter-strafing, peek style, sound
discipline, routes and predictability. Pure functions on polars frames; geometry (shortest routes) is passed in.

Definitions (provisional, config/analysis.yaml `movement:`):
- jump: an airborne stretch whose upward speed passes `jump_vz` (~285 u/s in CS2) within 8 ticks of leaving the
  ground (falls and being knocked up don't count). Gain = landing height - takeoff height.
- jump spot: a place where players regularly jump up onto something (from the jump spots file, which StratMax drafts
  from climbs seen in the demos and the owner names). An attempt is a jump from within `spot_radius` of the takeoff,
  heading the same way (within 45 degrees), not dropping down more than 24 units (that's jumping off the ledge,
  not trying the climb); made = landed at least the spot's height minus 16 units higher; a miss
  followed by another attempt within `retry_s` is a retry, and the time from the first try to the made one is lost.
- time to position: seconds from freeze end until the player first stands in their usual setup zone (their most
  common zone at setup time on that side); late = more than `late_margin_s` after their own median.
- counter-strafing: horizontal speed at each gun shot against `accurate_fraction` x the weapon's max speed.
- peek style (for duels the player started): holding (lateral speed < 40 at first sight), jiggle (lateral direction
  changed 2+ times in the second before), wide swing (lateral speed >= 150), peek otherwise.
- sound: running faster than `loud_speed` while an alive enemy is within `hear_range` units (CS2's exact audibility
  isn't modelled); "found" = took damage or died within `found_s` after it.
- route: walked distance from the freeze-end spot to the usual zone against the shortest route on the map's
  navigation mesh (ratio 1.0 = shortest).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import numpy as np
import polars as pl

KEYS = ["match_id", "round_num"]
NON_GUNS = ("knife", "taser", "c4", "hegrenade", "flashbang", "smokegrenade", "molotov", "incgrenade", "decoy")


# --- jumps ------------------------------------------------------------------------------------------------------------


def jumps(ticks: pl.DataFrame, jump_vz: float = 200.0) -> pl.DataFrame:
    """One row per jump: round_num, steamid, takeoff/landing tick and position, gain, peak gain.

    ticks: tick, steamid, round_num, X, Y, Z, velocity_Z, is_airborne (alive players only)
    """
    t = ticks.sort("steamid", "tick").with_columns(
        seg=(pl.col("is_airborne") != pl.col("is_airborne").shift(1).over("steamid"))
        .fill_null(True)
        .cast(pl.Int32)
        .cum_sum()
        .over("steamid")
    )
    ground = (
        t.filter(~pl.col("is_airborne"))
        .group_by("steamid", "seg")
        .agg(
            g_first=pl.col("tick").first(),
            g_last=pl.col("tick").last(),
            gx_last=pl.col("X").last(),
            gy_last=pl.col("Y").last(),
            gz_last=pl.col("Z").last(),
            gx_first=pl.col("X").first(),
            gy_first=pl.col("Y").first(),
            gz_first=pl.col("Z").first(),
        )
    )
    air = (
        t.filter(pl.col("is_airborne"))
        .group_by("steamid", "seg")
        .agg(
            round_num=pl.col("round_num").first(),
            a_first=pl.col("tick").first(),
            a_last=pl.col("tick").last(),
            vz=pl.col("velocity_Z").head(8).max(),
            zmax=pl.col("Z").max(),
        )
        .filter(pl.col("vz") > jump_vz)
    )
    before = ground.select("steamid", seg=pl.col("seg") + 1, x0="gx_last", y0="gy_last", z0="gz_last", t0="g_last")
    after = ground.select("steamid", seg=pl.col("seg") - 1, x1="gx_first", y1="gy_first", z1="gz_first", t1="g_first")
    j = air.join(before, on=["steamid", "seg"]).join(after, on=["steamid", "seg"])
    return j.select(
        "round_num",
        "steamid",
        takeoff_tick="t0",
        land_tick="t1",
        x0="x0",
        y0="y0",
        z0="z0",
        x1="x1",
        y1="y1",
        z1="z1",
        gain=pl.col("z1") - pl.col("z0"),
        peak_gain=pl.col("zmax") - pl.col("z0"),
        heading=pl.arctan2(pl.col("y1") - pl.col("y0"), pl.col("x1") - pl.col("x0")).degrees(),
    ).sort("steamid", "takeoff_tick")


def discover_spots(
    all_jumps: pl.DataFrame,
    min_climbs: int = 4,
    min_gain: float = 24.0,
    merge: float = 128.0,
    walk: Callable[[tuple, tuple], float | None] | None = None,
) -> list[dict[str, Any]]:
    """Places where players regularly jump up onto something: clusters of climbing jumps by takeoff and landing."""
    c = all_jumps.filter(pl.col("gain") >= min_gain)
    if c.height == 0:
        return []
    cells = (
        c.with_columns(
            k=pl.concat_str(
                (pl.col("x0") / 96).round(0),
                (pl.col("y0") / 96).round(0),
                (pl.col("z0") / 64).round(0),
                (pl.col("x1") / 96).round(0),
                (pl.col("y1") / 96).round(0),
                separator=":",
            )
        )
        .group_by("k")
        .agg(
            n=pl.len(),
            x0=pl.col("x0").median(),
            y0=pl.col("y0").median(),
            z0=pl.col("z0").median(),
            x1=pl.col("x1").median(),
            y1=pl.col("y1").median(),
            z1=pl.col("z1").median(),
            gain=pl.col("gain").median(),
        )
        .sort("n", "k", descending=[True, False])  # fixed order, so the same demos give the same draft
    )
    spots: list[dict[str, Any]] = []
    for r in cells.iter_rows(named=True):
        home = next(
            (
                s
                for s in spots
                if math.dist((s["takeoff"][0], s["takeoff"][1]), (r["x0"], r["y0"])) < merge
                and abs(s["takeoff"][2] - r["z0"]) < 48
                and math.dist((s["landing"][0], s["landing"][1]), (r["x1"], r["y1"])) < merge
            ),
            None,
        )
        if home is not None:
            home["climbs_seen"] += int(r["n"])
            continue
        spots.append(
            {
                "takeoff": [round(r["x0"]), round(r["y0"]), round(r["z0"])],
                "landing": [round(r["x1"]), round(r["y1"]), round(r["z1"])],
                "gain": round(r["gain"]),
                "heading": round(math.degrees(math.atan2(r["y1"] - r["y0"], r["x1"] - r["x0"]))),
                "climbs_seen": int(r["n"]),
            }
        )
    spots = [s for s in spots if s["climbs_seen"] >= min_climbs]
    if walk is None:
        return spots
    # a jump spot is a place you can't just walk up: the walking route from takeoff to landing is missing or much
    # longer than the jump (slopes and stairs, where people hop while walking up, are dropped)
    kept = []
    for s in spots:
        straight = math.dist(s["takeoff"], s["landing"])
        w = walk(tuple(s["takeoff"]), tuple(s["landing"]))
        s["walk_route"] = None if w is None else round(w)
        if w is None or w > max(3 * straight, straight + 300):
            kept.append(s)
    return kept


def judge_attempts(
    js: pl.DataFrame,
    spots: list[dict[str, Any]],
    tick_rate: float,
    radius: float = 80.0,
    heading_tol: float = 45.0,
    gain_tol: float = 16.0,
    retry_s: float = 3.0,
) -> pl.DataFrame:
    """Jumps at known spots with made / missed, retries and time lost. js may span several matches."""
    rows = []
    for r in js.iter_rows(named=True):
        for s in spots:
            tx, ty, tz = s["takeoff"]
            if math.dist((tx, ty), (r["x0"], r["y0"])) > radius or abs(tz - r["z0"]) > 48:
                continue
            if r["gain"] < -24:  # dropped down off the ledge: going somewhere else, not trying the climb
                continue
            dh = abs((r["heading"] - s["heading"] + 180) % 360 - 180)
            if dh > heading_tol and math.dist((r["x0"], r["y0"]), (r["x1"], r["y1"])) > 16:
                continue
            made = r["gain"] >= s["gain"] - gain_tol
            rows.append({**r, "spot": s["id"], "made": made})
            break
    if not rows:
        return pl.DataFrame()
    a = pl.DataFrame(rows).sort("match_id" if "match_id" in rows[0] else "steamid", "steamid", "takeoff_tick")
    keys = [k for k in ("match_id", "round_num", "steamid", "spot") if k in a.columns]
    gap = int(retry_s * tick_rate)
    a = a.with_columns(
        prev_tick=pl.col("takeoff_tick").shift(1).over(keys),
        prev_made=pl.col("made").shift(1).over(keys),
    ).with_columns(
        retry=((pl.col("prev_made") == False) & (pl.col("takeoff_tick") - pl.col("prev_tick") <= gap)).fill_null(False)  # noqa: E712
    )
    # time lost: from the first missed try in a chain to the try that made it
    lost = []
    first_miss: dict[tuple, int] = {}
    for r in a.iter_rows(named=True):
        k = tuple(r[c] for c in keys)
        if not r["made"]:
            if not r["retry"] or k not in first_miss:
                first_miss[k] = r["takeoff_tick"]
            lost.append(None)
        else:
            start = first_miss.pop(k, None) if r["retry"] else None
            lost.append(None if start is None else (r["takeoff_tick"] - start) / tick_rate)
    return a.with_columns(time_lost_s=pl.Series(lost, dtype=pl.Float64)).drop("prev_tick", "prev_made")


# --- shots -----------------------------------------------------------------------------------------------------------


def shot_speeds(shots: pl.DataFrame, vel: pl.DataFrame, max_speed: dict[str, float], fraction: float) -> pl.DataFrame:
    """Gun shots with the shooter's horizontal speed and whether it was at accurate speed for that weapon.

    shots: match_id?, round_num, tick, steamid, weapon ("weapon_ak47"); vel: tick, steamid, velocity_X, velocity_Y
    """
    s = shots.with_columns(weapon=pl.col("weapon").str.replace("^weapon_", "")).filter(
        ~pl.col("weapon").is_in(list(NON_GUNS))
    )
    j = s.join(vel, on=["tick", "steamid"], how="left").with_columns(
        speed=(pl.col("velocity_X") ** 2 + pl.col("velocity_Y") ** 2).sqrt(),
        max_speed=pl.col("weapon").replace_strict(max_speed, default=None, return_dtype=pl.Float64),
    )
    return j.with_columns(
        accurate=pl.when(pl.col("max_speed").is_null() | pl.col("speed").is_null())
        .then(None)
        .otherwise(pl.col("speed") <= pl.col("max_speed") * fraction)
    ).drop("velocity_X", "velocity_Y")


# --- positions over time ----------------------------------------------------------------------------------------


def usual_zones(zs: pl.DataFrame, setup_seconds: float) -> pl.DataFrame:
    """Each player's most common zone at setup time, per side: steamid, side, usual_zone, of_rounds."""
    at = (
        zs.filter((pl.col("seconds") >= setup_seconds) & pl.col("zone").is_not_null())
        .sort("tick")
        .group_by(*KEYS, "steamid", maintain_order=True)
        .first()
    )
    g = at.group_by("steamid", "side", "zone").agg(n=pl.len())
    tot = g.group_by("steamid", "side").agg(of_rounds=pl.col("n").sum())
    best = g.sort("n", "zone", descending=[True, False]).group_by("steamid", "side", maintain_order=True).first()
    return best.join(tot, on=["steamid", "side"]).select(
        "steamid", "side", usual_zone="zone", usual_share=pl.col("n") / pl.col("of_rounds"), of_rounds="of_rounds"
    )


def time_to_position(zs: pl.DataFrame, usual: pl.DataFrame, late_margin_s: float) -> pl.DataFrame:
    """Per player-round: seconds until the player first stood in their usual zone (null if never) and `late`."""
    rounds = zs.select(*KEYS, "steamid", "side").unique()
    reach = (
        zs.join(usual, on=["steamid", "side"])
        .filter(pl.col("zone") == pl.col("usual_zone"))
        .group_by(*KEYS, "steamid")
        .agg(reach_s=pl.col("seconds").min())
    )
    out = rounds.join(usual.select("steamid", "side", "usual_zone"), on=["steamid", "side"], how="left").join(
        reach, on=[*KEYS, "steamid"], how="left"
    )
    med = out.group_by("steamid", "side").agg(own_median=pl.col("reach_s").median())
    return out.join(med, on=["steamid", "side"], how="left").with_columns(
        late=pl.when(pl.col("reach_s").is_null())
        .then(None)
        .otherwise(pl.col("reach_s") > pl.col("own_median") + late_margin_s)
    )


def sample_speeds(zs: pl.DataFrame) -> pl.DataFrame:
    """Speed (units/s) between consecutive position samples of each player in a round."""
    s = zs.sort("steamid", "tick").with_columns(
        dt=pl.col("seconds") - pl.col("seconds").shift(1).over([*KEYS, "steamid"]),
        dx=pl.col("X") - pl.col("X").shift(1).over([*KEYS, "steamid"]),
        dy=pl.col("Y") - pl.col("Y").shift(1).over([*KEYS, "steamid"]),
    )
    return s.with_columns(
        speed=pl.when(pl.col("dt") > 0).then((pl.col("dx") ** 2 + pl.col("dy") ** 2).sqrt() / pl.col("dt"))
    ).drop("dt", "dx", "dy")


def loud_moments(
    zs: pl.DataFrame, hurt: pl.DataFrame, loud_speed: float, hear_range: float, found_s: float
) -> pl.DataFrame:
    """Per player-round: loud moments near enemies and how many were followed by being hit or killed.

    zs: samples of ALL players (match_id, round_num, steamid, team_key, tick, seconds, X, Y, Z) with `speed`
    hurt: match_id, round_num, steamid, seconds (when the player took enemy damage or died)
    """
    s = zs.select(*KEYS, "steamid", "team_key", "tick", "seconds", "X", "Y", "Z", "speed")
    loud = s.filter(pl.col("speed") > loud_speed)
    if loud.height == 0:
        return pl.DataFrame(schema={"match_id": pl.String, "round_num": pl.Int64, "steamid": pl.UInt64})
    foes = s.select(*KEYS, "tick", f_team="team_key", fx="X", fy="Y", fz="Z")
    near = (
        loud.join(foes, on=[*KEYS, "tick"])
        .filter(pl.col("f_team") != pl.col("team_key"))
        .with_columns(
            d=(
                (pl.col("X") - pl.col("fx")) ** 2
                + (pl.col("Y") - pl.col("fy")) ** 2
                + (pl.col("Z") - pl.col("fz")) ** 2
            ).sqrt()
        )
        .group_by(*KEYS, "steamid", "tick", "seconds")
        .agg(nearest=pl.col("d").min())
        .filter(pl.col("nearest") <= hear_range)
        .sort("steamid", "tick")
    )
    if near.height == 0:
        return pl.DataFrame(schema={"match_id": pl.String, "round_num": pl.Int64, "steamid": pl.UInt64})
    # consecutive loud samples (less than 1 s apart) form one moment
    near = near.with_columns(
        new=(pl.col("seconds") - pl.col("seconds").shift(1).over([*KEYS, "steamid"]) > 1.0).fill_null(True)
    )
    moments = near.filter(pl.col("new")).select(*KEYS, "steamid", at="seconds")
    found = (
        moments.join(hurt, on=[*KEYS, "steamid"], how="left")
        .with_columns(f=(pl.col("seconds") >= pl.col("at")) & (pl.col("seconds") <= pl.col("at") + found_s))
        .group_by(*KEYS, "steamid", "at")
        .agg(found=pl.col("f").fill_null(False).any())
    )
    return found.group_by(*KEYS, "steamid").agg(loud_moments=pl.len(), found_after=pl.col("found").sum())


def routes(
    zs: pl.DataFrame, ttp: pl.DataFrame, shortest: Callable[[tuple, tuple], float | None] | None
) -> pl.DataFrame:
    """Per player-round that reached the usual zone: walked distance vs the shortest route on the nav mesh."""
    if shortest is None:
        return pl.DataFrame()
    r = ttp.filter(pl.col("reach_s").is_not_null()).select(*KEYS, "steamid", "reach_s")
    path = (
        zs.join(r, on=[*KEYS, "steamid"])
        .filter(pl.col("seconds") <= pl.col("reach_s"))
        .sort("steamid", "tick")
        .group_by(*KEYS, "steamid")
        .agg(
            walked=((pl.col("X").diff() ** 2 + pl.col("Y").diff() ** 2).sqrt()).sum(),
            start=pl.concat_list("X", "Y", "Z").first(),
            end=pl.concat_list("X", "Y", "Z").last(),
        )
    )
    out = []
    for row in path.iter_rows(named=True):
        best = shortest(tuple(row["start"]), tuple(row["end"]))
        ratio = row["walked"] / best if best and best > 50 else None
        out.append((row["match_id"], row["round_num"], row["steamid"], row["walked"], best, ratio))
    return pl.DataFrame(
        out,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int64,
            "steamid": pl.UInt64,
            "walked": pl.Float64,
            "shortest": pl.Float64,
            "ratio": pl.Float64,
        },
        orient="row",
    )


def peek_style(lateral_speed: float | None, direction_changes: int | None) -> str | None:
    if lateral_speed is None:
        return None
    if (direction_changes or 0) >= 2:
        return "jiggle"
    if lateral_speed < 40:
        return "holding"
    if lateral_speed >= 150:
        return "wide_swing"
    return "peek"


def nav_length(
    centroids: dict[int, tuple[float, float, float]],
    area_ids: list[int],
    start: tuple | None = None,
    end: tuple | None = None,
    clear: Callable[[np.ndarray, np.ndarray], bool] | None = None,
) -> float | None:
    """Length of a route through navigation areas. Hopping between area centres zigzags, so with `clear` (a
    walkable straight line between two points, e.g. line of sight at knee height) the route is pulled straight:
    from each point, go to the farthest later point that can be reached in a straight line."""
    if not area_ids:
        return None
    pts = [centroids[a] for a in area_ids if a in centroids]
    if start is not None:
        pts = [tuple(start), *pts]
    if end is not None:
        pts = [*pts, tuple(end)]
    p = np.array(pts, dtype=float)
    if len(p) < 2:
        return 0.0
    if clear is None:
        return float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum())
    total, i = 0.0, 0
    while i < len(p) - 1:
        j = len(p) - 1
        while j > i + 1 and not clear(p[i], p[j]):
            j -= 1
        total += float(np.linalg.norm(p[j] - p[i]))
        i = j
    return total


__all__ = [
    "discover_spots",
    "judge_attempts",
    "jumps",
    "loud_moments",
    "nav_length",
    "peek_style",
    "routes",
    "sample_speeds",
    "shot_speeds",
    "time_to_position",
    "usual_zones",
]
