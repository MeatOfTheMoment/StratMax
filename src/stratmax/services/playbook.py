"""Playbook (Phase 9e, D-107): plays stored as YAML in data/playbook/<map>/, made from real rounds or on the page,
and recognised in stored rounds.

The playbook is team strategy, not a private note: the AI may read it, except plays marked private (the MCP redaction
removes every dict with `private: true`). It lives under data/ (not committed). Every save keeps the previous version
in data/playbook/<map>/history/.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from stratmax.analytics import playbook as PB
from stratmax.queries.load import load_frames, norm_map
from stratmax.services.analysis import Analysis, AnalysisError
from stratmax.services.core import App, resolve_match_id
from stratmax.settings.yamlcache import load_yaml
from stratmax.storage import catalog, parquet

log = logging.getLogger("stratmax.playbook")
DEFAULT_TIMES = (10.0, 20.0, 30.0)
ROUND_KEYS = ["match_id", "round_num"]
SIDE_NAMES = {"terrorist": "T", "counter-terrorist": "CT", "t": "T", "ct": "CT"}


def _now() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")


def _root(app: App) -> Path:
    return app.layout.root / "playbook"


def _err(fn):
    def wrapped(*a, **k):
        try:
            return fn(*a, **k)
        except PB.PlayError as exc:
            raise AnalysisError(str(exc)) from exc

    wrapped.__name__, wrapped.__doc__ = fn.__name__, fn.__doc__
    return wrapped


# --- store ------------------------------------------------------------------------------------------------------------
def load_plays(app: App, map_name: str | None = None) -> list[PB.Play]:
    root = _root(app)
    maps = [norm_map(map_name)] if map_name else [p.name for p in root.iterdir() if p.is_dir()] if root.is_dir() else []
    out = []
    for m in maps:
        folder = root / m
        for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
            try:
                out.append(PB.from_dict(load_yaml(path) or {}))
            except (PB.PlayError, yaml.YAMLError, OSError) as exc:
                log.warning("play file %s skipped: %s", path.name, exc)
    return out


def find_play(app: App, ref: str, map_name: str | None = None) -> PB.Play:
    plays = load_plays(app, map_name)
    r = ref.strip().lower()
    hits = [p for p in plays if p.id == r] or [p for p in plays if p.name.lower() == r]
    if not hits:
        known = ", ".join(sorted(f"{p.name} ({p.map}, {p.side})" for p in plays)[:20])
        raise AnalysisError(f"no play {ref!r}" + (f"; plays: {known}" if known else "; the playbook is empty"))
    if len(hits) > 1:
        raise AnalysisError(f"{ref!r} fits several plays on different maps; give the map too")
    return hits[0]


def _write(app: App, play: PB.Play) -> Path:
    folder = _root(app) / play.map
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{play.id}.yaml"
    if path.exists():
        hist = folder / "history"
        hist.mkdir(exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        (hist / f"{play.id}@{stamp}.yaml").write_bytes(path.read_bytes())
    header = (
        f"# StratMax play (Phase 9e, D-107): {play.name}. Positions are game coordinates; times are seconds after\n"
        "# freeze end. Edit on the review page (Playbook) or here; the previous version is kept in history/.\n"
    )
    text = header + yaml.safe_dump(PB.to_dict(play), sort_keys=False, allow_unicode=True, width=110)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


@_err
def save_play(app: App, data: dict[str, Any], base_updated: str | None = None, new: bool = False) -> dict[str, Any]:
    """Create (new=True) or replace a play. A replace is refused when the file changed since `base_updated`."""
    from stratmax.services.coaching import clean_shapes

    play = PB.from_dict(data)
    play.shapes = clean_shapes(data.get("shapes") or [])  # same rules as drawings on rounds (D-106)
    for sh, raw in zip(play.shapes, data.get("shapes") or [], strict=False):
        if isinstance(raw, dict) and isinstance(raw.get("window"), list | tuple) and len(raw["window"]) == 2:
            a, b = (float(x) for x in raw["window"])  # optional: shown from a to b seconds after freeze end
            if 0 <= a <= b <= 200:
                sh["window"] = [round(a, 1), round(b, 1)]
    existing = {p.id: p for p in load_plays(app, play.map)}
    if new:
        base, n = play.id, 2
        while play.id in existing:
            play.id = f"{base}-{n}"[:60]
            n += 1
        play.created = _now()
    else:
        old = existing.get(play.id)
        if old is None:
            raise AnalysisError(f"no play {play.id!r} on {play.map} to change")
        if base_updated and old.updated and old.updated != base_updated:
            raise AnalysisError("the play was changed elsewhere since it was opened; reload it first")
        play.created = old.created
    play.updated = _now()
    path = _write(app, play)
    log.info("play saved: %s", path.name)
    return {"play": PB.to_dict(play), "file": str(path)}


def delete_play(app: App, ref: str, map_name: str | None = None) -> dict[str, Any]:
    play = find_play(app, ref, map_name)
    path = _root(app) / play.map / f"{play.id}.yaml"
    hist = path.parent / "history"
    hist.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    os.replace(path, hist / f"{play.id}@{stamp}-deleted.yaml")
    return {"deleted": play.name, "kept_in": str(hist)}


def list_plays(app: App, map_name: str | None = None, side: str | None = None) -> dict[str, Any]:
    plays = [p for p in load_plays(app, map_name) if not side or p.side == side.upper()]
    return {
        "plays": [
            {
                "id": p.id,
                "name": p.name,
                "map": p.map,
                "side": p.side,
                "team": p.team,
                "variant_of": p.variant_of,
                "target_site": p.target_site,
                "slots": len(p.slots),
                "grenades": len(p.utility),
                "times": p.times,
                "examples": len(p.examples),
                "private": p.private,
                "notes": p.notes,
            }
            for p in sorted(plays, key=lambda p: (p.map, p.side, p.name.lower()))
        ],
        "notes": ["plays live in data/playbook/<map>/ as YAML; private plays are never sent to an AI client"],
    }


def get_play(app: App, ref: str, map_name: str | None = None) -> dict[str, Any]:
    return PB.to_dict(find_play(app, ref, map_name))


# --- round data -------------------------------------------------------------------------------------------------------
def _round_data(app: App, rounds: pl.DataFrame, times: list[float]) -> dict[tuple[str, int], dict[str, Any]]:
    """For each (match, round) of `rounds` (match_id, round_num, team_key, freeze_end_tick, tick_rate): the team's
    players' positions at `times`, the team's grenades and the planted site."""
    out: dict[tuple[str, int], dict[str, Any]] = {}
    if rounds.height == 0:
        return out
    ids = rounds["match_id"].unique().to_list()
    with catalog.read(app.layout, app.timeout) as con:
        marks = ", ".join("?" for _ in ids)
        mdf = pl.from_arrow(
            con.sql(
                f"SELECT match_id, map_name, match_type, tick_rate, played_at FROM matches WHERE match_id IN ({marks})",  # noqa: S608
                params=ids,
            ).to_arrow_table()
        )
        names = dict(
            con.execute(
                f"SELECT CAST(steamid AS VARCHAR), name FROM match_players WHERE match_id IN ({marks})",  # noqa: S608
                ids,
            ).fetchall()
        )
        paths = dict(
            con.execute(
                f"SELECT match_id, path FROM match_artifacts WHERE table_name = 'ticks' AND match_id IN ({marks})",  # noqa: S608
                ids,
            ).fetchall()
        )
    fr = load_frames(app.layout, mdf, ("smokes", "fires", "grenades", "bomb"), app.timeout)
    pr = fr.player_rounds.with_columns(pl.col("round_num").cast(pl.Int64), pl.col("steamid").cast(pl.UInt64))
    nades = PB.landings(*(fr.tables.get(t, pl.DataFrame()) for t in ("smokes", "fires", "grenades")))
    bomb = fr.tables.get("bomb", pl.DataFrame())
    plants = (
        {
            (m, int(r)): (s, tick)
            for m, r, s, tick in bomb.filter(pl.col("event") == "finish_plant")
            .select("match_id", "round_num", "bombsite", "tick")
            .iter_rows()
        }
        if bomb.height
        else {}
    )
    for (mid,), rows in rounds.group_by(["match_id"], maintain_order=True):
        rate = float(rows["tick_rate"][0])
        want = sorted({int(fe + round(t * rate)) for fe in rows["freeze_end_tick"].to_list() for t in times})
        t = pl.DataFrame()
        if paths.get(mid) and want:
            path = (app.layout.root / paths[mid]).as_posix().replace("'", "''")
            rn = ", ".join(str(int(r)) for r in rows["round_num"].to_list())
            t = parquet.query(
                f"SELECT tick, steamid, X, Y, Z, is_alive, round_num FROM read_parquet('{path}') "  # noqa: S608
                f"WHERE round_num IN ({rn}) AND tick IN ({', '.join(map(str, want))})"
            )
        for r in rows.to_dicts():
            rn = int(r["round_num"])
            team = pr.filter(
                (pl.col("match_id") == mid) & (pl.col("round_num") == rn) & (pl.col("team_key") == r["team_key"])
            )["steamid"].to_list()
            fe = int(r["freeze_end_tick"])
            players: dict[str, dict[float, tuple | None]] = {str(s): {} for s in team}
            tr = t.filter(pl.col("round_num") == rn) if t.height else t
            at = {}
            for tick, sid, x, y, z, alive, _ in tr.iter_rows() if tr.height else []:
                at[(int(tick), str(sid))] = (x, y, z) if alive and x is not None else None
            for sid in players:
                for sec in times:
                    players[sid][sec] = at.get((fe + round(sec * rate), sid))
            n = nades.filter(
                (pl.col("match_id") == mid) & (pl.col("round_num") == rn) & pl.col("thrower_steamid").is_in(team)
            )
            out[(mid, rn)] = {
                "players": players,
                "names": {s: names.get(s, s) for s in players},
                "nades": [
                    {
                        "type": a,
                        "t": round((tick - fe) / rate, 1),
                        "x": x,
                        "y": y,
                        "z": z,
                        "by": names.get(str(by), str(by)),
                    }
                    for a, tick, x, y, z, by in n.select("type", "tick", "x", "y", "z", "thrower_steamid").iter_rows()
                ],
                "plant": (plants.get((mid, rn)) or (None, None))[0],
                "plant_t": None if plants.get((mid, rn)) is None else round((plants[(mid, rn)][1] - fe) / rate, 1),
            }
    return out


def _round_info(app: App, match: str, rn: int, team: str) -> tuple[pl.DataFrame, str, str]:
    """One round of one team as a selection row, its side and the team's name."""
    from stratmax.services.teams import resolve_team

    mid = resolve_match_id(app, match)
    a = Analysis(app)
    name, pairs = resolve_team(a, team, [mid])
    key = pairs["team_key"][0]
    with catalog.read(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT r.freeze_end_tick, m.tick_rate, m.map_name, "
            "(SELECT any_value(side) FROM player_rounds p WHERE p.match_id = r.match_id AND p.round_num = r.round_num "
            "AND p.team_key = ?) FROM rounds r JOIN matches m USING (match_id) "
            "WHERE r.match_id = ? AND r.round_num = ?",
            [key, mid, int(rn)],
        ).fetchone()
    if row is None or row[3] is None:
        raise AnalysisError(f"match {mid} has no round {rn} for {name}")
    df = pl.DataFrame(
        {
            "match_id": [mid],
            "round_num": [int(rn)],
            "team_key": [key],
            "freeze_end_tick": [int(row[0])],
            "tick_rate": [float(row[1])],
        }
    )
    return df, row[3], f"{name}|{row[2]}"


