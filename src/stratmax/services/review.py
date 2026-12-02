"""Data for the review page (Phase 9a, D-101): matches, rounds and one round's replay, from stored tables only.

Nothing here reads notes: the page never shows them. Every payload is plain JSON for the browser.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import polars as pl

from stratmax.maps.assets import radar
from stratmax.services import replay as RP
from stratmax.services.analysis import AnalysisError, Query
from stratmax.services.core import App, demos_list
from stratmax.settings.gamedata import load_price_table
from stratmax.settings.loader import read_yaml
from stratmax.storage import catalog

log = logging.getLogger("stratmax.review")
FRAME_EVERY_TICKS = 8  # positions sent to the page: 8 per second at 64 tick; the page draws in between
SIDES = {2: "T", 3: "CT"}
KNIFE = re.compile(r"knife|bayonet|karambit|daggers", re.IGNORECASE)
SLOT_ORDER = {"primary": 0, "secondary": 1, "knife": 2, "gear": 3, "grenade": 4, "c4": 5}


class Names:
    """Weapon and item labels from config/weapon_names.yaml, and the slot of each label (from item_prices.yaml)."""

    def __init__(self, config_dir: Path):
        data = read_yaml(config_dir / "weapon_names.yaml")
        self.kill = {str(k): str(v) for k, v in (data.get("kill_feed") or {}).items()}
        self.items = {str(k): str(v) for k, v in (data.get("items") or {}).items()}
        slots = load_price_table(config_dir).slots
        self.slot = {self.kill.get(s, s): slot for s, slot in slots.items()}
        self.slot["Knife"] = "knife"

    def weapon(self, short: str | None) -> str:
        if not short:
            return ""
        return "Knife" if KNIFE.search(short) else self.kill.get(short, short)

    def item(self, name: str | None) -> str:
        if not name:
            return ""
        return "Knife" if KNIFE.search(name) else self.items.get(name, name)

    def loadout(self, names: list[str]) -> list[str]:
        labels = [self.item(n) for n in names if n]
        return sorted(labels, key=lambda x: SLOT_ORDER.get(self.slot.get(x, ""), 3))


@lru_cache(maxsize=4)
def _names(config_dir: Path) -> Names:
    return Names(config_dir)


def matches(app: App) -> dict[str, Any]:
    res = demos_list(app, scope="all", limit=500)
    keep = ("match_id", "map", "played_at", "match_type", "team_a", "score_a", "score_b", "team_b", "rounds", "scopes")
    return {"matches": [{k: m.get(k) for k in keep} for m in res["items"]]}


def match_rounds(app: App, match_id: str) -> dict[str, Any]:
    with catalog.read(app.layout, app.timeout) as con:
        m = con.execute(
            "SELECT map_name, team_a_name, team_b_name, tick_rate FROM matches WHERE match_id = ?", [match_id]
        ).fetchone()
        if m is None:
            raise AnalysisError(f"no match {match_id!r}")
        rows = con.execute(
            "SELECT round_num, demo_round, winner_team_key, winner_side, reason, ct_team_key, score_a_before, "
            "score_b_before, bomb_planted FROM rounds WHERE match_id = ? AND NOT coalesce(is_knife, false) "
            "ORDER BY round_num",
            [match_id],
        ).fetchall()
    teams = {"A": m[1], "B": m[2]}
    return {
        "match_id": match_id,
        "map": m[0],
        "teams": teams,
        "rounds": [
            {
                "round": r[0],
                "cs2_round": r[1],
                "winner": teams.get(r[2]),
                "winner_side": r[3],
                "reason": r[4],
                "ct": teams.get(r[5]),
                "score_before": [r[6], r[7]],
                "planted": bool(r[8]),
            }
            for r in rows
        ],
    }


@lru_cache(maxsize=16)
def map_info(map_name: str) -> dict[str, Any]:
    """Radar placement: game x/y -> radar pixels is ((x - pos_x) / scale, (pos_y - y) / scale) on a 1024 px image."""
    rd = radar(map_name)
    return {
        "map": map_name,
        "pos_x": rd.pos_x,
        "pos_y": rd.pos_y,
        "scale": rd.scale,
        "lower_below": rd.lower_below,
        "has_lower": rd.lower_image is not None,
    }


def radar_file(map_name: str, lower: bool) -> Path:
    rd = radar(map_name)
    if lower and rd.lower_image is None:
        raise AnalysisError(f"{map_name} has a single level")
    return rd.lower_image if lower else rd.image


def frames(ticks: pl.DataFrame, players: dict[int, dict], first: int, last: int, every: int) -> dict[str, Any]:
    """Positions every `every` ticks: one array per player, aligned with `tick`.

    Rows: x, y, z, yaw, health, alive, armor, money."""
    t = ticks.filter(
        (pl.col("tick") >= first) & (pl.col("tick") <= last) & ((pl.col("tick") - first) % every == 0)
    ).filter(pl.col("steamid").is_in(list(players)))
    grid = sorted(t["tick"].unique().to_list())
    pos = {tk: i for i, tk in enumerate(grid)}
    out: dict[str, list] = {str(s): [None] * len(grid) for s in players}
    if "armor_value" not in t.columns:
        t = t.with_columns(armor_value=pl.lit(0))
    if "balance" not in t.columns:
        t = t.with_columns(balance=pl.lit(None, pl.Int32))
    for r in t.select(
        "tick", "steamid", "X", "Y", "Z", "yaw", "health", "is_alive", "armor_value", "balance"
    ).iter_rows():
        if r[2] is None or r[3] is None:  # no position in the demo at this tick (e.g. reconnecting): not drawn
            continue
        out[str(r[1])][pos[r[0]]] = [
            round(r[2]),
            round(r[3]),
            round(r[4] or 0),
            round(r[5] or 0),
            int(r[6] or 0),
            bool(r[7]),
            int(r[8] or 0),
            None if r[9] is None else int(r[9]),
        ]
    return {"tick": grid, "players": out}


def _utility(app: App, info: dict, rn: int) -> list[dict[str, Any]]:
    out = []
    for table, kind in (("smokes", "smoke"), ("fires", "fire")):
        df = RP._read(app, info, table, f"round_num = {int(rn)}")
        for r in df.to_dicts() if df.height else []:
            out.append(
                {
                    "kind": kind,
                    "from": int(r["start_tick"]),
                    "to": int(r["end_tick"] or r["start_tick"]),
                    "x": round(r["x"]),
                    "y": round(r["y"]),
                    "z": round(r["z"]),
                    "side": r["thrower_side"],
                    "by": r["thrower_name"],
                }
            )
    g = RP._read(app, info, "grenades", f"round_num = {int(rn)}")
    if g.height:
        for (_e, _s, _st), path in g.sort("tick").group_by(
            "entity_id", "entity_serial", "start_tick", maintain_order=True
        ):
            pts = pl.concat([path.gather_every(max(1, path.height // 24)), path.tail(1)]).unique("tick", keep="first")
            pts = pts.sort("tick")
            out.append(
                {
                    "kind": "throw",
                    "type": path["type"][0],
                    "from": int(path["tick"].min()),
                    "to": int(path["tick"].max()),
                    "side": path["thrower_side"][0],
                    "by": path["thrower_name"][0],
                    # x, y, z, tick: the page moves the grenade along it; the last point is where it went off
                    "path": [
                        [round(x), round(y), round(z), int(t)]
                        for x, y, z, t in pts.select("x", "y", "z", "tick").iter_rows()
                    ],
                }
            )
    return out


def _blinds(app: App, info: dict, rn: int) -> list[dict[str, Any]]:
    """Who was flashed, when and for how long (enemies and teammates)."""
    b = RP._read(app, info, "blinds", f"round_num = {int(rn)}")
    if not b.height:
        return []
    return [
        {
            "tick": int(r["tick"]),
            "to": int(r["tick"] + float(r["duration"] or 0) * info["tick_rate"]),
            "victim": str(r["victim_steamid"]),
            "by": r["attacker_name"],
            "team_flash": r["attacker_side"] == r["victim_side"],
        }
        for r in b.filter(pl.col("duration") >= 0.3).to_dicts()
    ]


def loadouts(inv: pl.DataFrame, players: dict, first: int, last: int, names: Names) -> dict[str, list]:
    """What each player carries during the round: [tick, items, helmet, kit] each time it changes, starting with
    what they had at the round start. Items are labels in slot order (primary, pistol, knife, grenades, C4)."""
    out: dict[str, list] = {}
    if not inv.height:
        return out
    inv = inv.filter(pl.col("steamid").is_in(list(players)) & (pl.col("tick") <= last)).sort("tick")
    for (sid,), g in inv.group_by("steamid"):
        before = g.filter(pl.col("tick") <= first).tail(1)
        rows = pl.concat([before, g.filter(pl.col("tick") > first)])
        out[str(sid)] = [
            [max(int(t), first), names.loadout(items or []), bool(h), bool(k)]
            for t, items, h, k in rows.select("tick", "items", "helmet", "kit").iter_rows()
        ]
    return out


def active_weapons(ticks: pl.DataFrame, players: dict, names: Names) -> dict[str, list]:
    """The item in each player's hands: [tick, label] each time it changes (at the stored positions)."""
    if "active_weapon_name" not in ticks.columns:
        return {}
    t = ticks.filter(pl.col("steamid").is_in(list(players))).sort("steamid", "tick")
    t = t.with_columns(w=pl.col("active_weapon_name").fill_null(""))
    t = t.filter((pl.col("w") != pl.col("w").shift(1).over("steamid")).fill_null(True))
    out: dict[str, list] = {}
    for sid, tick, w in t.select("steamid", "tick", "w").iter_rows():
        out.setdefault(str(sid), []).append([int(tick), names.item(w)])
    return out


