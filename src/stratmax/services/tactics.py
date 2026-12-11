"""Their plays (Phase 15, D-145): a team's recurring plays on one map and side, found by grouping its rounds.

Scouting rules: only for my team and teams with scouting on (a benchmark preset scouts them; D-122, D-132), the same
as roles and habits. Rounds come from the maps pages' selection (scopes and the benchmark gate, D-122). Groups are
patterns with a count and a confidence, not claims about what the team meant to do.
"""

from __future__ import annotations

import time
from statistics import median
from typing import Any

import numpy as np
import polars as pl

from stratmax.analytics import playbook as PB
from stratmax.analytics import tactics as TA
from stratmax.queries.load import norm_map, position_samples
from stratmax.services.analysis import Analysis, AnalysisError
from stratmax.services.core import App

CACHE_S = 600
_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}
BUYS = {"full": "full", "all": None}
EXAMPLES = 8


def allowed(app: App, team: str) -> str | None:
    """None when this team's plays may be shown (my team, or a team a preset scouts); else why not."""
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.scouting import scouted_by

    if MyTeamView(app).is_my_team(team) or scouted_by(app, team.strip()):
        return None
    return (
        f"their plays are part of a scouting profile: shown only for your team and teams with scouting on (a "
        f"benchmark preset's scouting list); {team} is not scouted"
    )


def _zone_namer(app: App, a: Analysis, map_name: str, match_id: str):
    """A function naming the zone nearest a game position (zones need the game's place names; one match's positions
    are enough to know them)."""
    try:
        zm = a.zone_maps([map_name])[map_name]
        s = zm.assign(position_samples(app.layout, match_id, 64, app.timeout))
    except Exception:  # a description without zone names is still useful
        return lambda p: None
    s = s.filter(pl.col("zone").is_not_null())
    if s.height == 0:
        return lambda p: None
    sx, sy, sz = (s[c].to_numpy() for c in ("X", "Y", "Z"))
    zones = s["zone"].to_list()

    def name(p) -> str | None:
        i = int(np.argmin((sx - p[0]) ** 2 + (sy - p[1]) ** 2 + (4 * (sz - p[2])) ** 2))
        return zm.display_name(zones[i])

    return name


def _px(info: dict[str, Any], x: float, y: float) -> list[float]:
    return [round((x - info["pos_x"]) / info["scale"], 1), round((info["pos_y"] - y) / info["scale"], 1)]


def their_plays(
    app: App,
    team: str,
    map_name: str,
    side: str = "T",
    buy: str = "full",
    scope: str | None = None,
    threshold: float | None = None,
    min_rounds: int | None = None,
) -> dict[str, Any]:
    """The team's recurring plays on one map and side: groups of similar rounds with count, win %, confidence, the most
    typical round (where the players stand, utility, site, timing), example rounds and replay links."""
    why = allowed(app, team)
    if why:
        raise AnalysisError(why)
    side = (side or "T").upper()
    if side not in ("T", "CT"):
        raise AnalysisError("side must be T or CT")
    if buy not in BUYS:
        raise AnalysisError("buy must be 'full' (rounds the team bought fully) or 'all'")
    m = norm_map(map_name)
    if not m:
        raise AnalysisError("give a map, for example nuke or de_ancient")
    cfg = Analysis(app).cfg.tactics
    thr = cfg.threshold if threshold is None else float(threshold)
    mn = cfg.min_rounds if min_rounds is None else int(min_rounds)
    if not 0.05 <= thr <= 0.9:
        raise AnalysisError("threshold must be between 0.05 and 0.9")
    if not 2 <= mn <= 50:
        raise AnalysisError("min_rounds must be between 2 and 50")
    db = app.layout.catalog
    key = (
        team.strip().lower(),
        m,
        side,
        buy,
        scope or "default",
        thr,
        mn,
        tuple(cfg.times),
        cfg.by_site,
        db.stat().st_mtime if db.exists() else 0,
    )
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    out = _their_plays(app, team, m, side, buy, scope, thr, mn)
    if len(_cache) > 32:
        _cache.clear()
    _cache[key] = (time.monotonic(), out)
    return out


