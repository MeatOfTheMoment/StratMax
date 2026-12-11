"""Positioning (Phase 4a, D-070, D-071): duels with context per match (cached), a player's results by zone with best
and worst spots and contributing factors, and every duel in one zone for a player or a team."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

import numpy as np
import polars as pl

from stratmax.analytics import duels as D
from stratmax.analytics import vision as V
from stratmax.analytics.buy_types import FILTER_ALIASES
from stratmax.analytics.stats import without_server_slays
from stratmax.maps.zones import ZoneMap
from stratmax.queries.load import load_frames
from stratmax.services.analysis import Analysis, AnalysisError, Query, _named, _positions
from stratmax.services.core import App
from stratmax.storage import catalog, parquet

log = logging.getLogger("stratmax.positioning")
DUEL_TABLES = ("kills", "damages", "shots", "blinds", "smokes", "fires")
READING = (
    "duel results with their context are contributing factors with sample sizes, never proven causes; exposure and "
    "trade support use static map geometry (smokes as spheres; doors, bullet penetration and sound are not modelled)"
)


@lru_cache(maxsize=4)
def _checker(map_name: str):
    """awpy's line-of-sight checker for a map (geometry downloaded on first use, D-070), or None."""
    try:
        from awpy import VisibilityChecker

        return VisibilityChecker(map_name)
    except Exception as exc:
        log.warning("no line-of-sight geometry for %s: %s", map_name, type(exc).__name__)
        return None


