"""Movement report (Phase 4b, D-072..D-074): time to position, counter-strafing, peek style, jumps at known spots,
sound discipline, routes, predictability and effect on rounds. Grades against tiers come with the presets (4c)."""

from __future__ import annotations

import logging
import math
from functools import lru_cache
from typing import Any

import numpy as np
import polars as pl

from stratmax.analytics import movement as M
from stratmax.maps.jumps import jump_only, load_jump_spots, load_weapon_movement, write_jump_spots
from stratmax.queries.load import load_frames, norm_map, position_samples
from stratmax.services.analysis import Analysis, AnalysisError, Query, _positions
from stratmax.services.core import App, demo_rounds
from stratmax.storage import catalog, parquet

log = logging.getLogger("stratmax.movement")
VERSION = 1  # bump when definitions change: cached movement tables are rebuilt
GRADES_MISSING = {
    "missing": "movement grades 0-100 against the benchmark presets are not built yet (compare_to_tier grades other "
    "KPIs); the numbers below are the player's own results with sample sizes"
}
READING = (
    "movement results are observed behaviour with sample sizes and contributing factors at most; sound is an "
    "approximation (running near an enemy), not CS2's exact audibility"
)


# --- per-match caches ------------------------------------------------------------------------------------------------


def _ticks_file(app: App, mid: str) -> tuple[str, int] | None:
    with catalog.read(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT path, bytes FROM match_artifacts WHERE match_id = ? AND table_name = 'ticks'", [mid]
        ).fetchone()
    return (row[0], int(row[1] or 0)) if row else None