def _their_plays(
    app: App, team: str, m: str, side: str, buy: str, scope: str | None, thr: float, mn: int
) -> dict[str, Any]:
    from stratmax.services import mapviews as MV
    from stratmax.services.playbook import _round_data
    from stratmax.services.review import map_info

    a = Analysis(app)
    cfg = a.cfg.tactics
    times = sorted(float(t) for t in cfg.times)
    f = MV.MapFilters(map_name=m, team=team, side=side, buy=BUYS[buy], scope=scope or "default")
    sel = MV.select_rounds(app, f)
    rounds = sel.rounds.head(cfg.max_rounds)  # newest first
    data = _round_data(app, rounds.select("match_id", "round_num", "team_key", "freeze_end_tick", "tick_rate"), times)
    rows = [r for r in rounds.to_dicts() if (r["match_id"], int(r["round_num"])) in data]
    rds = [data[(r["match_id"], int(r["round_num"]))] for r in rows]
    notes = list(sel.notes)
    if rounds.height < sel.rounds.height:
        notes.append(f"only the newest {cfg.max_rounds} of {sel.rounds.height} rounds compared (tactics.max_rounds)")
    ev = a.cfg.confidence.events.level
    lvl_rounds = a.cfg.confidence.rounds.level
    base = {
        "team": sel.name,
        "map": m,
        "side": side,
        "buy": buy,
        "filters": f.described(),
        "settings": {"times": times, "threshold": thr, "min_rounds": mn},
    }
    if len(rds) < mn:
        return {
            **base,
            "plays": [],
            "other_rounds": len(rds),
            "sample": {
                "rounds": len(rds),
                "matches": len({r["match_id"] for r in rows}),
                "confidence": lvl_rounds(len(rds)),
            },
            "notes": [*notes, f"fewer than {mn} rounds with positions: nothing to group"],
        }
    g = TA.groups(rds, times, side, thr, mn, cfg.position_cap, cfg.utility_cap, cfg.by_site)
    d = g["distances"]
    try:
        info = map_info(m)
    except Exception:  # no radar: the page shows no mini map
        info = None
    zone = _zone_namer(app, a, m, rows[0]["match_id"])
    until = times[-1] + 5
    plays = []
    for i, grp in enumerate(g["plays"], 1):
        mem, med = grp["members"], grp["medoid"]
        won = sum(bool(rows[k]["won"]) for k in mem)
        d0 = rds[med]
        # where the most typical round's players stand at each time (zone names), and its utility
        stand = []
        for t in times:
            zs = [zone(p[t]) for p in d0["players"].values() if p.get(t) is not None]
            counts: dict[str, int] = {}
            for z in zs:
                counts[z or "?"] = counts.get(z or "?", 0) + 1
            stand.append(
                {
                    "t": t,
                    "alive": len(zs),
                    "zones": [{"zone": z, "players": n} for z, n in sorted(counts.items(), key=lambda x: -x[1])],
                }
            )
        util_n = {k: [] for k in TA.NADES}
        first_util, plants, plant_t = [], {}, []
        for k in mem:
            ns = [n for n in rds[k]["nades"] if n["type"] in TA.NADES and n["t"] <= until]
            for typ in TA.NADES:
                util_n[typ].append(sum(n["type"] == typ for n in ns))
            if ns:
                first_util.append(min(n["t"] for n in ns))
            site = rds[k].get("plant")
            plants[site or "none"] = plants.get(site or "none", 0) + 1
            if rds[k].get("plant_t") is not None:
                plant_t.append(rds[k]["plant_t"])
        order = sorted(mem, key=lambda k: d[med, k])
        examples = [
            {
                "match_id": rows[k]["match_id"],
                "round": int(rows[k]["round_num"]),
                "cs2_round": rows[k]["demo_round"],
                "played_at": rows[k]["played_at"].date().isoformat() if rows[k]["played_at"] else None,
                "opponent": rows[k]["opponent"],
                "won": bool(rows[k]["won"]),
                "buy": rows[k]["buy_type"],
                "distance": round(float(d[med, k]), 3),
                "typical": k == med,
                "replay": f"/replay?match={rows[k]['match_id']}&round={int(rows[k]['round_num'])}&t={int(times[0])}",
            }
            for k in order[:EXAMPLES]
        ]
        mini = None
        if info:
            mini = {
                "players": [
                    [_px(info, *p[t][:2]) if p.get(t) is not None else None for t in times]
                    for p in d0["players"].values()
                ],
                "nades": [
                    {"type": n["type"], "at": _px(info, n["x"], n["y"])}
                    for n in d0["nades"]
                    if n["type"] in TA.NADES and n["t"] <= until
                ],
            }
        plays.append(
            {
                "id": i,
                "rounds": len(mem),
                "won": won,
                "win_pct": round(won / len(mem) * 100, 1),
                "confidence": ev(len(mem)),
                "share": round(len(mem) / len(rds), 3),
                "spread": grp["spread"],
                "typical": examples[0],
                "stand": stand,
                "utility": {typ: int(median(v) + 0.5) for typ, v in util_n.items()},
                "first_utility_s": round(median(first_util), 1) if first_util else None,
                "sites": plants if side == "T" else None,
                "plant_s": round(median(plant_t), 1) if plant_t else None,
                "examples": examples,
                "all_rounds": [{"match_id": rows[k]["match_id"], "round": int(rows[k]["round_num"])} for k in order],
                "mini": mini,
            }
        )
    n = len(rds)
    return {
        **base,
        "plays": plays,
        "other_rounds": len(g["other"]),
        "other_by_site": _other_by_site(rows, rds, g["other"], side, ev),
        "sample": {"rounds": n, "matches": len({r["match_id"] for r in rows}), "confidence": lvl_rounds(n)},
        "notes": [
            *notes,
            f"rounds grouped by where the players stand at {', '.join(f'{t:g}' for t in times)} s after freeze end, "
            f"where their smokes and fires land (by {until:g} s)"
            + (" and the bomb site" if side == "T" else "")
            + (" (T rounds are grouped per planted site)" if side == "T" and cfg.by_site else "")
            + "; a play is a group of at least "
            + f"{mn} similar rounds. 'Typical' is the round most like the others of its group.",
            "a group is a recurring pattern in the stored rounds with its count, not proof of what the team planned; "
            "win % per group rests on few rounds (see confidence)",
        ],
    }


