"""Mistake log (Phase 4c, D-079): flagged moments with demo, round, tick, player, type, explanation, details and the
CS2 console commands to watch them.

Detectors are registered by name, so later phases add types (failed buy in Phase 5, pressure drops). Entries are
rebuilt on demand from the cached duel and movement tables (so they always follow the current definitions) rather
than stored separately. CS2 commands (`playdemo`, `demo_gototick`) are written as documented for CS2 and still need
the owner's confirmation in game; `export_demo` makes the uncompressed copy CS2 needs.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

from stratmax.analytics import movement as M
from stratmax.maps.jumps import jump_only, load_jump_spots, load_weapon_movement
from stratmax.queries.load import load_frames
from stratmax.services.analysis import Analysis, AnalysisError, Query, _positions
from stratmax.services.core import App, demo_rounds, resolve_match_id
from stratmax.storage import catalog

READING = (
    "flagged moments are things worth watching back, not verdicts: each has its explanation and context; "
    "CS2 commands: run the export once per match, then paste the commands into the CS2 console (not yet confirmed "
    "in game by the owner)"
)


@dataclass
class Ctx:
    a: Analysis
    q: Query
    matches: pl.DataFrame
    duels: pl.DataFrame
    jumps: pl.DataFrame
    zs: pl.DataFrame  # position samples with zone, side, team_key (all players)
    frames: Any
    names: dict[int, str]


Detector = Callable[[Ctx], list[dict[str, Any]]]
DETECTORS: dict[str, tuple[str, Detector]] = {}


def detector(name: str, description: str):
    def wrap(fn: Detector) -> Detector:
        DETECTORS[name] = (description, fn)
        return fn

    return wrap


def _entry(r: dict, kind: str, tick: int, steamid: int, explanation: str, **details) -> dict[str, Any]:
    return {
        "match_id": r["match_id"],
        "round": int(r["round_num"]),
        "tick": int(tick),
        "steamid": int(steamid),
        "type": kind,
        "explanation": explanation,
        "details": {k: v for k, v in details.items() if v is not None},
    }


@detector("missed_jump", "a jump at a known jump spot that didn't make it up")
def _missed_jumps(c: Ctx) -> list[dict[str, Any]]:
    if c.jumps.height == 0:
        return []
    out = []
    mv = c.a.cfg.movement
    for m in c.matches["map_name"].unique().to_list():
        spots, _v = load_jump_spots(c.a.app.settings.mapdata_dir, m)
        spots = jump_only(spots)
        if not spots:
            continue
        ids = c.matches.filter(pl.col("map_name") == m)["match_id"].to_list()
        js = c.jumps.filter(pl.col("match_id").is_in(ids))
        att = M.judge_attempts(js, spots, 64.0, mv.spot_radius, mv.spot_heading_tol, mv.spot_gain_tol, mv.retry_s)
        names = {s["id"]: s["name"] for s in spots}
        gains = {s["id"]: s["gain"] for s in spots}
        for r in att.filter(~pl.col("made")).to_dicts() if att.height else []:
            short = round(gains[r["spot"]] - r["gain"])
            out.append(
                _entry(
                    r,
                    "missed_jump",
                    r["takeoff_tick"],
                    r["steamid"],
                    f"missed the jump at {names[r['spot']]} (landed {short} units short of the top)",
                    spot=r["spot"],
                    retried=bool(r.get("retry")),
                    fall_damage=r.get("fall_damage") or None,
                )
            )
    return out


@detector(
    "peek_without_trade",
    "lost a duel the player moved into, alone, with no teammate able to trade (not when nobody else was alive)",
)
def _peeks(c: Ctx) -> list[dict[str, Any]]:
    d = c.duels
    if d.height == 0 or "trade_support" not in d.columns:
        return []
    last_alive = pl.col("teammates_alive").fill_null(1) == 0 if "teammates_alive" in d.columns else pl.lit(False)
    hit = d.filter(
        ~last_alive  # the last one alive can't be traded by anyone; that is a clutch, not a peek without support
        & (pl.col("result") == "lost")
        & (pl.col("trade_support") == 0)
        & pl.col("alone").fill_null(False)
        & (pl.col("lateral_speed").fill_null(0) >= 40)
    )
    return [
        _entry(
            r,
            "peek_without_trade",
            r["start_tick"],
            r["steamid"],
            f"peeked {r['zone_name']} alone ({r.get('teammates_alive', '?')} teammates alive, none within "
            f"{int(c.a.cfg.duels.alone_range)} units, nobody able to trade) and lost to "
            f"{c.names.get(int(r['opponent']), '?')}",
            zone=r["zone_name"],
            exposed_to=r.get("exposed_to"),
            lateral_speed=r.get("lateral_speed"),
        )
        for r in hit.to_dicts()
    ]


@detector("shot_while_moving", "lost a duel whose first shot was fired above accurate speed")
def _moving(c: Ctx) -> list[dict[str, Any]]:
    d = c.duels
    if d.height == 0 or "speed_at_first_shot" not in d.columns:
        return []
    speeds, frac, _ = load_weapon_movement(c.a.app.settings.config_dir)
    hit = (
        d.filter((pl.col("result") == "lost") & pl.col("speed_at_first_shot").is_not_null())
        .with_columns(mx=pl.col("weapon_hit").replace_strict(speeds, default=None, return_dtype=pl.Float64))
        .filter(pl.col("mx").is_not_null() & (pl.col("speed_at_first_shot") > pl.col("mx") * frac))
    )
    return [
        _entry(
            r,
            "shot_while_moving",
            r["start_tick"],
            r["steamid"],
            f"first shot at {r['speed_at_first_shot']:.0f} u/s with the {r['weapon']} (accurate at or below "
            f"{r['mx'] * frac:.0f}) and lost to {c.names.get(int(r['opponent']), '?')}",
            zone=r["zone_name"],
        )
        for r in hit.to_dicts()
    ]


@detector(
    "late_to_position", "CT: lost a round in which the player reached their usual spot well after their usual time"
)
def _late(c: Ctx) -> list[dict[str, Any]]:
    if c.zs.height == 0:
        return []
    usual = M.usual_zones(c.zs, c.a.cfg.timings.setup_seconds)
    ttp = M.time_to_position(c.zs, usual, c.a.cfg.movement.late_margin_s)
    won = c.frames["won"]
    late = ttp.filter(pl.col("late").fill_null(False)).join(won, on=["match_id", "round_num", "steamid"])
    # CT only (T positions change with each strat), and not so late that it was clearly a different plan
    late = late.filter(
        ~pl.col("won_round") & (pl.col("side") == "CT") & (pl.col("reach_s") <= pl.col("own_median") + 30)
    )
    fe = c.frames["freeze"]
    rows = late.join(fe, on=["match_id", "round_num"]).to_dicts()
    zm = c.frames["zone_names"]
    return [
        _entry(
            r,
            "late_to_position",
            r["freeze_end_tick"] + int((r["own_median"] + c.a.cfg.movement.late_margin_s) * r["tick_rate"]),
            r["steamid"],
            f"reached {zm(r['usual_zone'])} at {r['reach_s']:.0f} s; usually {r['own_median']:.0f} s (round lost)",
            seconds=round(r["reach_s"], 1),
        )
        for r in rows
    ]


@detector(
    "late_rotation", "after a plant, a CT who was elsewhere took more than 20 s to reach the planted site, or never did"
)
def _rotation(c: Ctx) -> list[dict[str, Any]]:
    bomb = c.frames["plants"]
    if bomb.height == 0 or c.zs.height == 0:
        return []
    area_of = c.frames["areas"]
    z = c.zs.filter(pl.col("side") == "CT").with_columns(
        area=pl.col("zone").replace_strict(area_of, default=None, return_dtype=pl.String)
    )
    w = c.frames["won"]
    saved = {
        (m, int(r), int(s))
        for m, r, s in w.filter(pl.col("survived")).select("match_id", "round_num", "steamid").iter_rows()
    }
    out = []
    for p in bomb.to_dicts():
        r = z.filter((pl.col("match_id") == p["match_id"]) & (pl.col("round_num") == p["round_num"]))
        if r.height == 0:
            continue
        at = r.filter(pl.col("tick") <= p["tick"]).sort("tick").group_by("steamid").last()
        away = at.filter(pl.col("area") != p["bombsite"])["steamid"].to_list()
        for sid in away:
            after = r.filter((pl.col("steamid") == sid) & (pl.col("tick") > p["tick"]))
            if after.height == 0 or after["tick"].max() < p["tick"] + 20 * p["tick_rate"]:
                continue  # died or the round ended within 20 s of the plant: no time to rotate
            arrive = after.filter(pl.col("area") == p["bombsite"])
            secs = (arrive["tick"].min() - p["tick"]) / p["tick_rate"] if arrive.height else None
            if secs is None and (p["match_id"], p["round_num"], int(sid)) in saved:
                continue  # never went and survived: a save (see team habits), not a late rotation
            if secs is None or secs > 20:
                out.append(
                    _entry(
                        p,
                        "late_rotation",
                        p["tick"] + int(20 * p["tick_rate"]),
                        sid,
                        f"bomb planted at {p['bombsite']}; "
                        + (f"reached the site {secs:.0f} s later" if secs is not None else "never reached the site"),
                        seconds_after_plant=None if secs is None else round(secs, 1),
                    )
                )
    return out


@detector(
    "failed_buy",
    "a lost buy round that hurt: lost to a weaker buy, or a force/half-buy that cost the next round's full buy",
)
def _failed_buy(c: Ctx) -> list[dict[str, Any]]:
    from stratmax.analytics.decisions import failed_buys
    from stratmax.analytics.stats import without_server_slays
    from stratmax.services.economy import economy_context

    fr = c.frames["fr"]
    econ = economy_context(c.a, fr)
    fb = failed_buys(econ["er"], econ["sim"]).filter(pl.col("kind").is_in(["weaker_opponent", "broke_economy"]))
    if fb.height == 0:
        return []
    kills = without_server_slays(fr.tables["kills"])
    deaths = (
        kills.filter(pl.col("victim_steamid").is_not_null())
        .group_by("match_id", "round_num", steamid=pl.col("victim_steamid").cast(pl.UInt64))
        .agg(tick=pl.col("tick").min())
        .with_columns(pl.col("round_num").cast(pl.Int32))
    )
    team = fr.player_rounds.select("match_id", pl.col("round_num").cast(pl.Int32), "steamid", "team_key")
    dead = deaths.join(team, on=["match_id", "round_num", "steamid"]).join(fb, on=["match_id", "round_num", "team_key"])
    words = {
        "weaker_opponent": "lost a {buy} against their {opp}",
        "broke_economy": "lost a {buy}; next round was a {nxt}, saving would likely have allowed a full buy",
    }
    out = []
    for r in dead.to_dicts():
        text = words[r["kind"]].format(
            buy=r["buy_type"].replace("_", " "),
            opp=(r["opp_buy_type"] or "?").replace("_", " "),
            nxt=(r["next_buy_type"] or "?").replace("_", " "),
        )
        out.append(
            _entry(
                r,
                "failed_buy",
                r["tick"],
                r["steamid"],
                f"died in a failed buy round: {text}",
                failed_buy_kind=r["kind"],
                buy_type=r["buy_type"],
                opponent_buy=r["opp_buy_type"],
                next_buy=r["next_buy_type"],
            )
        )
    return out


def _console(app: App, mid: str, tick: int, tick_rate: float) -> dict[str, str]:
    start = max(int(tick - app.settings.cs2.seconds_before * tick_rate), 0)
    return {
        "export_first": f"stratmax mistakes export {mid}",
        "playdemo": f"playdemo stratmax/{mid}",
        "goto": f"demo_gototick {start}",
    }


def mistake_log(
    app: App, player: str | None = None, q: Query | None = None, kinds: list[str] | None = None, limit: int = 200
) -> dict[str, Any]:
    from stratmax.services.movement import _all_movement
    from stratmax.services.positioning import duels_for

    a = Analysis(app)
    q = q or Query()
    if not q.map_name and not q.match:
        raise AnalysisError("give a map or a match (zones, spots and duels are per map)")
    for k in kinds or []:
        if k not in DETECTORS:
            raise AnalysisError(f"unknown mistake type {k!r}; types: {', '.join(DETECTORS)}")
    from stratmax.services.myteam import MyTeamView

    sid = name = None
    team_only = bool(player) and MyTeamView(app).is_my_team(player)
    if player and not team_only:
        sid, name = a.resolve_player(player)
    dl, matches, zmaps = duels_for(a, q)
    js, _sh = _all_movement(a, matches)
    fr = load_frames(app.layout, matches, ("kills", "damages", "blinds", "grenades", "bomb"), app.timeout)
    zs, _ = _positions(a, fr, sid)
    zs = zs.with_columns(pl.col("round_num").cast(pl.Int64)) if zs.height else zs
    facts = a.facts(fr)
    won = facts.select("match_id", pl.col("round_num").cast(pl.Int64), "steamid", "won_round", "survived")
    freeze = fr.rounds.select("match_id", pl.col("round_num").cast(pl.Int64), "freeze_end_tick").join(
        fr.tick_rates, on="match_id"
    )
    bomb = fr.tables.get("bomb", pl.DataFrame())
    plants = (
        bomb.filter(pl.col("event") == "finish_plant")
        .select("match_id", pl.col("round_num").cast(pl.Int64), "tick", "bombsite")
        .join(fr.tick_rates, on="match_id")
        if bomb.height
        else pl.DataFrame()
    )
    zm = next(iter(zmaps.values()))
    names = _names(app)
    if dl.height:
        dl = dl.with_columns(
            zone_name=pl.col("zone").map_elements(lambda z: zm.display_name(z) or z, return_dtype=pl.String)
        )
    if sid is not None:
        dl = dl.filter(pl.col("steamid") == sid) if dl.height else dl
        js = js.filter(pl.col("steamid") == sid) if js.height else js
    c = Ctx(
        a,
        q,
        matches,
        dl,
        js.with_columns(pl.col("round_num").cast(pl.Int64)) if js.height else js,
        zs,
        {
            "won": won,
            "freeze": freeze,
            "plants": plants,
            "areas": zm.area_of(),
            "zone_names": zm.display_name,
            "fr": fr,
        },
        names,
    )
    entries = []
    for kind, (_desc, fn) in DETECTORS.items():
        if kinds and kind not in kinds:
            continue
        entries.extend(fn(c))
    if sid is not None:
        entries = [e for e in entries if e["steamid"] == sid]
    if team_only:
        pairs = MyTeamView(app).pairs(matches)
        mine = fr.player_rounds.join(pairs, on=["match_id", "team_key"]).select("match_id", "steamid").unique()
        keep = {(m, int(s)) for m, s in mine.iter_rows()}
        entries = [e for e in entries if (e["match_id"], e["steamid"]) in keep]
        name = MyTeamView(app).config.team.name
    rates = dict(fr.tick_rates.iter_rows())
    cs2_rounds = demo_rounds(app, matches["match_id"].to_list())
    for e in entries:
        e["cs2_round"] = cs2_rounds.get((e["match_id"], e["round"]))
        e["player"] = names.get(e["steamid"])
        e["steamid"] = str(e["steamid"])
        e["cs2"] = _console(app, e["match_id"], e["tick"], float(rates.get(e["match_id"], 64.0)))
    entries.sort(key=lambda e: (e["match_id"], e["round"], e["tick"]))
    counts = {}
    for e in entries:
        counts[e["type"]] = counts.get(e["type"], 0) + 1
    body = {
        "player": {"steamid": str(sid), "name": name} if sid else None,
        "team": {"name": name} if team_only else None,
        "types": {k: d for k, (d, _f) in DETECTORS.items()},
        "counts": counts,
        "total": len(entries),
        "entries": entries[:limit],
    }
    rounds = len({(e["match_id"], e["round"]) for e in entries})
    return a.envelope(q, matches, rounds, body, [READING])


def _names(app: App) -> dict[int, str]:
    with catalog.read(app.layout, app.timeout) as con:
        return {int(s): n for s, n in con.execute("SELECT steamid, last_name FROM players").fetchall()}


def cs2_folder(app: App) -> Path:
    v = app.settings.cs2.demo_folder
    if v and v != "auto":
        return Path(os.path.expandvars(v)).expanduser()
    candidates = []
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            candidates.append(Path(winreg.QueryValueEx(k, "SteamPath")[0]))
    except OSError:
        pass
    candidates.append(Path(r"C:\Program Files (x86)\Steam"))
    for steam in candidates:
        p = steam / "steamapps" / "common" / "Counter-Strike Global Offensive" / "game" / "csgo"
        if p.is_dir():
            return p
    raise AnalysisError("CS2's game folder wasn't found; set cs2.demo_folder in config/settings.yaml")


def _cfg_text(s: str) -> str:
    """Text safe inside a CS2 console echo (no quotes or command separators)."""
    return s.replace('"', "'").replace(";", ",").replace("\n", " ")[:180]


def write_moments_cfg(app: App, mid: str, moments: list[dict[str, Any]]) -> Path:
    """<csgo>/cfg/stratmax.cfg: `exec stratmax` lists the match's flagged moments in the console and defines
    sm1, sm2, ... which jump to each one (demo_gototick, a few seconds before the moment)."""
    cfg = cs2_folder(app) / "cfg"
    cfg.mkdir(parents=True, exist_ok=True)
    lines = [
        f"// StratMax: flagged moments for {mid}. Written by `stratmax mistakes export`; replaced on the next export.",
        f'echo "StratMax - {len(moments)} flagged moments in {mid} (type sm1, sm2, ... to jump to one):"',
    ]
    for i, m in enumerate(moments, start=1):
        goto = m["cs2"]["goto"]
        lines.append(f'alias sm{i} "{goto}"')
        who = m.get("player") or m.get("steamid")
        rnd = f"round {m['round']}" + (
            f" (CS2 round {m['cs2_round']})" if m.get("cs2_round") not in (None, m["round"]) else ""
        )
        lines.append(f'echo "  sm{i}: {rnd} {_cfg_text(str(who))} - {_cfg_text(m["explanation"])}"')
    if not moments:
        lines.append('echo "  (no flagged moments for your team in this match)"')
    lines.append('echo "demo_pause / demo_resume pause and continue; demo_timescale 0.5 plays at half speed"')
    path = cfg / "stratmax.cfg"
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def export_demo(app: App, match: str, who: str | None = "my team") -> dict[str, Any]:
    """Write an uncompressed copy of the match's stored demo to <csgo>/stratmax/<match_id>.dem for CS2's playdemo,
    plus <csgo>/cfg/stratmax.cfg with the match's flagged moments (sm1, sm2, ... jump to each)."""
    from compression import zstd

    mid = resolve_match_id(app, match)
    with catalog.read(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT stored_path FROM demo_files WHERE match_id = ? AND stored_path IS NOT NULL "
            "ORDER BY ingested_at LIMIT 1",
            [mid],
        ).fetchone()
        map_row = con.execute("SELECT map_name FROM matches WHERE match_id = ?", [mid]).fetchone()
    if not row:
        raise AnalysisError(f"no stored original for {mid}")
    src = app.layout.root / row[0]
    folder = cs2_folder(app) / "stratmax"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{mid}.dem"
    if not out.exists():  # the demo itself doesn't change; only re-copy when it's missing
        tmp = out.with_suffix(".tmp")
        with zstd.open(src, "rb") as fin, tmp.open("wb") as fout:
            shutil.copyfileobj(fin, fout, 4 << 20)
        os.replace(tmp, out)
    try:
        log = mistake_log(app, who, Query(match=mid, map_name=map_row[0] if map_row else None, scope="all"), limit=500)
        moments = log["entries"]
    except AnalysisError:  # e.g. not our match: no team moments, the demo still opens
        moments = []
    cfg = write_moments_cfg(app, mid, moments)
    return {
        "match_id": mid,
        "file": str(out),
        "bytes": out.stat().st_size,
        "cfg": str(cfg),
        "moments": [
            {
                "alias": f"sm{i}",
                "round": m["round"],
                "cs2_round": m.get("cs2_round"),
                "player": m.get("player"),
                "type": m["type"],
                "explanation": m["explanation"],
                "command": m["cs2"]["goto"],
            }
            for i, m in enumerate(moments, start=1)
        ],
        "steps": [
            "In CS2 open the console with ~ (Settings > Game > Enable Developer Console must be Yes)",
            f"playdemo stratmax/{mid}",
            "exec stratmax   - lists this match's flagged moments in the console",
            "sm1, sm2, ...   - jump to that moment (a few seconds before it)",
        ],
    }


__all__ = ["DETECTORS", "cs2_folder", "detector", "export_demo", "mistake_log", "write_moments_cfg"]