def match_movement(a: Analysis, match: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(jumps, gun shots with speed) for every player of one match, cached under data/cache/movement."""
    app = a.app
    mid = match["match_id"][0]
    tf = _ticks_file(app, mid)
    if tf is None:
        return pl.DataFrame(), pl.DataFrame()
    folder = app.layout.cache / "movement"
    jp = folder / f"{mid}_jumps_v{VERSION}_{tf[1]}.parquet"
    sp = folder / f"{mid}_shots_v{VERSION}_{tf[1]}.parquet"
    if jp.exists() and sp.exists():
        return pl.read_parquet(jp), pl.read_parquet(sp)
    path = (app.layout.root / tf[0]).as_posix().replace("'", "''")
    t = parquet.query(
        "SELECT tick, steamid, round_num, X, Y, Z, velocity_X, velocity_Y, velocity_Z, is_airborne "  # noqa: S608
        f"FROM read_parquet('{path}') WHERE is_alive"
    )
    js = M.jumps(t, a.cfg.movement.jump_vz).with_columns(match_id=pl.lit(mid))
    fr = load_frames(app.layout, match, ("shots", "damages"), app.timeout)
    falls = (
        fr.tables["damages"]
        .filter(pl.col("weapon") == "world")
        .select(steamid=pl.col("victim_steamid").cast(pl.UInt64), fall_tick="tick", fall_damage="dmg_health")
    )
    if falls.height and js.height:
        js = (
            js.join(falls, on="steamid", how="left")
            .with_columns(
                hit=(pl.col("fall_tick") >= pl.col("land_tick") - 4) & (pl.col("fall_tick") <= pl.col("land_tick") + 4)
            )
            .group_by([c for c in js.columns])
            .agg(fall_damage=pl.col("fall_damage").filter(pl.col("hit")).sum())
        )
    else:
        js = js.with_columns(fall_damage=pl.lit(0, dtype=pl.Int64))
    speeds, frac, _ = load_weapon_movement(app.settings.config_dir)
    shots = fr.tables.get("shots", pl.DataFrame())
    if shots.height:
        vel = t.select("tick", pl.col("steamid").cast(pl.UInt64), "velocity_X", "velocity_Y").filter(
            pl.col("tick").is_in(shots["tick"].unique().implode())
        )
        sh = M.shot_speeds(
            shots.select("round_num", "tick", pl.col("steamid").cast(pl.UInt64), "weapon"), vel, speeds, frac
        ).with_columns(match_id=pl.lit(mid))
    else:
        sh = pl.DataFrame()
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.glob(f"{mid}_*.parquet"):
        stale.unlink(missing_ok=True)
    js.write_parquet(jp)
    sh.write_parquet(sp)
    return js, sh


def _all_movement(a: Analysis, matches: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    js, sh = [], []
    for m in matches.iter_slices(1):
        j, s = match_movement(a, m)
        if j.height:
            js.append(j)
        if s.height:
            sh.append(s)
    return (
        pl.concat(js, how="diagonal_relaxed") if js else pl.DataFrame(),
        pl.concat(sh, how="diagonal_relaxed") if sh else pl.DataFrame(),
    )


@lru_cache(maxsize=4)
def _nav(map_name: str):
    try:
        from awpy import NavMesh

        nav = NavMesh(map_name)
        cents = {
            int(i): (float(x), float(y), float(z))
            for i, x, y, z in nav.areas.select("area_id", "centroid_x", "centroid_y", "centroid_z").iter_rows()
        }
        return nav, cents
    except Exception as exc:
        log.warning("no navigation mesh for %s: %s", map_name, type(exc).__name__)
        return None


def _shortest(map_name: str):
    got = _nav(map_name)
    if got is None:
        return None
    nav, cents = got

    from stratmax.services.positioning import _checker

    vc = _checker(map_name)

    def clear(a: np.ndarray, b: np.ndarray) -> bool:  # straight walkable line ~ line of sight at knee height
        if math.dist(a, b) > 2500 or abs(a[2] - b[2]) > 64:
            return False
        return bool(vc.is_visible((a[0], a[1], a[2] + 24), (b[0], b[1], b[2] + 24)))

    def shortest(start: tuple, end: tuple) -> float | None:
        try:
            return M.nav_length(cents, nav.find_path(start, end), start, end, clear if vc is not None else None)
        except Exception:
            return None

    return shortest


def _walk(map_name: str):
    """Walking route length between two points on the navigation mesh (centre to centre), or None."""
    got = _nav(map_name)
    if got is None:
        return None
    nav, cents = got

    def walk(a: tuple, b: tuple) -> float | None:
        try:
            ids = nav.find_path(a, b)
        except Exception:
            return None
        if not ids:
            return None
        if len(ids) == 1:
            return math.dist(a, b)
        return M.nav_length(cents, ids, a, b)

    return walk


# --- report ----------------------------------------------------------------------------------------------------------


def _pct(n: int, d: int) -> float | None:
    return round(n / d * 100, 1) if d else None


def _mean(s: pl.Series) -> float | None:
    return round(float(s.mean()), 2) if s.len() else None


def _won_pct(df: pl.DataFrame, col: str = "won_round") -> float | None:
    return _pct(int(df[col].sum()), df.height) if df.height else None


def movement_report(app: App, player: str, q: Query) -> dict[str, Any]:
    from stratmax.services.positioning import duels_for

    a = Analysis(app)
    if not q.map_name:
        raise AnalysisError("movement needs a map (spots and positions are per map), e.g. map=nuke")
    sid, name = a.resolve_player(player)
    matches = a.matches(q)
    fr = load_frames(app.layout, matches, ("kills", "damages", "blinds", "grenades", "smokes", "fires"), app.timeout)
    facts = a.apply(a.facts(fr), q)
    mine = facts.filter(pl.col("steamid") == sid).with_columns(pl.col("round_num").cast(pl.Int64))
    if mine.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    keys = ["match_id", "round_num"]
    my_rounds = mine.select(*keys)
    mv = a.cfg.movement
    ev, tc = a.cfg.confidence.events, a.cfg.confidence.timings
    zs_all, zmaps = _positions(a, fr, None)
    zm = next(iter(zmaps.values()))
    zs_all = zs_all.with_columns(pl.col("round_num").cast(pl.Int64))
    zs = zs_all.filter(pl.col("steamid") == sid).join(my_rounds, on=keys)

    # time to position (+ teammates, + effect on rounds)
    usual = M.usual_zones(zs, a.cfg.timings.setup_seconds)
    ttp = M.time_to_position(zs, usual, mv.late_margin_s).join(mine.select(*keys, "won_round"), on=keys, how="left")
    ttp_blocks = {}
    for side in ("T", "CT"):
        g = ttp.filter(pl.col("side") == side)
        u = usual.filter(pl.col("side") == side)
        if g.height == 0 or u.height == 0:
            continue
        reached = g.filter(pl.col("reach_s").is_not_null())
        late = reached.filter(pl.col("late"))
        on_time = reached.filter(~pl.col("late"))
        ttp_blocks[side] = {
            "usual_zone": zm.display_name(u["usual_zone"][0]),
            "usual_share": round(float(u["usual_share"][0]), 2),
            "median_seconds": round(float(reached["reach_s"].median()), 1) if reached.height else None,
            "rounds_reached": reached.height,
            "rounds_not_reached": g.height - reached.height,
            "late_rounds": late.height,
            "confidence": tc.level(reached.height),
            "round_win_pct_on_time": _won_pct(on_time),
            "round_win_pct_late": _won_pct(late),
            "late_rounds_list": [
                {"match_id": r["match_id"], "round": r["round_num"], "seconds": round(r["reach_s"], 1)}
                for r in late.sort(*keys).to_dicts()
            ],
        }
    # teammates' medians for comparison (same rounds, same team)
    mates = (
        fr.player_rounds.with_columns(pl.col("round_num").cast(pl.Int64))
        .join(
            fr.player_rounds.filter(pl.col("steamid") == sid).select(
                "match_id", pl.col("round_num").cast(pl.Int64), my_team="team_key"
            ),
            on=keys,
        )
        .filter((pl.col("team_key") == pl.col("my_team")) & (pl.col("steamid") != sid))
        .select(*keys, "steamid")
    )
    zm8 = zs_all.join(mates, on=[*keys, "steamid"])
    if zm8.height:
        mu = M.usual_zones(zm8, a.cfg.timings.setup_seconds)
        mt = M.time_to_position(zm8, mu, mv.late_margin_s)
        for side, blk in ttp_blocks.items():
            med = mt.filter(pl.col("side") == side).group_by("steamid").agg(pl.col("reach_s").median())
            blk["teammates_median_seconds"] = (
                round(float(med["reach_s"].median()), 1) if med["reach_s"].drop_nulls().len() else None
            )

    # counter-strafing
    js_all, sh_all = _all_movement(a, matches)
    sh = (
        sh_all.filter(pl.col("steamid") == sid)
        .with_columns(pl.col("round_num").cast(pl.Int64))
        .join(my_rounds, on=keys)
        if sh_all.height
        else sh_all
    )
    _speeds, frac, wtable = load_weapon_movement(app.settings.config_dir)
    known = sh.filter(pl.col("accurate").is_not_null()) if sh.height else sh
    cs = {
        "shots": known.height,
        "accurate_speed_pct": _pct(int(known["accurate"].sum()), known.height) if known.height else None,
        "median_speed": round(float(known["speed"].median()), 0) if known.height else None,
        "confidence": ev.level(known.height),
        "by_weapon": [
            {"weapon": w, "shots": int(n), "accurate_speed_pct": _pct(int(k), int(n))}
            for w, n, k in known.group_by("weapon")
            .agg(pl.len(), pl.col("accurate").sum())
            .sort(["len", "weapon"], descending=[True, False])
            .head(6)
            .rows()
        ]
        if known.height
        else [],
        "rule": f"accurate speed = at most {frac:.0%} of the weapon's max speed (config/weapon_movement.yaml {wtable}, "
        "values not yet checked in game)",
    }
    dl, _m, _z = duels_for(a, q)
    md = dl.filter(pl.col("steamid") == sid) if dl.height else dl
    if md.height and "speed_at_first_shot" in md.columns:
        d = (
            md.filter(pl.col("speed_at_first_shot").is_not_null() & pl.col("weapon_hit").is_not_null())
            .with_columns(mx=pl.col("weapon_hit").replace_strict(_speeds, default=None, return_dtype=pl.Float64))
            .filter(pl.col("mx").is_not_null())
            .with_columns(acc=pl.col("speed_at_first_shot") <= pl.col("mx") * frac)
        )
        dec = d.filter(pl.col("result").is_in(["won", "lost"]))
        for label, g in (("accurate", dec.filter(pl.col("acc"))), ("moving", dec.filter(~pl.col("acc")))):
            cs[f"duel_win_pct_first_shot_{label}"] = {
                "win_pct": _pct(int((g["result"] == "won").sum()), g.height),
                "duels": g.height,
                "confidence": ev.level(g.height),
            }

    # peek style (duels where the player had sideways movement data at first sight)
    peeks = {}
    if md.height and "lateral_speed" in md.columns:
        p = md.filter(pl.col("lateral_speed").is_not_null()).with_columns(
            style=pl.struct("lateral_speed", "direction_changes").map_elements(
                lambda s: M.peek_style(s["lateral_speed"], s["direction_changes"]), return_dtype=pl.String
            )
        )
        for style, g in p.group_by("style"):
            dec = g.filter(pl.col("result").is_in(["won", "lost"]))
            peeks[style[0]] = {
                "duels": g.height,
                "decided": dec.height,
                "win_pct": _pct(int((dec["result"] == "won").sum()), dec.height),
                "confidence": ev.level(dec.height),
                "top_zones": [
                    zm.display_name(z)
                    for z, _n in g.group_by("zone").len().sort(["len", "zone"], descending=[True, False]).head(3).rows()
                ],
            }

    # jumps at known spots
    all_spots, jversion = load_jump_spots(app.settings.mapdata_dir, zm.map_name)
    spots = jump_only(all_spots)
    jumps_block: dict[str, Any]
    mj = (
        js_all.filter(pl.col("steamid") == sid)
        .with_columns(pl.col("round_num").cast(pl.Int64))
        .join(my_rounds, on=keys)
        if js_all.height
        else js_all
    )
    if not spots:
        jumps_block = {
            "missing": f"no jump spots file for {zm.map_name} yet: `stratmax jumps discover {zm.map_name}` drafts one "
            "from the stored demos for the owner to name",
            "jumps_seen": mj.height,
        }
    else:
        tr = float(fr.tick_rates["tick_rate"][0])
        att = M.judge_attempts(mj, spots, tr, mv.spot_radius, mv.spot_heading_tol, mv.spot_gain_tol, mv.retry_s)
        jumps_block = {"spots_file": f"mapdata/{zm.map_name}/jumps@{jversion}.yaml", **_jump_summary(att, spots, ev)}

    # sound discipline
    hurt_d = fr.tables["damages"].select(
        "match_id", pl.col("round_num").cast(pl.Int64), steamid=pl.col("victim_steamid").cast(pl.UInt64), tick="tick"
    )
    rounds_t = fr.rounds.select("match_id", pl.col("round_num").cast(pl.Int64), "freeze_end_tick").join(
        fr.tick_rates, on="match_id"
    )
    hurt = hurt_d.join(rounds_t, on=keys).select(
        *keys, "steamid", seconds=(pl.col("tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate")
    )
    speedy = M.sample_speeds(zs_all)
    loud = M.loud_moments(speedy, hurt, mv.loud_speed, mv.hear_range, mv.found_s)
    ml = (
        mine.select(*keys, "won_round")
        .join(loud.filter(pl.col("steamid") == sid), on=keys, how="left")
        .with_columns(pl.col("loud_moments").fill_null(0), pl.col("found_after").fill_null(0))
    )
    total_loud = int(ml["loud_moments"].sum())
    sound = {
        "rounds": ml.height,
        "loud_moments_per_round": round(total_loud / ml.height, 2) if ml.height else None,
        "followed_by_being_hit_pct": _pct(int(ml["found_after"].sum()), total_loud),
        "moments": total_loud,
        "confidence": ev.level(total_loud),
        "loud_moments_per_round_in_won_rounds": _mean(ml.filter(pl.col("won_round"))["loud_moments"]),
        "loud_moments_per_round_in_lost_rounds": _mean(ml.filter(~pl.col("won_round"))["loud_moments"]),
        "rule": f"running faster than {mv.loud_speed:g} u/s with an alive enemy within {mv.hear_range:g} units",
    }

    # routes
    rt = M.routes(zs, ttp, _shortest(zm.map_name))
    routes = (
        {
            "rounds": rt.filter(pl.col("ratio").is_not_null()).height,
            "median_ratio": round(float(rt["ratio"].median()), 2) if rt["ratio"].drop_nulls().len() else None,
            "rounds_over_1_5": int((rt["ratio"] > 1.5).sum()),
            "meaning": "walked distance from the freeze-end spot to the usual zone / shortest route on the map "
            "(1.0 = shortest; above 1.5 = a long way round)",
        }
        if rt.height
        else {"missing": "no navigation mesh for this map, or the usual zone was never reached"}
    )

    # predictability: same spot, enemy utility at it, results over the match
    pred = _predictability(a, fr, zs, usual, md, mv.utility_near, zm)

    body = {
        "player": {"steamid": str(sid), "name": name},
        "map": zm.map_name,
        "grades": GRADES_MISSING,
        "time_to_position": ttp_blocks,
        "counter_strafing": cs,
        "peek_style": peeks,
        "jumps": jumps_block,
        "sound": sound,
        "routes": routes,
        "predictability": pred,
    }
    notes = [READING, "glossary 'movement' has every definition"]
    used = matches.filter(pl.col("match_id").is_in(mine["match_id"].unique().to_list()))
    return a.envelope(q, used, mine.height, body, notes)


def _jump_summary(att: pl.DataFrame, spots: list[dict[str, Any]], ev, cs2: dict | None = None) -> dict[str, Any]:
    cs2 = cs2 or {}
    if att.height == 0:
        return {"attempts": 0, "by_spot": []}
    names = {s["id"]: s["name"] for s in spots}
    by = []
    for (spot,), g in att.group_by(["spot"]):
        made = int(g["made"].sum())
        by.append(
            {
                "spot": spot,
                "name": names.get(spot, spot),
                "attempts": g.height,
                "made": made,
                "missed": g.height - made,
                "success_pct": _pct(made, g.height),
                "retries": int(g["retry"].sum()),
                "time_lost_s": round(float(g["time_lost_s"].sum()), 1) if g["time_lost_s"].drop_nulls().len() else 0.0,
                "fall_damage": int(g["fall_damage"].sum()) if "fall_damage" in g.columns else None,
                "confidence": ev.level(g.height),
                "misses": [
                    {
                        "match_id": r["match_id"],
                        "round": r["round_num"],
                        "cs2_round": cs2.get((r["match_id"], int(r["round_num"]))),
                        "tick": r["takeoff_tick"],
                    }
                    for r in g.filter(~pl.col("made")).sort("match_id", "takeoff_tick").to_dicts()
                ],
            }
        )
    made = int(att["made"].sum())
    return {
        "attempts": att.height,
        "made": made,
        "success_pct": _pct(made, att.height),
        "by_spot": sorted(by, key=lambda r: (-r["attempts"], str(r["spot"]))),
    }


def _predictability(a: Analysis, fr, zs, usual, md, near: float, zm) -> dict[str, Any]:
    out = {}
    if usual.height == 0:
        return out
    setup = (
        zs.filter((pl.col("seconds") >= a.cfg.timings.setup_seconds) & pl.col("zone").is_not_null())
        .sort("tick")
        .group_by("match_id", "round_num", "steamid", maintain_order=True)
        .first()
    )
    rounds_meta = fr.rounds.select("match_id", pl.col("round_num").cast(pl.Int64), "freeze_end_tick").join(
        fr.tick_rates, on="match_id"
    )
    max_rounds = 24
    for u in usual.to_dicts():
        side, zone = u["side"], u["usual_zone"]
        at = setup.filter((pl.col("side") == side) & (pl.col("zone") == zone))
        if at.height == 0:
            continue
        cx, cy = float(at["X"].median()), float(at["Y"].median())
        their = []
        for tbl in ("smokes", "fires"):
            df = fr.tables.get(tbl, pl.DataFrame())
            if df.height:
                their.append(
                    df.select(
                        "match_id", pl.col("round_num").cast(pl.Int64), "start_tick", "x", "y", side_t="thrower_side"
                    )
                )
        util = pl.concat(their) if their else pl.DataFrame()
        rounds_side = zs.filter(pl.col("side") == side).select("match_id", "round_num").unique()
        per_half = {}
        if util.height:
            u2 = (
                util.join(rounds_side, on=["match_id", "round_num"])
                .join(rounds_meta, on=["match_id", "round_num"])
                .filter(
                    ((pl.col("x") - cx) ** 2 + (pl.col("y") - cy) ** 2).sqrt().le(near)
                    & ((pl.col("start_tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate") <= 40)
                    & ((pl.col("side_t") == "counter-terrorist") != (side == "CT"))  # thrown by the enemy
                )
            )
            for half, cond in (
                ("first_half", pl.col("round_num") <= max_rounds // 2),
                ("second_half", pl.col("round_num") > max_rounds // 2),
            ):
                n_r = rounds_side.filter(cond).height
                per_half[half] = {
                    "rounds": n_r,
                    "enemy_smokes_or_fires_per_round": round(u2.filter(cond).height / n_r, 2) if n_r else None,
                }
        dz = md.filter((pl.col("zone") == zone) & (pl.col("side") == side)) if md.height else md
        duel_half = {}
        for half, cond in (
            ("first_half", pl.col("round_num") <= max_rounds // 2),
            ("second_half", pl.col("round_num") > max_rounds // 2),
        ):
            g = dz.filter(cond & pl.col("result").is_in(["won", "lost"])) if dz.height else dz
            duel_half[half] = {
                "decided": g.height,
                "win_pct": _pct(int((g["result"] == "won").sum()), g.height) if g.height else None,
            }
        out[side] = {
            "usual_zone": zm.display_name(zone),
            "same_spot_share": round(float(u["usual_share"]), 2),
            "of_rounds": int(u["of_rounds"]),
            "enemy_utility_at_spot": per_half or None,
            "duels_at_spot": duel_half,
            "meaning": "how often the player sets up in the same zone; enemy smokes/fires landing within "
            f"{near:g} units of their usual spot in the first 40 s; and duel results there, first vs second half",
        }
    return out


def jump_stats(app: App, player: str, q: Query, spot: str | None = None) -> dict[str, Any]:
    a = Analysis(app)
    if not q.map_name:
        raise AnalysisError("jump stats need a map, e.g. map=nuke")
    sid, name = a.resolve_player(player)
    matches = a.matches(q)
    m = norm_map(q.map_name)
    spots, jversion = load_jump_spots(app.settings.mapdata_dir, m)
    spots = jump_only(spots)
    if not spots:
        raise AnalysisError(f"no jump spots file for {m} yet: run `stratmax jumps discover {m.removeprefix('de_')}`")
    if spot:
        key = spot.strip().lower()
        chosen = [s for s in spots if key in (s["id"].lower(), s["name"].lower())]
        if not chosen:
            raise AnalysisError(f"no jump spot {spot!r}; spots: {', '.join(s['name'] for s in spots)}")
        spots = chosen
    js_all, _sh = _all_movement(a, matches)
    mj = js_all.filter(pl.col("steamid") == sid) if js_all.height else js_all
    tr = float(load_frames(app.layout, matches.head(1), (), app.timeout).tick_rates["tick_rate"][0])
    mv = a.cfg.movement
    att = M.judge_attempts(mj, spots, tr, mv.spot_radius, mv.spot_heading_tol, mv.spot_gain_tol, mv.retry_s)
    body = {
        "player": {"steamid": str(sid), "name": name},
        "map": m,
        "spots_file": f"mapdata/{m}/jumps@{jversion}.yaml",
        **_jump_summary(att, spots, a.cfg.confidence.events, demo_rounds(app, matches["match_id"].to_list())),
    }
    return a.envelope(q, matches, att.select("match_id", "round_num").n_unique() if att.height else 0, body, [READING])


def discover_jump_spots(app: App, map_name: str) -> dict[str, Any]:
    """Draft mapdata/<map>/jumps@<today>.yaml from climbing jumps in every stored match of the map."""
    a = Analysis(app)
    m = norm_map(map_name)
    matches = a.matches(Query(map_name=m, scope="all"))
    js, _sh = _all_movement(a, matches)
    spots = M.discover_spots(js, a.cfg.movement.min_climbs, walk=_walk(m)) if js.height else []
    if not spots:
        raise AnalysisError(f"no place on {m} has {a.cfg.movement.min_climbs}+ climbing jumps in the stored demos yet")
    zm = a.zone_maps([m])[m]
    # name each end by the zone of the nearest stored position (zones need the game's place name there)
    samples = zm.assign(position_samples(app.layout, matches["match_id"][0], 32, app.timeout))
    sx, sy, sz = (samples[c].to_numpy() for c in ("X", "Y", "Z"))
    szone = samples["zone"].to_list()

    def zone_at(p: list) -> str | None:
        i = int(np.argmin((sx - p[0]) ** 2 + (sy - p[1]) ** 2 + (4 * (sz - p[2])) ** 2))
        return zm.display_name(szone[i])

    for s in spots:
        s["zone_from"] = zone_at(s["takeoff"])
        s["zone_to"] = zone_at(s["landing"])
    path = write_jump_spots(app.settings.mapdata_dir, m, spots, a.cfg.movement.min_climbs)
    return {"map": m, "file": str(path), "spots": spots, "matches_used": matches.height}


__all__ = ["discover_jump_spots", "jump_stats", "match_movement", "movement_report"]


def jump_spots_picture(app: App, map_name: str) -> dict[str, Any]:
    """docs/maps/<map>-jumps.png: every jump spot as a numbered arrow on the radar, for naming them."""
    from stratmax.maps.picture import jump_picture

    m = norm_map(map_name)
    spots, version = load_jump_spots(app.settings.mapdata_dir, m)
    if not spots:
        raise AnalysisError(
            f"no jump spots for {m} yet: draft them first (Maps > Map editor / `stratmax jumps discover`)"
        )
    out = app.settings.project_root / "docs" / "maps" / f"{m}-jumps.png"
    res = jump_picture(m, spots, out)
    return {**res, "map": m, "file": f"mapdata/{m}/jumps@{version}.yaml", "list": spots}


def edit_jump_spot(
    app: App,
    map_name: str,
    spot: str,
    name: str | None = None,
    purpose: str | None = None,
    kind: str | None = None,
    delete: bool = False,
) -> dict[str, Any]:
    from stratmax.maps.jumps import edit_jump_spot as edit

    return edit(app.settings.mapdata_dir, norm_map(map_name), spot, name, purpose, kind, delete)
