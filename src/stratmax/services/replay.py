"""Round replay as data: a timeline of what happened in a round and a snapshot of every player at a moment.

This is the text form of an overhead 2D replay (the picture form is `replay_frame`), built from the stored tick data,
so an AI client can "watch" a round. Verified against a CS2Lens replay screenshot of the owner's Nuke match
(round 3 at 1:49): every player's money and position matched (D-047). The interactive replay page is Phase 9.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from stratmax.maps.zones import ZoneMap, load_zone_map
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App, resolve_match_id
from stratmax.storage import catalog, parquet

GRENADE_NAMES = {
    "he": "HE grenade",
    "flashbang": "flashbang",
    "smoke": "smoke",
    "molotov": "molotov/incendiary",
    "decoy": "decoy",
}


def _round_info(app: App, match_ref: str, round_num: int) -> dict[str, Any]:
    mid = resolve_match_id(app, match_ref)
    with catalog.read(app.layout, app.timeout) as con:
        m = con.execute(
            "SELECT map_name, tick_rate, team_a_name, team_b_name, played_at FROM matches WHERE match_id = ?", [mid]
        ).fetchone()
        r = con.execute(
            "SELECT round_num, start_tick, freeze_end_tick, end_tick, official_end_tick, winner_side, winner_team_key, "
            "reason, ct_team_key, score_a_before, score_b_before, demo_round "
            "FROM rounds WHERE match_id = ? AND round_num = ?",
            [mid, round_num],
        ).fetchone()
        if r is None:
            n = con.execute("SELECT max(round_num) FROM rounds WHERE match_id = ?", [mid]).fetchone()[0]
            raise AnalysisError(f"match {mid} has rounds 1 to {n}, not {round_num}")
        rt = con.execute(
            "SELECT value FROM match_convars WHERE match_id = ? AND name IN "
            "('mp_roundtime_defuse', 'mp_roundtime') ORDER BY name DESC LIMIT 1",
            [mid],
        ).fetchone()
        names = dict(con.execute("SELECT steamid, name FROM match_players WHERE match_id = ?", [mid]).fetchall())
        arts = dict(con.execute("SELECT table_name, path FROM match_artifacts WHERE match_id = ?", [mid]).fetchall())
        pr = con.execute(
            "SELECT steamid, side, team_key FROM player_rounds WHERE match_id = ? AND round_num = ?", [mid, round_num]
        ).fetchall()
    keys = [
        "round_num",
        "start_tick",
        "freeze_end_tick",
        "end_tick",
        "official_end_tick",
        "winner_side",
        "winner_team_key",
        "reason",
        "ct_team_key",
        "score_a_before",
        "score_b_before",
        "demo_round",
    ]
    rd = dict(zip(keys, r, strict=True))
    return {
        "match_id": mid,
        "map": m[0],
        "tick_rate": float(m[1]),
        "teams": {"A": m[2], "B": m[3]},
        "round": rd,
        "round_seconds": float(rt[0]) * 60 if rt else 115.0,
        "names": {int(k): v for k, v in names.items()},
        "artifacts": arts,
        "players": {int(s): {"side": side, "team_key": tk} for s, side, tk in pr},
    }


def _zone_map(app: App, map_name: str) -> ZoneMap:
    return load_zone_map(app.settings.mapdata_dir, map_name)


def _zone_name(zm: ZoneMap, zone: str | None) -> str | None:
    return zm.display_name(zone) if zone else None


def _read(app: App, info: dict, table: str, where: str) -> pl.DataFrame:
    rel = info["artifacts"].get(table)
    if not rel:
        return pl.DataFrame()
    path = (app.layout.root / rel).as_posix().replace("'", "''")
    return parquet.query(f"SELECT * FROM read_parquet('{path}') WHERE {where}")  # noqa: S608 (fixed fragments)


def _clock(info: dict, tick: int) -> str:
    rd, tr = info["round"], info["tick_rate"]
    left = max(info["round_seconds"] - (tick - rd["freeze_end_tick"]) / tr, 0)
    return f"{int(left // 60)}:{int(left % 60):02d}"


def _seconds(info: dict, tick: int) -> float:
    return round((tick - info["round"]["freeze_end_tick"]) / info["tick_rate"], 1)


def resolve_moment(info: dict, seconds: float | None, clock: str | None) -> int:
    """Tick for `seconds` after freeze end, or for a round clock like "1:49" (time left, as shown in game)."""
    rd, tr = info["round"], info["tick_rate"]
    if clock:
        try:
            mm, ss = clock.strip().split(":")
            left = int(mm) * 60 + float(ss)
        except ValueError as exc:
            raise AnalysisError(f"clock must look like 1:49, not {clock!r}") from exc
        if float(ss).is_integer():
            left += 0.5  # the game shows whole seconds left: "1:49" covers 109.0-109.99 s; take its middle
        seconds = info["round_seconds"] - left
    seconds = 0.0 if seconds is None else float(seconds)
    tick = rd["freeze_end_tick"] + round(seconds * tr)
    last = rd["official_end_tick"] or rd["end_tick"]
    if not rd["start_tick"] <= tick <= last:
        span = (last - rd["freeze_end_tick"]) / tr
        raise AnalysisError(
            f"round {rd['round_num']} runs from freeze time to {span:.0f} s after freeze end; "
            f"{seconds:.0f} s is outside it"
        )
    return tick


def round_timeline(app: App, match_ref: str, round_num: int) -> dict[str, Any]:
    """Everything that happened in a round, in order: kills, bomb, grenades, with times and zones."""
    info = _round_info(app, match_ref, round_num)
    rd, zm = info["round"], _zone_map(app, info["map"])
    rn = int(round_num)
    events: list[dict[str, Any]] = []
    kills = _read(app, info, "kills", f"round_num = {rn}")
    if kills.height:
        if "server_slay" in kills.columns:
            kills = kills.filter(~pl.col("server_slay").fill_null(False))
        for k in kills.sort("tick").to_dicts():
            events.append(
                {
                    "t": _seconds(info, k["tick"]),
                    "clock": _clock(info, k["tick"]),
                    "event": "kill",
                    "attacker": k["attacker_name"],
                    "victim": k["victim_name"],
                    "weapon": k["weapon"],
                    "headshot": bool(k["headshot"]),
                    "trade": bool(k["is_trade"]),
                    "through_smoke": bool(k.get("thrusmoke")),
                    "wallbang": bool(k.get("penetrated")),
                }
            )
    bomb = _read(app, info, "bomb", f"round_num = {rn} AND event IN ('finish_plant', 'defuse', 'start_plant')")
    for b in bomb.sort("tick").to_dicts() if bomb.height else []:
        events.append(
            {
                "t": _seconds(info, b["tick"]),
                "clock": _clock(info, b["tick"]),
                "event": {"finish_plant": "bomb planted", "defuse": "bomb defused", "start_plant": "plant started"}[
                    b["event"]
                ],
                "player": b["name"],
                "site": b.get("bombsite"),
            }
        )
    gren = _read(app, info, "grenades", f"round_num = {rn}")
    if gren.height:
        throws = gren.sort("tick").group_by("entity_id", "entity_serial", "start_tick", maintain_order=True).first()
        for g in throws.to_dicts():
            events.append(
                {
                    "t": _seconds(info, g["start_tick"]),
                    "clock": _clock(info, g["start_tick"]),
                    "event": "grenade",
                    "type": GRENADE_NAMES.get(g["type"], g["type"]),
                    "player": g["thrower_name"],
                }
            )
    events.sort(key=lambda e: e["t"])
    end_s = _seconds(info, rd["end_tick"])
    for e in events:
        if e["t"] > end_s:
            e["after_round_end"] = True  # e.g. a plant or exit frag once the round was already decided
    winner = info["teams"].get(rd["winner_team_key"]) if rd["winner_team_key"] else None
    return {
        "match_id": info["match_id"],
        "map": info["map"],
        "round": rn,
        "cs2_round": info["round"]["demo_round"],  # what CS2's demo player calls this round (D-081)
        "score_before": {
            info["teams"]["A"] or "A": rd["score_a_before"],
            info["teams"]["B"] or "B": rd["score_b_before"],
        },
        "sides": {
            "CT": info["teams"].get(rd["ct_team_key"]),
            "T": info["teams"].get("B" if rd["ct_team_key"] == "A" else "A"),
        },
        "result": {
            "winner": winner,
            "winner_side": rd["winner_side"],
            "reason": rd["reason"],
            "ended_at_s": _seconds(info, rd["end_tick"]),
        },
        "events": events,
        "notes": ["t = seconds after freeze end (negative = during freeze time); clock = round time left"],
        "zones_note": (
            f"zones from mapdata/{info['map']}/zones@{zm.version}.yaml"
            if zm.has_file
            else "zones are the game's place names"
        ),
    }


def round_snapshot(
    app: App, match_ref: str, round_num: int, seconds: float | None = None, clock: str | None = None
) -> dict[str, Any]:
    """Every player at one moment of a round: alive, health, armor, money, weapon, zone and position."""
    info = _round_info(app, match_ref, round_num)
    tick = resolve_moment(info, seconds, clock)
    zm = _zone_map(app, info["map"])
    t = _read(app, info, "ticks", f"tick = {int(tick)}")
    if t.height == 0:
        raise AnalysisError("no position data stored for that moment")
    t = zm.assign(t)
    pos = _read(app, info, "positions", f"round_num = {int(round_num)} AND tick <= {int(tick)}")
    kit = {}
    if pos.height:
        last = pos.sort("tick").group_by("steamid").last()
        kit = {int(r["steamid"]): r for r in last.to_dicts()}
    players = []
    for r in t.sort("team_num", "steamid").to_dicts():
        sid = int(r["steamid"])
        p = info["players"].get(sid)
        if p is None:
            continue
        k = kit.get(sid, {})
        players.append(
            {
                "name": info["names"].get(sid),
                "team": info["teams"].get(p["team_key"]),
                "side": p["side"],
                "alive": bool(r["is_alive"]),
                "health": int(r["health"] or 0),
                "armor": int(r["armor_value"] or 0),
                "helmet": k.get("has_helmet"),
                "money": int(r["balance"] or 0),
                "active_weapon": r["active_weapon_name"],
                "primary": k.get("primary_weapon"),
                "secondary": k.get("secondary_weapon"),
                "grenades": {
                    g: k.get(f)
                    for g, f in (
                        ("smoke", "smoke_grenades"),
                        ("flash", "flashbangs"),
                        ("he", "he_grenades"),
                        ("fire", "fire_grenades"),
                    )
                    if k.get(f)
                },
                "zone": _zone_name(zm, r["zone"]) if r["is_alive"] else None,
                "x": round(float(r["X"])),
                "y": round(float(r["Y"])),
                "z": round(float(r["Z"])),
                "view_yaw": round(float(r["yaw"])),
                "walking": bool(r["is_walking"]),
                "crouched": bool(r["ducked"]),
            }
        )
    tl = round_timeline(app, info["match_id"], round_num)
    so_far = [e for e in tl["events"] if e["t"] <= _seconds(info, tick)]
    return {
        "match_id": info["match_id"],
        "map": info["map"],
        "round": int(round_num),
        "cs2_round": info["round"]["demo_round"],
        "moment": {"tick": int(tick), "seconds_after_freeze_end": _seconds(info, tick), "clock": _clock(info, tick)},
        "score_before": tl["score_before"],
        "sides": tl["sides"],
        "alive": {
            "T": sum(p["alive"] for p in players if p["side"] == "T"),
            "CT": sum(p["alive"] for p in players if p["side"] == "CT"),
        },
        "players": players,
        "events_so_far": so_far[-12:],
        "notes": [
            "positions are game coordinates; zone names come from the map's zone file",
            "the full list of a round's events is get_round_timeline",
        ],
    }


def replay_frame(
    app: App,
    match_ref: str,
    round_num: int,
    seconds: float | None = None,
    clock: str | None = None,
    out: Path | None = None,
) -> dict[str, Any]:
    """A picture of the overhead view at one moment (radar, players, view directions, names)."""
    import math

    from PIL import Image, ImageDraw

    from stratmax.maps.assets import radar
    from stratmax.maps.picture import _font

    snap = round_snapshot(app, match_ref, round_num, seconds, clock)
    rd = radar(snap["map"])
    base = Image.open(rd.image).convert("RGBA")
    img = Image.new("RGBA", base.size, (30, 30, 30, 255))
    img.alpha_composite(base)
    d = ImageDraw.Draw(img)
    font, small = _font(16), _font(12)
    colours = {"T": (236, 160, 40, 255), "CT": (60, 170, 230, 255)}
    for p in snap["players"]:
        u, v = rd.to_pixel(p["x"], p["y"])
        c = colours.get(p["side"], (200, 200, 200, 255))
        lower = rd.lower_below is not None and p["z"] < rd.lower_below
        if p["alive"]:
            ang = math.radians(p["view_yaw"])
            d.line([(u, v), (u + 18 * math.cos(ang), v - 18 * math.sin(ang))], fill=c, width=3)
            d.ellipse(
                (u - 7, v - 7, u + 7, v + 7),
                fill=c,
                outline=(255, 255, 255, 255) if not lower else (0, 0, 0, 255),
                width=2,
            )
            label = f"{p['name']} {p['health']}hp ${p['money']}"
        else:
            d.line([(u - 6, v - 6), (u + 6, v + 6)], fill=c, width=3)
            d.line([(u - 6, v + 6), (u + 6, v - 6)], fill=c, width=3)
            label = f"{p['name']} (dead)"
        d.text(
            (u + 10, v - 8), label + (" [lower]" if lower and p["alive"] else ""), fill=(255, 255, 255, 255), font=small
        )
    m = snap["moment"]
    head = (
        f"{snap['map']} round {snap['round']}  {m['clock']} on the clock ({m['seconds_after_freeze_end']} s "
        f"after freeze end)  T {snap['alive']['T']} alive / CT {snap['alive']['CT']} alive"
    )
    d.rectangle((0, 0, img.width, 28), fill=(0, 0, 0, 200))
    d.text((10, 6), head, fill=(255, 255, 255, 255), font=font)
    out = out or app.layout.root / "exports" / "replay" / (
        f"{snap['match_id']}-r{snap['round']:02d}-{str(m['clock']).replace(':', 'm')}s.png"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out)
    return {"picture": str(out), "snapshot": snap}