def kill_feed(kills: pl.DataFrame, flags: pl.DataFrame, names: Names) -> list[dict]:
    """Kills with what CS2's kill feed shows: assist (and flash assist), the attacker blind or in the air (the game's
    own flags, D-103), the weapon, no-scope, through smoke, wallbang and headshot."""
    seen = {}
    if flags.height:
        seen = {
            (int(t), v): (b, a)
            for t, v, b, a in flags.select("tick", "victim_steamid", "attacker_blind", "attacker_in_air").iter_rows()
        }
    out = []
    for r in kills.sort("tick").to_dicts():
        tick = int(r["tick"])
        blind, air = seen.get((tick, r["victim_steamid"]), (False, False))
        out.append(
            {
                "tick": tick,
                "attacker": r["attacker_name"],
                "attacker_side": r["attacker_side"],
                "assister": r.get("assister_name"),
                "assister_side": r.get("assister_side"),
                "flash_assist": bool(r.get("assist_flash")),
                "attacker_blind": bool(blind),
                "in_air": bool(air),
                "weapon": names.weapon(r["weapon"]),
                "noscope": bool(r.get("noscope")),
                "smoke": bool(r.get("thrusmoke")),
                "wallbang": int(r.get("penetrated") or 0) > 0,
                "headshot": bool(r["headshot"]),
                "victim": r["victim_name"],
                "victim_side": r["victim_side"],
                "x": None if r["victim_x"] is None else round(r["victim_x"]),
                "y": None if r["victim_y"] is None else round(r["victim_y"]),
                "z": None if r["victim_z"] is None else round(r["victim_z"]),
            }
        )
    return out