def _visible(map_name: str):
    vc = _checker(map_name)
    if vc is None:
        return None

    def visible(starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
        return np.asarray(vc.is_visible_many(starts.astype(float), ends.astype(float)), dtype=bool)

    return visible


def _settings(a: Analysis) -> D.DuelSettings:
    c = a.cfg.duels
    return D.DuelSettings(c.gap_s, c.trade_range, c.alone_range, c.lookback_s)


def _cache_path(app: App, match_id: str, zm: ZoneMap, size: int):
    return app.layout.cache / "duels" / f"{match_id}_v{D.VERSION}_z{zm.version or 'none'}{zm.digest}_{size}.parquet"


def match_duels(a: Analysis, match: pl.DataFrame, zm: ZoneMap) -> pl.DataFrame:
    """Duel sides with context and zone for one match (row of `matches`), cached under data/cache/duels."""
    app = a.app
    mid = match["match_id"][0]
    with catalog.read(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT path, bytes FROM match_artifacts WHERE match_id = ? AND table_name = 'ticks'", [mid]
        ).fetchone()
    if not row:
        return pl.DataFrame()
    cache = _cache_path(app, mid, zm, int(row[1] or 0))
    if cache.exists():
        return pl.read_parquet(cache)
    fr = load_frames(app.layout, match, DUEL_TABLES, app.timeout)
    tick_rate = float(fr.tick_rates["tick_rate"][0])
    kills = without_server_slays(fr.tables["kills"])
    duels = D.build_duels(fr.tables["damages"], kills, tick_rate, a.cfg.duels.gap_s)
    if duels.height == 0:
        return pl.DataFrame()
    sd = D.sides(duels)
    shots = fr.tables.get("shots", pl.DataFrame())
    need = D.needed_ticks(sd, shots, tick_rate, _settings(a))
    path = (app.layout.root / row[0]).as_posix().replace("'", "''")
    cols = ", ".join(D.TICK_COLS)
    ticks = parquet.query(f"SELECT {cols} FROM read_parquet('{path}')").filter(pl.col("tick").is_in(need))  # noqa: S608
    teams = fr.player_rounds.select("round_num", "steamid", "team_key", "side")
    out = D.context(
        sd,
        ticks,
        teams,
        shots,
        fr.tables.get("blinds", pl.DataFrame()),
        fr.tables.get("smokes", pl.DataFrame()),
        fr.tables.get("fires", pl.DataFrame()),
        _visible(zm.map_name),
        tick_rate,
        _settings(a),
    )
    for c, dt in (
        ("x", pl.Float64),
        ("y", pl.Float64),
        ("z", pl.Float64),
        ("place", pl.String),
        ("weapon_held", pl.String),
    ):
        if c not in out.columns:
            out = out.with_columns(pl.lit(None, dtype=dt).alias(c))
    # weapon = the one in hand when the duel started (readable names); weapon_hit = the first one that hit, if any
    out = out.rename({"weapon": "weapon_hit"}).with_columns(
        weapon=pl.coalesce(pl.col("weapon_held"), pl.col("weapon_hit"))
    )
    zoned = zm.assign(
        out.with_columns(X=pl.col("x").fill_null(0.0), Y=pl.col("y").fill_null(0.0), Z=pl.col("z").fill_null(0.0)),
        place="place",
    ).drop("X", "Y", "Z")
    zoned = zoned.with_columns(zone=pl.when(pl.col("x").is_null()).then(None).otherwise(pl.col("zone")))
    zoned = zoned.join(
        teams.with_columns(pl.col("round_num").cast(pl.Int64), pl.col("steamid").cast(pl.UInt64)),
        on=["round_num", "steamid"],
        how="left",
    ).with_columns(
        match_id=pl.lit(mid),
        seconds=(
            pl.col("start_tick")
            - pl.col("round_num").replace_strict(
                dict(fr.rounds.select(pl.col("round_num").cast(pl.Int64), "freeze_end_tick").iter_rows()), default=None
            )
        )
        / tick_rate,
        line_of_sight=pl.lit(_checker(zm.map_name) is not None),
    )
    cache.parent.mkdir(parents=True, exist_ok=True)
    for stale in cache.parent.glob(f"{mid}_*.parquet"):  # older definitions or zone files
        stale.unlink(missing_ok=True)
    zoned.write_parquet(cache)
    return zoned


def duels_for(a: Analysis, q: Query) -> tuple[pl.DataFrame, pl.DataFrame, dict[str, ZoneMap]]:
    if not q.map_name:
        raise AnalysisError("positioning needs a map (zones are per map), e.g. map=nuke")
    matches = a.matches(q)
    zmaps = a.zone_maps(matches["map_name"].unique().to_list())
    parts = []
    for m in matches.iter_slices(1):
        d = match_duels(a, m, zmaps[m["map_name"][0]])
        if d.height:
            parts.append(d)
    return (pl.concat(parts, how="diagonal_relaxed") if parts else pl.DataFrame()), matches, zmaps


def _factors(lost: pl.DataFrame, c) -> dict[str, int]:
    def n(expr) -> int:
        return int(lost.select(expr.fill_null(False).sum()).item()) if lost.height else 0

    others = pl.col("teammates_alive") > 0 if "teammates_alive" in lost.columns else pl.lit(True)
    out = {
        # the last one alive can't be traded or have company: those duels are counted apart
        "last_alive": n(pl.col("teammates_alive") == 0) if "teammates_alive" in lost.columns else None,
        "no_trade_support": n((pl.col("trade_support") == 0) & others) if "trade_support" in lost.columns else None,
        "alone": n(pl.col("alone") & others),
        "exposed_to_2_or_more": n(pl.col("exposed_to") >= 2) if "exposed_to" in lost.columns else None,
        "blinded": n(pl.col("blinded")),
        "moving_at_first_shot": n(pl.col("speed_at_first_shot") > c.moving_speed),
        "low_health": n(pl.col("health") < c.low_health),
        "smoke_between": n(pl.col("smoke_between")),
        "in_fire": n(pl.col("in_fire")),
        "opponent_hit_first": n(~pl.col("hit_first")),
    }
    return {k: v for k, v in out.items() if v is not None}


FACTOR_WORDS = {
    "last_alive": "the last player alive on the team",
    "no_trade_support": "no teammate could trade (teammates alive)",
    "alone": "no teammate within {alone} units",
    "exposed_to_2_or_more": "visible to 2 or more enemies",
    "blinded": "the player was flashed",
    "moving_at_first_shot": "moving faster than {moving} u/s at the first shot",
    "low_health": "under {low} health going in",
    "smoke_between": "a smoke between them",
    "in_fire": "standing in fire",
    "opponent_hit_first": "the opponent hit first",
}


def _zone_block(g: pl.DataFrame, a: Analysis) -> dict[str, Any]:
    ev = a.cfg.confidence.events
    won = int((g["result"] == "won").sum())
    lost = int((g["result"] == "lost").sum())
    decided = won + lost
    ang = g["crosshair_angle"].drop_nulls() if "crosshair_angle" in g.columns else pl.Series([], dtype=pl.Float64)
    spd = g["speed_at_first_shot"].drop_nulls() if "speed_at_first_shot" in g.columns else pl.Series([])
    return {
        "duels": g.height,
        "won": won,
        "lost": lost,
        "other_or_disengaged": g.height - decided,
        "win_pct": round(won / decided * 100, 1) if decided else None,
        "confidence": ev.level(decided),
        "damage_dealt": int(g["dmg_dealt"].sum()),
        "damage_taken": int(g["dmg_taken"].sum()),
        "rounds": g.select("match_id", "round_num").n_unique(),
        "median_crosshair_angle": round(float(ang.median()), 1) if ang.len() else None,
        "median_speed_at_first_shot": round(float(spd.median()), 0) if spd.len() else None,
        "median_distance": round(float(g["distance"].median()), 0)
        if "distance" in g.columns and g["distance"].drop_nulls().len()
        else None,
    }


def positioning_report(app: App, player: str, q: Query) -> dict[str, Any]:
    a = Analysis(app)
    sid, name = a.resolve_player(player)
    dl, matches, zmaps = duels_for(a, q)
    zm = next(iter(zmaps.values()))
    mine = dl.filter(pl.col("steamid") == sid) if dl.height else dl
    if q.side and mine.height:
        mine = mine.filter(pl.col("side") == q.side.upper())
    if q.round_type and mine.height:
        buys = a.buy_types(load_frames(app.layout, matches, (), app.timeout)).with_columns(
            pl.col("round_num").cast(pl.Int64)
        )
        mine = mine.join(buys, on=["match_id", "round_num", "team_key"], how="left").filter(
            pl.col("buy_type").is_in(list(FILTER_ALIASES.get(q.round_type, (q.round_type,))))
        )
    if mine.height == 0:
        raise AnalysisError(f"{name} has no duels that fit these filters")
    c = a.cfg.duels
    words = {
        k: v.format(alone=int(c.alone_range), moving=int(c.moving_speed), low=c.low_health)
        for k, v in FACTOR_WORDS.items()
    }
    # per zone
    zones = []
    for (zone,), g in mine.filter(pl.col("zone").is_not_null()).group_by(["zone"]):
        blk = {"zone": zone, **_zone_block(g, a)}
        lost = g.filter(pl.col("result") == "lost")
        if lost.height:
            f = _factors(lost, c)
            blk["in_lost_duels"] = f
            top = sorted(((k, v) for k, v in f.items() if v), key=lambda kv: (-kv[1], kv[0]))[:2]
            if top:
                blk["observation"] = (
                    f"lost {lost.height} of {blk['won'] + blk['lost']} decided duels here; "
                    + "; ".join(f"in {v} {words[k]}" for k, v in top)
                )
        zones.append(blk)
    zones.sort(key=lambda r: (-r["duels"], r["zone"]))  # ties: by zone id (D-150)
    rated = [z for z in zones if z["win_pct"] is not None and z["won"] + z["lost"] >= c.min_duels_for_spot]
    overall = _zone_block(mine, a)["win_pct"] or 0.0
    # best / worst = clearly above / below the player's own overall duel win rate on this map
    best = sorted((z for z in rated if z["win_pct"] > overall), key=lambda z: (-z["win_pct"], -z["duels"], z["zone"]))
    worst = sorted((z for z in rated if z["win_pct"] < overall), key=lambda z: (z["win_pct"], -z["duels"], z["zone"]))
    best, worst = best[:3], worst[:3]
    # deaths, trades and round results by zone (all deaths and kills, not only duels)
    fr = load_frames(app.layout, matches, ("kills",), app.timeout)
    zs, _ = _positions(a, fr, sid)
    pr = a.apply(fr.player_rounds.filter(pl.col("steamid") == sid), q)
    kills = without_server_slays(fr.tables["kills"])
    deaths = kills.filter(pl.col("victim_steamid") == sid).select("match_id", "round_num", "tick", "victim_traded")
    kz = V.with_zone(
        deaths.with_columns(won=pl.lit(False), steamid=pl.lit(sid, dtype=pl.UInt64)).drop("victim_traded"), zs
    ).join(deaths.with_columns(pl.col("round_num").cast(pl.Int64)), on=["match_id", "round_num", "tick"], how="left")
    trades = kills.filter((pl.col("attacker_steamid") == sid) & pl.col("is_trade").fill_null(False)).select(
        "match_id", "round_num", "tick"
    )
    tz = V.with_zone(trades.with_columns(won=pl.lit(True), steamid=pl.lit(sid, dtype=pl.UInt64)), zs)
    present = (
        zs.join(pr.select("match_id", "round_num"), on=["match_id", "round_num"])
        .select("match_id", pl.col("round_num").cast(pl.Int64), "zone")
        .unique()
        if zs.height
        else pl.DataFrame(schema={"match_id": pl.String, "round_num": pl.Int64, "zone": pl.String})
    )
    facts = a.facts(load_frames(app.layout, matches, ("kills", "damages", "blinds", "grenades"), app.timeout))
    res = facts.filter(pl.col("steamid") == sid).select(
        "match_id", pl.col("round_num").cast(pl.Int64), "won_round", "survived"
    )
    pz = present.join(res, on=["match_id", "round_num"], how="inner")
    by_zone_rounds = {
        z: (int(n), int(w), int(s))
        for z, n, w, s in pz.group_by("zone").agg(pl.len(), pl.col("won_round").sum(), pl.col("survived").sum()).rows()
    }
    dz = {
        z: (int(n), int(t))
        for z, n, t in kz.group_by("zone").agg(pl.len(), pl.col("victim_traded").fill_null(False).sum()).rows()
    }
    tzc = dict(tz.group_by("zone").len().rows())
    rc = a.cfg.confidence.rounds
    for z in zones:
        n, w, s = by_zone_rounds.get(z["zone"], (0, 0, 0))
        d, t = dz.get(z["zone"], (0, 0))
        z["rounds_played_through"] = {
            "rounds": n,
            "round_win_pct": round(w / n * 100, 1) if n else None,
            "survival_pct": round(s / n * 100, 1) if n else None,
            "confidence": rc.level(n),
        }
        z["deaths"] = d
        z["deaths_traded_pct"] = round(t / d * 100, 1) if d else None
        z["kills_that_traded_a_teammate"] = int(tzc.get(z["zone"], 0))
    named = _named(zones, zmaps)
    for lst in (best, worst):
        for z in lst:
            z.setdefault("zone_name", zm.display_name(z["zone"]))
    body = {
        "player": {"steamid": str(sid), "name": name},
        "map": zm.map_name,
        "duels": _zone_block(mine, a),
        "duels_with_context": {
            "line_of_sight": bool(mine["line_of_sight"].all()) if "line_of_sight" in mine.columns else False,
            "in_lost_duels": _factors(mine.filter(pl.col("result") == "lost"), c),
        },
        "by_zone": named,
        "best_spots": [{"zone": z["zone_name"], "win_pct": z["win_pct"], "duels": z["won"] + z["lost"]} for z in best],
        "worst_spots": [
            {
                "zone": z["zone_name"],
                "win_pct": z["win_pct"],
                "duels": z["won"] + z["lost"],
                "observation": z.get("observation"),
            }
            for z in worst
        ],
    }
    notes = [
        READING,
        "a duel = an exchange of gun damage between two enemies, hits no more than "
        f"{c.gap_s:g} s apart; won/lost = who killed whom; see glossary 'duel'",
        f"best/worst spots need at least {c.min_duels_for_spot} decided duels; get_zone_performance lists every duel",
    ]
    if not body["duels_with_context"]["line_of_sight"]:
        notes.append(
            "line-of-sight geometry was missing for some matches: exposure and trade support are left out there"
        )
    used = matches.filter(pl.col("match_id").is_in(mine["match_id"].unique().to_list()))
    return a.envelope(q, used, mine.select("match_id", "round_num").n_unique(), body, notes)


DUEL_FIELDS = (
    "match_id",
    "round_num",
    "start_tick",
    "seconds",
    "side",
    "result",
    "opponent",
    "weapon",
    "weapon_hit",
    "distance",
    "health",
    "armor",
    "hit_first",
    "exposed_to",
    "trade_support",
    "alone",
    "blinded",
    "opponent_blinded_by_team",
    "smoke_between",
    "in_fire",
    "speed_at_first_shot",
    "crosshair_angle",
    "seen_seconds_before_hit",
    "dmg_dealt",
    "dmg_taken",
)


def zone_performance(
    app: App,
    who: str,
    q: Query,
    zone: str,
    *,
    player: str | None = None,
    round_num: int | None = None,
    result: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """Every duel in one zone for a player, or for a team's players, with all context fields.

    `player` (one of a team's players) and `round_num` narrow the duels the summary is about; `result` (won, lost,
    other) and `limit`/`offset` only pick which duels are listed, so a long list can be read a page at a time
    (`duels_listed` says which part and `next_offset` where the next page starts). No limit lists them all.
    """
    from stratmax.services.teams import resolve_team

    a = Analysis(app)
    dl, matches, zmaps = duels_for(a, q)
    zm = next(iter(zmaps.values()))
    key = zone.strip().lower()
    ids = {}
    for spec in zm.places.values():
        ids[spec.get("name", spec["zone"]).lower()] = spec["zone"]
        ids[spec["zone"].lower()] = spec["zone"]
    for p in zm.polygons:
        ids[p.name.lower()] = p.zone
        ids[p.zone.lower()] = p.zone
    seen = dl["zone"].drop_nulls().unique().to_list() if dl.height else []
    zid = ids.get(key) or next((z for z in seen if z.lower() == key), None)
    if zid is None:
        known = sorted({zm.display_name(z) or z for z in seen})
        raise AnalysisError(f"no zone called {zone!r} on {zm.map_name}. Zones with duels: {', '.join(known)}")
    try:
        sid, name = a.resolve_player(who)
        rows = dl.filter((pl.col("steamid") == sid) & (pl.col("zone") == zid))
        subject = {"player": {"steamid": str(sid), "name": name}}
    except AnalysisError:
        tname, pairs = resolve_team(a, who, matches["match_id"].to_list())
        rows = dl.join(pairs, on=["match_id", "team_key"]).filter(pl.col("zone") == zid)
        subject = {"team": {"name": tname}}
    if q.side and rows.height:
        rows = rows.filter(pl.col("side") == q.side.upper())
    if player:
        psid, pname = a.resolve_player(player)
        rows = rows.filter(pl.col("steamid") == psid)
        subject["only_player"] = {"steamid": str(psid), "name": pname}
    if round_num is not None:
        rows = rows.filter(pl.col("round_num") == int(round_num))
    if rows.height == 0:
        raise AnalysisError(f"no duels in {zm.display_name(zid)} for these filters")
    names = _player_names(a, rows["opponent"].unique().to_list() + rows["steamid"].unique().to_list())
    from stratmax.services.core import demo_rounds

    listed = rows
    if result:
        res_key = result.strip().lower()
        if res_key not in ("won", "lost", "other"):
            raise AnalysisError(f"result must be won, lost or other, not {result!r}")
        listed = rows.filter(pl.col("result") == res_key)
    listed = listed.sort("match_id", "round_num", "start_tick")
    total = listed.height
    offset = max(int(offset or 0), 0)
    page = listed.slice(offset, limit) if limit is not None else listed.slice(offset)
    cs2_rounds = demo_rounds(app, page["match_id"].unique().to_list()) if page.height else {}
    duels = []
    for r in page.to_dicts():
        d = {k: r.get(k) for k in DUEL_FIELDS if k in r}
        d["round"] = d.pop("round_num")
        d["cs2_round"] = cs2_rounds.get((d["match_id"], d["round"]))
        d["player"] = names.get(int(r["steamid"]))
        d["opponent"] = names.get(int(r["opponent"]))
        if d.get("seconds") is not None:
            d["seconds"] = round(d["seconds"], 1)
        duels.append(d)
    c = a.cfg.duels
    body = {
        **subject,
        "map": zm.map_name,
        "zone": {"zone": zid, "zone_name": zm.display_name(zid)},
        "summary": _zone_block(rows, a),
        "in_lost_duels": _factors(rows.filter(pl.col("result") == "lost"), c),
        "by_player": _by_player(rows, a, names),
        "duels_listed": {
            "result": result.strip().lower() if result else "all",
            "total": total,
            "offset": offset,
            "shown": len(duels),
            "next_offset": offset + len(duels) if offset + len(duels) < total else None,
        },
        "duels": duels,
    }
    used = matches.filter(pl.col("match_id").is_in(rows["match_id"].unique().to_list()))
    return a.envelope(q, used, rows.select("match_id", "round_num").n_unique(), body, [READING])


def _by_player(rows: pl.DataFrame, a: Analysis, names: dict[int, str]) -> list[dict[str, Any]]:
    """Each player's duels in the zone (won/lost, win %, lost duels without trade support or where the opponent hit
    first), most duels first."""
    out = []
    for (sid,), g in rows.group_by("steamid"):
        b = _zone_block(g, a)
        f = _factors(g.filter(pl.col("result") == "lost"), a.cfg.duels)
        out.append(
            {
                "player": names.get(int(sid)),
                "steamid": str(sid),
                **{k: b[k] for k in ("duels", "won", "lost", "win_pct", "confidence", "damage_dealt", "rounds")},
                "lost_no_trade_support": f.get("no_trade_support"),
                "lost_opponent_hit_first": f.get("opponent_hit_first"),
            }
        )
    return sorted(out, key=lambda x: (-x["duels"], x["player"] or ""))


def _player_names(a: Analysis, ids: list) -> dict[int, str]:
    ids = sorted({int(i) for i in ids if i is not None})
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    with catalog.read(a.app.layout, a.app.timeout) as con:
        return {
            int(s): n
            for s, n in con.execute(
                f"SELECT steamid, last_name FROM players WHERE steamid IN ({marks})",  # noqa: S608 (only ? marks)
                ids,
            ).fetchall()
        }


__all__ = ["match_duels", "positioning_report", "zone_performance"]
