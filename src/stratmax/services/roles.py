"""Roles for every player (Phase 14, D-143): the fit report's provisional role labels, shared.

`gather` collects what `analytics.fit.role_evidence` needs (setup areas, AWP rounds, flashes, distance to teammates)
from loaded frames; the fit and trial reports call it as before (their output is unchanged). `team_roles` and
`player_roles` give the labels for My Team's cards, The Ops (teams with scouting on only: an opponent's roles are part
of a habits profile) and the player profile (roster and watched players). Labels are provisional thresholds
(config/analysis.yaml, fit), always with their evidence and n; a player can have several roles or none.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import polars as pl

from stratmax.analytics import fit as F
from stratmax.analytics import timings
from stratmax.queries.load import Frames, grenade_throws, load_frames
from stratmax.services.analysis import STAT_TABLES, Analysis, AnalysisError, Query, _positions
from stratmax.services.core import App

KEY = ["match_id", "round_num", "steamid"]
ROLE_TABLES = (*STAT_TABLES, "positions")
READING = (
    "roles are provisional labels from thresholds (config/analysis.yaml, fit), each with its evidence and n; a player "
    "can have several or none; anchor and rotator only on maps with a zone file"
)


@dataclass
class RoleInputs:
    evidence: list[dict[str, Any]]  # one row per player and side (analytics.fit.role_evidence)
    setups: pl.DataFrame  # match_id, round_num, steamid, map_name, side, zone, area: where each player set up
    zone_maps: dict[str, Any]
    loadouts: tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]  # economy._loadouts: loadouts, transfers, buy ends
    live_throws: pl.DataFrame  # grenades thrown between freeze end and round end


def gather(a: Analysis, fr: Frames, f: pl.DataFrame, keep: pl.DataFrame) -> RoleInputs:
    """The role evidence for the kept player-rounds. fr: frames with ROLE_TABLES; f: facts of the kept player-rounds;
    keep: match_id, round_num, steamid."""
    from stratmax.services.economy import _loadouts

    zs, zm = _positions(a, fr, None)
    zs = zs.join(keep, on=KEY) if zs.height else zs
    setups = pl.DataFrame()
    if zs.height:
        setups = (
            zs.filter((pl.col("seconds") >= a.cfg.timings.setup_seconds) & pl.col("zone").is_not_null())
            .sort("tick")
            .group_by(*KEY, maintain_order=True)
            .first()
            .select(*KEY, "map_name", "side", "zone")
        )
        # Maps without a zone file have only the game's small place names: no areas there.
        area_of = {(m, z): ar for m, zmap in zm.items() if zmap.has_file for z, ar in zmap.area_of().items()}
        setups = setups.with_columns(
            area=pl.struct("map_name", "zone").map_elements(
                lambda s: area_of.get((s["map_name"], s["zone"])), return_dtype=pl.String
            )
        )
    throws = timings.throws_in_play(grenade_throws(fr.tables["grenades"]), fr.rounds, fr.tick_rates)
    live = throws.filter((pl.col("tick") >= pl.col("freeze_end_tick")) & (pl.col("tick") <= pl.col("end_tick")))
    flashes = live.filter(pl.col("type") == "flashbang").group_by(KEY).agg(thrown=pl.len())
    lo = _loadouts(a.app, fr)
    loads = lo[0]
    prim = loads.select(*KEY, "primary")
    alone = F.alone_shares(fr.tables["positions"], fr.player_rounds, fr.rounds, a.cfg.duels.alone_range)
    cast = [pl.col("round_num").cast(pl.Int32), pl.col("steamid").cast(pl.UInt64)]
    ev = F.role_evidence(
        f.with_columns(cast),
        prim.with_columns(cast),
        alone.with_columns(cast) if alone.height else alone,
        setups.with_columns(cast) if setups.height else setups,
        flashes.with_columns(cast),
    )
    return RoleInputs(ev, setups, zm, lo, live)


def labelled(ev: list[dict[str, Any]], cfg, few: int, level) -> dict[str, dict[str, Any]]:
    """Pure: {steamid: {"sides": {side: {roles, rounds, confidence, evidence}}, "tags": [...]}} from evidence rows."""
    out: dict[str, dict[str, Any]] = {}
    for e in ev:
        got = F.role_labels(e, cfg, few)
        p = out.setdefault(str(e["steamid"]), {"sides": {}, "tags": []})
        p["sides"][e["side"]] = {
            "roles": got,
            "rounds": e["rounds"],
            "confidence": level(e["rounds"]),
            "evidence": {
                k: round(v, 3) if isinstance(v, float) else v for k, v in e.items() if k not in ("steamid", "side")
            },
        }
    for p in out.values():
        by_role: dict[str, list[str]] = {}
        for side in ("T", "CT"):
            for r in (p["sides"].get(side) or {}).get("roles", []):
                by_role.setdefault(r["role"], []).append(side)
        p["tags"] = [{"role": r, "sides": s} for r, s in by_role.items()]
    return out


def _labels(a: Analysis, fr: Frames, f: pl.DataFrame) -> dict[str, dict[str, Any]]:
    keep = f.select(KEY).unique()
    ri = gather(a, fr, f, keep)
    conf = a.cfg.confidence
    return labelled(ri.evidence, a.cfg.fit, conf.rounds.insufficient_below, conf.rounds.level)


def allowed_team(app: App, team: str) -> str | None:
    """None when roles may be shown for this team (my team, or a team a preset scouts); else why not."""
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.scouting import scouted_by

    if MyTeamView(app).is_my_team(team) or scouted_by(app, team.strip()):
        return None
    return (
        f"roles are part of a habits profile: shown only for your team and teams with scouting on (a benchmark "
        f"preset's scouting list); {team} is not scouted"
    )


CACHE_S = 600
_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}


def team_roles(app: App, team: str) -> dict[str, Any]:
    """Roles of every player who played for this team in its stored matches (my team: never benchmark demos).
    Kept for a few minutes per team, and worked out again after any change to the stored matches."""
    why = allowed_team(app, team)
    if why:
        raise AnalysisError(why)
    db = app.layout.catalog
    key = (team.strip().lower(), db.stat().st_mtime if db.exists() else 0)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    out = _team_roles(app, team)
    _cache[key] = (time.monotonic(), out)
    return out


def _team_roles(app: App, team: str) -> dict[str, Any]:
    from stratmax.services.teams import _names, _team_frames

    a = Analysis(app)
    name, pairs, fr = _team_frames(a, team, Query(), ROLE_TABLES)
    f = a.facts(fr).join(pairs, on=["match_id", "team_key"])
    if f.height == 0:
        raise AnalysisError(f"{name} has no stored rounds")
    out = _labels(a, fr, f)
    names = _names(a, [int(s) for s in out])
    rounds = dict(f.group_by("steamid").agg(n=pl.len()).iter_rows())
    players = [
        {"steamid": s, "name": names.get(int(s)), "rounds": int(rounds.get(int(s), 0)), **p} for s, p in out.items()
    ]
    players.sort(key=lambda p: -p["rounds"])
    return {
        "team": name,
        "players": players,
        "sample": {"matches": pairs["match_id"].n_unique(), "rounds": f.select("match_id", "round_num").n_unique()},
        "notes": [READING, *a.scout_notes],
    }


def player_roles(app: App, sid: int, q: Query | None = None) -> dict[str, Any]:
    """One player's roles from their own matches among `q`'s (default scope); roster and watched players only."""
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.prospects import watched
    from stratmax.storage import catalog

    entries = MyTeamView(app).entries()
    known = {int(s) for s in entries["steamid"].to_list()} if entries.height else set()
    if sid not in known and sid not in watched(app):
        return {
            "missing": "roles are shown for your roster and watched players; for an opponent's players see The Ops "
            "(teams with scouting on)"
        }
    a = Analysis(app)
    with catalog.read(app.layout, app.timeout) as con:
        theirs = {r[0] for r in con.execute("SELECT match_id FROM match_players WHERE steamid = ?", [sid]).fetchall()}
    try:
        ms = a.matches(q or Query())
    except AnalysisError as exc:
        return {"missing": str(exc)}
    ms = ms.filter(pl.col("match_id").is_in(sorted(theirs)))
    if ms.height == 0:
        return {"missing": "no stored rounds in these matches"}
    fr = load_frames(app.layout, ms, ROLE_TABLES, app.timeout)
    f = a.apply(a.facts(fr).filter(pl.col("steamid") == sid), q or Query())
    if f.height == 0:
        return {"missing": "no stored rounds in these matches"}
    p = _labels(a, fr, f).get(str(sid)) or {"sides": {}, "tags": []}
    return {"summary": summary(p), **p, "rounds": f.height, "matches": f["match_id"].n_unique(), "notes": [READING]}


def summary(p: dict[str, Any]) -> list[str]:
    """Pure: one line per side, e.g. "T: entry (in the first duel of 31% of rounds), n=94, medium"."""
    out = []
    for side in ("T", "CT"):
        x = p["sides"].get(side)
        if not x:
            continue
        roles = "; ".join(f"{r['role']} ({r['because']})" for r in x["roles"]) or "no clear role"
        out.append(f"{side}: {roles}, n={x['rounds']}, {x['confidence']}")
    return out