def _other_by_site(rows, rds, other: list[int], side: str, level) -> list[dict[str, Any]]:
    """The rounds in no group, per planted site on T ("other variations"), with rounds, won, win % and confidence."""
    by: dict[str, list[int]] = {}
    for k in other:
        site = (rds[k].get("plant") or "none") if side == "T" else "all"
        by.setdefault(site, []).append(k)
    out = []
    for site, ks in sorted(by.items(), key=lambda x: -len(x[1])):
        won = sum(bool(rows[k]["won"]) for k in ks)
        out.append(
            {
                "site": site,
                "rounds": len(ks),
                "won": won,
                "win_pct": round(won / len(ks) * 100, 1),
                "confidence": level(len(ks)),
                "examples": [
                    {
                        "match_id": rows[k]["match_id"],
                        "round": int(rows[k]["round_num"]),
                        "cs2_round": rows[k]["demo_round"],
                        "won": bool(rows[k]["won"]),
                        "replay": f"/replay?match={rows[k]['match_id']}&round={int(rows[k]['round_num'])}",
                    }
                    for k in ks[:EXAMPLES]
                ],
            }
        )
    return out


def save_as_play(
    app: App,
    team: str,
    map_name: str,
    side: str,
    group: int,
    name: str,
    buy: str = "full",
    threshold: float | None = None,
    min_rounds: int | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Save group `group` of `their_plays` (same filters) as a strat board play: made from its most typical round,
    the group's other rounds added as examples. The rounds are taken from the grouping itself, never from the caller."""
    from stratmax.services import playbook as PS

    if not (name or "").strip():
        raise AnalysisError("give the play a name")
    res = their_plays(app, team, map_name, side, buy, None, threshold, min_rounds)
    grp = next((p for p in res["plays"] if p["id"] == int(group)), None)
    if grp is None:
        raise AnalysisError(f"no group {group}: the rounds may have changed; load their plays again")
    rounds = grp["all_rounds"]
    cfg = Analysis(app).cfg.tactics
    first = rounds[0]
    res = PS.create_from_round(
        app, first["match_id"], int(first["round"]), name.strip(), team, list(cfg.times), None, notes
    )
    # the other rounds of the group as examples, in one save (they come from the same team, map and side)
    play = PS.find_play(app, res["play"]["id"], norm_map(map_name))
    for r in rounds[1:30]:
        ex = {"match_id": str(r["match_id"]), "round": int(r["round"])}
        if ex not in play.examples:
            play.examples.append(ex)
    saved = PS.save_play(app, PB.to_dict(play), base_updated=play.updated)
    return {**saved, "made_from": res.get("made_from"), "examples": len(play.examples)}


__all__ = ["allowed", "save_as_play", "their_plays"]