@_err
def create_from_round(
    app: App,
    match: str,
    rn: int,
    name: str,
    team: str = "my team",
    times: list[float] | None = None,
    nade_types: list[str] | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """A new play from one real round: the team's positions at `times` and its smokes and fires."""
    times = sorted({round(float(t), 1) for t in (times or DEFAULT_TIMES)})
    if not times or len(times) > 6 or min(times) < 0 or max(times) > 200:
        raise AnalysisError("give 1 to 6 times between 0 and 200 seconds after freeze end")
    df, side, who = _round_info(app, match, rn, team)
    team_name, map_name = who.split("|")
    data = _round_data(app, df, times)[(df["match_id"][0], int(rn))]
    types = tuple(nade_types or ("smoke", "fire"))
    bad = [t for t in types if t not in PB.NADE_TYPES]
    if bad:
        raise AnalysisError(f"grenade types are {', '.join(PB.NADE_TYPES)}")
    play = PB.template_from_round(
        name, map_name, side, times, data["players"], data["names"], data["nades"], data["plant"], types, team=team
    )
    play.notes = notes
    play.examples = [{"match_id": df["match_id"][0], "round": int(rn)}]
    res = save_play(app, PB.to_dict(play), new=True)
    res["made_from"] = {"match_id": df["match_id"][0], "round": int(rn), "team": team_name, "side": side}
    return res


@_err
def add_example(app: App, ref: str, match: str, rn: int, map_name: str | None = None) -> dict[str, Any]:
    """Add a round as another example of a play and show how far the examples' players stood from the template."""
    play = find_play(app, ref, map_name)
    df, side, who = _round_info(app, match, rn, play.team)
    if side != play.side or who.split("|")[1] != play.map:
        raise AnalysisError(f"that round was {who.split('|')[1]} {side}; the play is {play.map} {play.side}")
    ex = {"match_id": df["match_id"][0], "round": int(rn)}
    if ex not in play.examples:
        play.examples.append(ex)
    d = PB.to_dict(play)
    saved = save_play(app, d, base_updated=play.updated)
    return {**saved, "spread": example_spread(app, play.id, play.map)}


def example_spread(app: App, ref: str, map_name: str | None = None) -> dict[str, Any]:
    play = find_play(app, ref, map_name)
    rows = []
    for ex in play.examples:
        try:
            df, _side, _ = _round_info(app, ex["match_id"], ex["round"], play.team)
        except AnalysisError:
            continue
        rows.append((df, _round_data(app, df, play.times).get((df["match_id"][0], ex["round"]))))
    rounds = [d["players"] for _df, d in rows if d]
    names = {k: v for _df, d in rows if d for k, v in d["names"].items()}
    out = PB.spread(play, rounds, names)
    out["current_distance"] = play.distance
    return out


# --- recognition ------------------------------------------------------------------------------------------------------
def _same_team(a: str, b: str, view) -> bool:
    if view.is_my_team(a) and view.is_my_team(b):
        return True
    return a.strip().lower() == b.strip().lower()


def recognise(
    app: App,
    team: str,
    map_name: str,
    side: str | None = None,
    match: str | None = None,
    scope: str | None = None,
    play: str | None = None,
    filters=None,
    include_private: bool = True,
) -> dict[str, Any]:
    """Every fitting round of the team on the map, with the best-matching play (or none) and the scores of all of the
    team's plays for that map and side."""
    from stratmax.services import mapviews as MV
    from stratmax.services.myteam import MyTeamView

    view = MyTeamView(app)
    f = filters or MV.MapFilters(
        map_name=norm_map(map_name) or "", team=team, side=side, match=match, scope=scope or "default"
    )
    plays = [
        p
        for p in load_plays(app, f.map_name)
        if _same_team(p.team, f.team, view) and (include_private or not p.private)
    ]
    if play:
        plays = [p for p in plays if p.id == play.strip().lower() or p.name.lower() == play.strip().lower()]
    if f.side:
        plays = [p for p in plays if p.side == f.side]
    elif play and plays:  # one play: only the rounds on its side
        from dataclasses import replace

        f = replace(f, side=plays[0].side)
    if not plays:
        raise AnalysisError(
            f"no plays for {f.team} on {f.map_name}"
            + (f" ({f.side})" if f.side else "")
            + ": make one from a round first (create_play_from_round, or Playbook on the review page)"
        )
    sel = MV.select_rounds(app, f)
    rounds = sel.rounds
    times = sorted({t for p in plays for t in p.times})
    data = _round_data(app, rounds.select("match_id", "round_num", "team_key", "freeze_end_tick", "tick_rate"), times)
    out_rounds, counts = [], Counter()
    for r in rounds.to_dicts():
        d = data.get((r["match_id"], int(r["round_num"])))
        if d is None:
            continue
        scored = [
            PB.score_round(p, d["players"], d["nades"], d["plant"], d["names"])
            for p in plays
            if p.side == r["side"] and (not p.buys or r["buy_type"] in p.buys)
        ]
        scored.sort(key=lambda s: -s["score"])
        best = scored[0] if scored and scored[0]["matches"] else None
        counts[best["play"] if best else None] += 1
        out_rounds.append(
            {
                "match_id": r["match_id"],
                "round": int(r["round_num"]),
                "cs2_round": r["demo_round"],
                "played_at": r["played_at"].date().isoformat() if r["played_at"] else None,
                "opponent": r["opponent"],
                "side": r["side"],
                "buy": r["buy_type"],
                "won": bool(r["won"]),
                "score_before": [int(r["us"]), int(r["them"])],
                "play": best["play"] if best else None,
                "match_score": best["score"] if best else None,
                "scores": {s["play"]: s["score"] for s in scored},
                "detail": best,
            }
        )
    names = {p.id: p.name for p in plays}
    a = Analysis(app)
    n = len(out_rounds)
    return {
        "team": sel.name,
        "map": f.map_name,
        "filters": f.described(),
        "plays": [{**{"id": p.id, "name": p.name, "side": p.side, "private": p.private}} for p in plays],
        "summary": [
            {
                "play": names.get(k) if k else "no known play",
                "id": k,
                "rounds": v,
                "share": round(v / n, 3) if n else None,
            }
            for k, v in counts.most_common()
        ],
        "rounds": out_rounds,
        "sample": {
            "rounds": n,
            "matches": len({r["match_id"] for r in out_rounds}),
            "confidence": a.cfg.confidence.rounds.level(n),
        },
        "notes": [
            *sel.notes,
            "a round gets the best-matching play when its score reaches the play's threshold, otherwise 'no known "
            "play'; scores are 0-1 from positions (60 %), grenades (25 %) and the bomb site (15 %) where the play "
            "has them",
        ],
    }


def play_report(
    app: App,
    ref: str,
    team: str | None = None,
    map_name: str | None = None,
    scope: str | None = None,
    include_private: bool = True,
):
    """How often a play was run, when, with what result, and how well: per slot how often the player was in place."""
    from stratmax.services.mapviews import MapFilters

    play = find_play(app, ref, map_name)
    if play.private and not include_private:
        raise AnalysisError(f"{play.name!r} is marked private, so it is not shared with an AI client")
    who = team or play.team
    f = MapFilters(map_name=play.map, team=who, side=play.side, scope=scope or "default")
    rec = recognise(app, who, play.map, filters=f, play=play.id)
    ran = [r for r in rec["rounds"] if r["play"] == play.id]
    a = Analysis(app)
    lv = a.cfg.confidence.rounds.level
    n, total = len(ran), len(rec["rounds"])
    won = sum(r["won"] for r in ran)
    slots: dict[str, Counter] = {s.name: Counter() for s in play.slots}
    for r in ran:
        for s in r["detail"]["slots"]:
            for c in s["checks"]:
                slots[s["slot"]]["checks"] += 1
                slots[s["slot"]]["in_place"] += c["in_place"]
                slots[s["slot"]]["dead"] += c["dead"]
    nades: dict[str, Counter] = {}
    for r in ran:
        for u in r["detail"]["utility"]:
            key = u.get("label") or u["type"]
            nades.setdefault(key, Counter())
            nades[key]["n"] += 1
            nades[key]["found"] += u["found"]
            nades[key]["late"] += bool(u.get("found") and u.get("late_s", 0) > play.time_tolerance)
    by_buy = Counter(r["buy"] for r in ran)
    site = sum(1 for r in ran if play.target_site and r["detail"]["plant_site"] == play.target_site)
    return {
        "play": PB.to_dict(play),
        "team": rec["team"],
        "run": {"rounds": n, "of_rounds": total, "share": round(n / total, 3) if total else None, "confidence": lv(n)},
        "won": {"rounds": won, "rate": round(won / n, 3) if n else None, "n": n, "confidence": lv(n)},
        "reached_site": (
            {"rounds": site, "rate": round(site / n, 3) if n else None, "n": n} if play.target_site else None
        ),
        "by_buy": dict(by_buy),
        "execution": {
            "slots": [
                {
                    "slot": k,
                    "in_place_rate": round(c["in_place"] / c["checks"], 3) if c["checks"] else None,
                    "dead_rate": round(c["dead"] / c["checks"], 3) if c["checks"] else None,
                    "checks": c["checks"],
                }
                for k, c in slots.items()
            ],
            "grenades": [
                {"grenade": k, "found_rate": round(c["found"] / c["n"], 3), "late": c["late"], "n": c["n"]}
                for k, c in nades.items()
            ],
        },
        "rounds": [
            {k: r[k] for k in ("match_id", "round", "cs2_round", "played_at", "opponent", "buy", "won", "match_score")}
            for r in ran
        ],
        "sample": rec["sample"],
        "notes": [
            *rec["notes"],
            "win rate and execution are observations over the rounds where the play was recognised, with n; they "
            "are contributing factors at most, never proof that the play wins or loses rounds",
        ],
    }


def playlist_from_play(app: App, ref: str, name: str, only: str = "all", map_name: str | None = None):
    """A playlist of the rounds where a play was run (only='lost' or 'won' to narrow it)."""
    from stratmax.services.coaching import create_playlist

    rep = play_report(app, ref, map_name=map_name)
    rounds = [r for r in rep["rounds"] if only == "all" or (only == "won") == r["won"]]
    if not rounds:
        raise AnalysisError("no rounds where the play was run fit that")
    items = [
        {"match_id": r["match_id"], "round": r["round"], "comment": f"match score {r['match_score']}"} for r in rounds
    ]
    return create_playlist(
        app,
        name,
        f"rounds where '{rep['play']['name']}' was run ({only})",
        items=items,
        recipe={"play": rep["play"]["id"], "only": only},
    )


__all__ = [
    "add_example",
    "create_from_round",
    "delete_play",
    "example_spread",
    "find_play",
    "get_play",
    "list_plays",
    "load_plays",
    "play_report",
    "playlist_from_play",
    "recognise",
    "save_play",
]


_height_cache: dict[str, Any] = {}


def heights(app: App, map_name: str, points: list[Any]) -> dict[str, Any]:
    """The height (z) players really stand at, for points placed on the strat board: the stored position nearest to
    each [x, y, level] (within 400 units, on that floor), else None. Heights matter when plays are recognised."""
    import numpy as np

    from stratmax.services.mapedit import position_sample
    from stratmax.services.review import map_info

    m = norm_map(map_name) or ""
    if len(points) > 200:
        raise AnalysisError("at most 200 points at once")
    if m not in _height_cache:
        s = position_sample(app, m)
        _height_cache[m] = (
            (s["X"].to_numpy(), s["Y"].to_numpy(), s["Z"].to_numpy()) if s.height else (np.array([]),) * 3
        )
    xs, ys, zs = _height_cache[m]
    lower = map_info(m)["lower_below"]
    out = []
    for p in points:
        try:
            x, y, level = float(p[0]), float(p[1]), str(p[2]) if len(p) > 2 else "upper"
        except (TypeError, ValueError, IndexError) as exc:
            raise AnalysisError("points are [x, y, level]") from exc
        if not len(xs):
            out.append(None)
            continue
        mask = np.ones(len(xs), dtype=bool)
        if lower is not None:
            mask = zs < lower if level == "lower" else zs >= lower
        if not mask.any():
            out.append(None)
            continue
        d = (xs[mask] - x) ** 2 + (ys[mask] - y) ** 2
        i = int(d.argmin())
        out.append(round(float(zs[mask][i]), 1) if d[i] <= 400.0**2 else None)
    return {"z": out}