def _kills(app: App, info: dict, rn: int) -> list[dict[str, Any]]:
    k = RP._read(app, info, "kills", f"round_num = {int(rn)}")
    if k.height and "server_slay" in k.columns:
        k = k.filter(~pl.col("server_slay").fill_null(False))
    if not k.height:
        return []
    lo, hi = int(k["tick"].min()), int(k["tick"].max())
    flags = RP._read(app, info, "kill_flags", f"tick BETWEEN {lo} AND {hi}")
    return kill_feed(k, flags, _names(app.settings.config_dir))


def _kda_before(app: App, info: dict, rn: int) -> dict[str, list[int]]:
    """Kills, deaths and assists of every player in the match's rounds before this one (from the kills table;
    team kills and server slays left out, knife rounds too)."""
    with catalog.read(app.layout, app.timeout) as con:
        knife = [
            r[0]
            for r in con.execute(
                "SELECT round_num FROM rounds WHERE match_id = ? AND coalesce(is_knife, false)", [info["match_id"]]
            ).fetchall()
        ]
    where = f"round_num < {int(rn)}" + (
        f" AND round_num NOT IN ({', '.join(str(int(k)) for k in knife)})" if knife else ""
    )
    k = RP._read(app, info, "kills", where)
    out: dict[str, list[int]] = {}
    if not k.height:
        return out
    if "server_slay" in k.columns:
        k = k.filter(~pl.col("server_slay").fill_null(False))
    for att, vic, asst, a_side, v_side in k.select(
        "attacker_steamid", "victim_steamid", "assister_steamid", "attacker_side", "victim_side"
    ).iter_rows():
        if att is not None and att != vic and a_side != v_side:
            out.setdefault(str(att), [0, 0, 0])[0] += 1
        if vic is not None:
            out.setdefault(str(vic), [0, 0, 0])[1] += 1
        if asst is not None:
            out.setdefault(str(asst), [0, 0, 0])[2] += 1
    return out


def round_replay(app: App, match_id: str, rn: int, mistakes: list[dict] | None = None) -> dict[str, Any]:
    info = RP._round_info(app, match_id, rn)
    rd = info["round"]
    first, last = int(rd["start_tick"]), int(rd["official_end_tick"] or rd["end_tick"])
    ticks = RP._read(
        app, info, "ticks", f"round_num = {int(rn)} AND tick % {FRAME_EVERY_TICKS} = {first % FRAME_EVERY_TICKS}"
    )
    if ticks.height == 0:
        raise AnalysisError("no position data stored for this round")
    tl = RP.round_timeline(app, info["match_id"], rn)
    names = _names(app.settings.config_dir)
    return {
        "match_id": info["match_id"],
        "map": info["map"],
        "round": int(rn),
        "cs2_round": rd["demo_round"],
        "tick_rate": info["tick_rate"],
        "ticks": {"start": first, "freeze_end": int(rd["freeze_end_tick"]), "end": int(rd["end_tick"]), "last": last},
        "round_seconds": info["round_seconds"],
        "players": {
            str(s): {
                "name": info["names"].get(s),
                "side": p["side"],
                "team": info["teams"].get(p["team_key"]),
                "key": p["team_key"],
            }
            for s, p in info["players"].items()
        },
        "teams": info["teams"],
        # kills, deaths, assists in the match before this round (the page adds this round's as they happen)
        "kda_before": _kda_before(app, info, int(rn)),
        "frames": frames(ticks, info["players"], first, last, FRAME_EVERY_TICKS),
        "utility": _utility(app, info, rn),
        "kills": _kills(app, info, rn),
        # empty for a match stored before loadouts were kept (`stratmax add-loadouts`)
        "loadouts": loadouts(RP._read(app, info, "inventory", f"tick <= {last}"), info["players"], first, last, names),
        "active": active_weapons(ticks, info["players"], names),
        "blinds": _blinds(app, info, rn),
        "bomb": [e for e in tl["events"] if e["event"] in ("bomb planted", "bomb defused", "plant started")],
        "result": tl["result"],
        "sides": tl["sides"],
        "score_before": tl["score_before"],
        "mistakes": [m for m in (mistakes or []) if m["round"] == int(rn)],
    }


def match_mistakes(app: App, match_id: str) -> list[dict[str, Any]]:
    """The mistake log of one match (everyone), for markers on the timeline."""
    from stratmax.services.mistakes import mistake_log

    with catalog.read(app.layout, app.timeout) as con:
        row = con.execute("SELECT map_name FROM matches WHERE match_id = ?", [match_id]).fetchone()
    if row is None:
        return []
    try:  # positioning needs the map as well as the match
        res = mistake_log(app, None, Query(map_name=row[0], match=match_id, scope="all"), limit=5000)
    except AnalysisError:
        log.exception("no mistake markers for %s", match_id)
        return []
    keep = ("round", "tick", "type", "player", "explanation")
    return [{k: e[k] for k in keep} for e in res["entries"]]
