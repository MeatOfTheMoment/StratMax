"""Heatmaps and the round overlay for the review page (Phase 9c, D-105), from stored tables only.

Both start from the same round selection: one team (my team by its players, any other by the name in the demo) or one
player, on one map, filtered by side, buy, the opponent's buy, score situation, opponent, lineup, scope, match type and
dates. Benchmark matches are only read when the scope asks for them, and then only for my team, teams on a preset's
`scouting:` list and watched or roster players (CLAUDE.md). Notes are never read.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

import polars as pl

from stratmax.analytics import heatmap as H
from stratmax.analytics.buy_types import FILTER_ALIASES, FULL_BUY_TYPES
from stratmax.analytics.pressure import match_point_flags
from stratmax.queries.load import SCOPE_DEFAULT, Frames, load_frames, norm_map
from stratmax.services.analysis import Analysis, AnalysisError, Query
from stratmax.services.core import App
from stratmax.storage import catalog, parquet

ROUND_KEYS = ["match_id", "round_num"]  # kills name sides "terrorist" / "counter-terrorist"


@dataclass(frozen=True)
class MapFilters:
    map_name: str
    team: str = "my team"
    player: str | None = None
    side: str | None = None
    buy: str | None = None
    their_buy: str | None = None
    score: str = "any"
    opponent: str | None = None
    lineup: tuple[str, ...] = ()
    scope: str = SCOPE_DEFAULT
    match_type: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    match: str | None = None
    from_s: float | None = None  # positions heatmaps: only this window after freeze end
    to_s: float | None = None

    @classmethod
    def from_params(cls, p: Mapping[str, str]) -> MapFilters:
        """From the page's query string; empty values mean "not set"."""

        def get(k: str) -> str | None:
            v = (p.get(k) or "").strip()
            return v or None

        def day(k: str) -> date | None:
            v = get(k)
            try:
                return date.fromisoformat(v) if v else None
            except ValueError as exc:
                raise AnalysisError(f"{k} must be a date like 2026-11-30, not {v!r}") from exc

        def num(k: str) -> float | None:
            v = get(k)
            try:
                return float(v) if v else None
            except ValueError as exc:
                raise AnalysisError(f"{k} must be a number of seconds, not {v!r}") from exc

        if not get("map"):
            raise AnalysisError("pick a map")
        return cls(
            map_name=norm_map(get("map")) or "",
            team=get("team") or "my team",
            player=get("player"),
            side=(get("side") or "").upper() or None,
            buy=get("buy"),
            their_buy=get("their_buy"),
            score=get("score") or "any",
            opponent=get("opponent"),
            lineup=tuple(s.strip() for s in (get("lineup") or "").split(",") if s.strip()),
            scope=get("scope") or SCOPE_DEFAULT,
            match_type=get("match_type"),
            date_from=day("from"),
            date_to=day("to"),
            match=get("match"),
            from_s=num("from_s"),
            to_s=num("to_s"),
        )

    def described(self) -> dict[str, Any]:
        out = {k: v for k, v in self.__dict__.items() if v not in (None, (), "any")}
        for k in ("date_from", "date_to"):
            if k in out:
                out[k] = out[k].isoformat()
        if "lineup" in out:
            out["lineup"] = list(out["lineup"])
        return out


@dataclass
class Selection:
    name: str  # the team's or player's name
    steamid: int | None  # set for a player
    is_my_team: bool
    rounds: pl.DataFrame  # one row per selected team-round
    fr: Frames
    names: dict[int, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _i64(df: pl.DataFrame) -> pl.DataFrame:
    return df.with_columns(pl.col("round_num").cast(pl.Int64)) if "round_num" in df.columns else df


def _benchmark_gate(app: App, used: list[str], mine: bool, sid: int | None, name: str) -> list[str]:
    """Benchmark demos are for benchmarks: views of a team or player from them only for my team, scouting teams of a
    preset and watched or roster players. Returns notes; raises when the view is not allowed."""
    if not used:
        return []
    marks = ", ".join("?" for _ in used)
    with catalog.read(app.layout, app.timeout) as con:
        bench = {
            r[0]
            for r in con.execute(
                f"SELECT DISTINCT match_id FROM match_scopes WHERE scope = 'benchmark' AND match_id IN ({marks})",  # noqa: S608
                used,
            ).fetchall()
        }
    if not bench or mine:
        return []
    if sid is not None:
        from stratmax.services.myteam import MyTeamView
        from stratmax.services.prospects import watched

        allowed = set(watched(app)) | {int(s) for s in MyTeamView(app).entries()["steamid"].to_list()}
        if sid in allowed:
            return [f"{len(bench)} benchmark matches included (a watched or roster player)"]
        raise AnalysisError(
            f"{name} played in {len(bench)} benchmark matches in this scope; benchmark demos are only used for "
            "benchmarks, so player views from them are only built for watched or roster players. Pick a scope "
            "without benchmarks (e.g. 'default') or add the player to the watchlist."
        )
    from stratmax.benchmarks.presets import load_presets

    scouting = {t.lower(): p.id for p in load_presets(app.settings.config_dir).values() for t in p.scouting}
    if name.lower() in scouting:
        return [f"{len(bench)} benchmark matches included ({name} is on the scouting list of {scouting[name.lower()]})"]
    raise AnalysisError(
        f"{name} appears in {len(bench)} benchmark matches in this scope; benchmark demos are only used for "
        "benchmarks, so team views from them are only built for teams on a preset's scouting list "
        "(config/presets/*.yaml, scouting:). Pick a scope without benchmarks (e.g. 'default')."
    )


def select_rounds(app: App, f: MapFilters) -> Selection:
    from stratmax.roster import recognition as R
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.pressure import _rules
    from stratmax.services.teams import resolve_team

    a = Analysis(app)
    q = Query(map_name=f.map_name, side=f.side, round_type=f.buy, match_type=f.match_type, match=f.match, scope=f.scope)
    if f.their_buy and f.their_buy not in (*FULL_BUY_TYPES, *FILTER_ALIASES):
        raise AnalysisError(f"their buy must be one of {', '.join(FULL_BUY_TYPES)}, not {f.their_buy!r}")
    if f.score not in H.SCORE_SITUATIONS:
        raise AnalysisError(f"score must be one of {', '.join(H.SCORE_SITUATIONS)}, not {f.score!r}")
    matches = a.matches(q)
    if f.date_from:
        matches = matches.filter(pl.col("played_at").dt.date() >= f.date_from)
    if f.date_to:
        matches = matches.filter(pl.col("played_at").dt.date() <= f.date_to)
    ids = matches["match_id"].to_list()
    if not ids:
        raise AnalysisError("no stored matches fit these dates")
    view = MyTeamView(app)
    sid = None
    if f.player:
        sid, name = a.resolve_player(f.player)
        marks = ", ".join("?" for _ in ids)
        with catalog.read(app.layout, app.timeout) as con:
            rows = con.execute(
                f"SELECT match_id, team_key FROM match_players WHERE steamid = ? AND match_id IN ({marks})",  # noqa: S608
                [sid, *ids],
            ).fetchall()
        if not rows:
            raise AnalysisError(f"{name} played in none of these matches")
        pairs = pl.DataFrame(rows, schema={"match_id": pl.String, "team_key": pl.String}, orient="row")
        mine = False
    else:
        name, pairs = resolve_team(a, f.team, ids)
        mine = view.is_my_team(f.team)
    used = matches.filter(pl.col("match_id").is_in(pairs["match_id"].unique().to_list()))
    notes = _benchmark_gate(app, used["match_id"].to_list(), mine, sid, name)
    fr = load_frames(app.layout, used, ("kills", "bomb"), app.timeout)

    pr = _i64(fr.player_rounds).join(pairs, on=["match_id", "team_key"])
    own = pr.filter(pl.col("steamid") == sid) if sid is not None else pr
    tr = own.select("match_id", "round_num", "team_key", "side").unique()
    buys = _i64(a.buy_rounds(fr)).select(*ROUND_KEYS, "team_key", "buy_type", "opp_buy_type")
    tr = a.apply(tr.join(buys, on=[*ROUND_KEYS, "team_key"], how="left"), q)
    if f.their_buy:
        tr = tr.filter(pl.col("opp_buy_type").is_in(list(FILTER_ALIASES.get(f.their_buy, (f.their_buy,)))))
    rd = _i64(fr.rounds).select(
        *ROUND_KEYS,
        "start_tick",
        "freeze_end_tick",
        "end_tick",
        "demo_round",
        "winner_team_key",
        "score_a_before",
        "score_b_before",
    )
    m = used.select("match_id", "played_at", "team_a_name", "team_b_name", "tick_rate")
    tr = tr.join(rd, on=ROUND_KEYS).join(m, on="match_id")
    a_side = pl.col("team_key") == "A"
    tr = tr.with_columns(
        us=pl.when(a_side).then("score_a_before").otherwise("score_b_before").fill_null(0),
        them=pl.when(a_side).then("score_b_before").otherwise("score_a_before").fill_null(0),
        won=pl.col("winner_team_key") == pl.col("team_key"),
        our_name=pl.when(a_side).then("team_a_name").otherwise("team_b_name"),
        opponent=pl.when(a_side).then("team_b_name").otherwise("team_a_name"),
    )
    rules = {
        r["match_id"]: (r["max_rounds"], r["ot_max_rounds"])
        for r in _rules(app, used["match_id"].to_list(), a).to_dicts()
    }
    flags = [
        match_point_flags(int(us), int(them), *rules.get(mid, (24, 6)))
        for mid, us, them in tr.select("match_id", "us", "them").iter_rows()
    ]
    tr = tr.with_columns(
        mp_ours=pl.Series([x[0] for x in flags], dtype=pl.Boolean),
        mp_theirs=pl.Series([x[1] for x in flags], dtype=pl.Boolean),
    )
    tr = H.score_filter(tr, f.score)
    if f.opponent:
        if view.is_my_team(f.opponent):
            ours = view.pairs(used).rename({"team_key": "opp_key"})
            tr = tr.join(ours, on="match_id").filter(pl.col("opp_key") != pl.col("team_key")).drop("opp_key")
        else:
            tr = tr.filter(pl.col("opponent").str.to_lowercase().str.contains(f.opponent.lower(), literal=True))
    if f.lineup:
        need = [a.resolve_player(p)[0] for p in f.lineup]
        lr = R.lineups(_i64(fr.player_rounds), pairs)
        tr = tr.join(_i64(R.rounds_with(lr, need)), on=ROUND_KEYS)
    if tr.height == 0:
        raise AnalysisError(f"{name} has no rounds on {f.map_name} that fit these filters")
    tr = tr.sort(["played_at", "match_id", "round_num"], descending=[True, False, False])
    with catalog.read(app.layout, app.timeout) as con:
        marks = ", ".join("?" for _ in used["match_id"].to_list())
        names = dict(
            con.execute(
                f"SELECT steamid, name FROM match_players WHERE match_id IN ({marks})",  # noqa: S608
                used["match_id"].to_list(),
            ).fetchall()
        )
    if not mine and sid is None:
        notes.append(
            "this team is matched by the name shown in each demo; only your own team is recognised by its players"
        )
    return Selection(name, sid, mine, tr, fr, {int(k): v for k, v in names.items()}, notes)


def _sample(a: Analysis, sel: Selection, points: int | None = None) -> dict[str, Any]:
    n = sel.rounds.height
    out = {
        "rounds": n,
        "matches": sel.rounds["match_id"].n_unique(),
        "confidence": a.cfg.confidence.rounds.level(n),
    }
    if points is not None:
        out["points"] = points
        out["points_confidence"] = a.cfg.confidence.events.level(points)
    return out


def _match_list(sel: Selection) -> list[dict[str, Any]]:
    g = (
        sel.rounds.group_by("match_id", maintain_order=True)
        .agg(pl.first("played_at"), pl.first("our_name"), pl.first("opponent"), rounds=pl.len())
        .to_dicts()
    )
    return [
        {
            "match_id": r["match_id"],
            "played_at": r["played_at"].isoformat(sep=" ", timespec="minutes") if r["played_at"] else None,
            "teams": f"{r['our_name']} vs {r['opponent']}",
            "rounds": r["rounds"],
        }
        for r in g
    ]


def _tick_paths(app: App, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            f"SELECT match_id, path FROM match_artifacts WHERE table_name = 'ticks' AND match_id IN ({marks})",  # noqa: S608
            ids,
        ).fetchall()
    return {m: (app.layout.root / p).as_posix().replace("'", "''") for m, p in rows}


def _read_ticks(path: str, rounds: list[int], every: int, cols: str) -> pl.DataFrame:
    rn = ", ".join(str(int(r)) for r in rounds)
    return _i64(
        parquet.query(
            f"SELECT {cols} FROM read_parquet('{path}') "  # noqa: S608 (fixed fragments and integers only)
            f"WHERE round_num IN ({rn}) AND tick % {int(every)} = 0"
        )
    )


def heatmap(app: App, f: MapFilters, kind: str) -> dict[str, Any]:
    """Heatmap cells for one team or player: kills, deaths, positions or holding, on one map."""
    from stratmax.services.review import map_info

    if kind not in H.KINDS:
        raise AnalysisError(f"kind must be one of {', '.join(H.KINDS)}, not {kind!r}")
    a = Analysis(app)
    cfg = a.cfg.review
    sel = select_rounds(app, f)
    mi = map_info(f.map_name)
    radar = (mi["pos_x"], mi["pos_y"], mi["scale"], mi["lower_below"])
    tr = sel.rounds
    keys = tr.select(*ROUND_KEYS, "team_key", "side", "freeze_end_tick", "end_tick", "tick_rate")
    points: list[list[Any]] = []
    notes = list(sel.notes)
    if kind in ("kills", "deaths"):
        k = _i64(sel.fr.tables.get("kills", pl.DataFrame()))
        if k.height and "server_slay" in k.columns:
            k = k.filter(~pl.col("server_slay").fill_null(False))
        who = "attacker" if kind == "kills" else "victim"
        if k.height:
            sides = {"terrorist": "T", "counter-terrorist": "CT", "T": "T", "CT": "CT"}
            k = k.with_columns(
                pl.col(c).replace_strict(sides, default=None) for c in ("attacker_side", "victim_side")
            ).join(keys, on=ROUND_KEYS)
            if sel.steamid is not None:
                k = k.filter(pl.col(f"{who}_steamid") == sel.steamid)
            else:
                k = k.filter(pl.col(f"{who}_side") == pl.col("side"))
            k = k.filter(pl.col("tick") <= pl.col("end_tick"))  # like the stats: nothing after the round ended
            if kind == "kills":
                k = k.filter(pl.col("attacker_side") != pl.col("victim_side"))  # no team kills
            k = H.to_radar(k.filter(pl.col(f"{who}_x").is_not_null()), *radar, prefix=f"{who}_")
            k = k.with_columns(s=((pl.col("tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate")).round(1))
            for r in k.sort("match_id", "round_num", "tick").to_dicts():
                points.append(
                    [
                        round(r["px"], 1),
                        round(r["py"], 1),
                        r["level"],
                        r["match_id"],
                        int(r["round_num"]),
                        int(r["tick"]),
                        r["s"],
                        r["attacker_name"],
                        r["victim_name"],
                        r["weapon"],
                    ]
                )
            cells = H.bin_cells(k, cfg.heatmap_cell_px)
        else:
            cells = H.bin_cells(pl.DataFrame(), cfg.heatmap_cell_px)
        unit = "kills" if kind == "kills" else "deaths"
        notes.append(
            "kills and deaths after the round ended are left out, as in the stats"
            + ("; team kills are not counted as kills" if kind == "kills" else "")
        )
        n_points = len(points)
    else:
        pr = _i64(sel.fr.player_rounds).join(keys.select(*ROUND_KEYS, "team_key"), on=[*ROUND_KEYS, "team_key"])
        if sel.steamid is not None:
            pr = pr.filter(pl.col("steamid") == sel.steamid)
        members = pr.select(*ROUND_KEYS, "steamid")
        parts = []
        for mid, path in _tick_paths(app, tr["match_id"].unique().to_list()).items():
            rows = keys.filter(pl.col("match_id") == mid)
            every = max(1, round(float(rows["tick_rate"][0]) * cfg.heatmap_every_s))
            t = _read_ticks(
                path,
                rows["round_num"].to_list(),
                every,
                "tick, steamid, X, Y, Z, velocity_X, velocity_Y, is_alive, round_num",
            )
            t = t.filter(pl.col("is_alive")).with_columns(match_id=pl.lit(mid))
            parts.append(
                t.join(members, on=[*ROUND_KEYS, "steamid"]).join(tr.select(*ROUND_KEYS, "end_tick"), on=ROUND_KEYS)
            )
        s = pl.concat(parts, how="diagonal_relaxed") if parts else pl.DataFrame()
        if s.height:
            s = s.join(keys.select(*ROUND_KEYS, "freeze_end_tick", "tick_rate"), on=ROUND_KEYS)
            secs = (pl.col("tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate")
            s = s.filter((pl.col("tick") >= pl.col("freeze_end_tick")) & (pl.col("tick") <= pl.col("end_tick")))
            if f.from_s is not None:
                s = s.filter(secs >= f.from_s)
            if f.to_s is not None:
                s = s.filter(secs <= f.to_s)
            if kind == "holding":
                s = H.holding(s, cfg.hold_speed)
            s = H.to_radar(s.filter(pl.col("X").is_not_null()), *radar)
        cells = H.bin_cells(s, cfg.heatmap_cell_px, weight=cfg.heatmap_every_s)
        unit = "seconds"
        n_points = s.height
        if f.from_s is not None or f.to_s is not None:
            notes.append(
                f"only {f.from_s if f.from_s is not None else 0:g} to "
                f"{'the end' if f.to_s is None else f'{f.to_s:g} s'} after freeze end"
            )
        if kind == "holding":
            notes.append(f"holding = moving slower than {cfg.hold_speed:g} u/s (config/analysis.yaml review:)")
    n = tr.height
    return {
        "map": f.map_name,
        "kind": kind,
        "kind_means": H.KINDS[kind],
        "who": {"name": sel.name, "player": sel.steamid is not None, "my_team": sel.is_my_team},
        "filters": f.described(),
        "sample": _sample(a, sel, n_points),
        "unit": unit,
        "cell_px": cfg.heatmap_cell_px,
        "cell_units": round(cfg.heatmap_cell_px * mi["scale"]),
        "cells": cells,
        "peak": H.peak(cells),
        "peak_per_round": round(H.peak(cells) / n, 3) if n else None,
        # px, py, level, match, round, tick, seconds after freeze end, attacker, victim, weapon
        "points": points,
        "matches": _match_list(sel),
        "notes": notes,
    }


def overlay(app: App, f: MapFilters, align: str = "freeze_end", max_rounds: int | None = None) -> dict[str, Any]:
    """Many rounds of one team (or a player's team) at the same time-in-round, both teams' positions per round."""
    if align not in H.ALIGNS:
        raise AnalysisError(f"align must be one of {', '.join(H.ALIGNS)}, not {align!r}")
    a = Analysis(app)
    cfg = a.cfg.review
    sel = select_rounds(app, f)
    bomb = _i64(sel.fr.tables.get("bomb", pl.DataFrame()))
    plants = (
        bomb.filter(pl.col("event") == "finish_plant")
        if bomb.height
        else pl.DataFrame(schema={"match_id": pl.String, "round_num": pl.Int64, "tick": pl.Int64})
    )
    fitting = sel.rounds.height
    aligned = H.align_ticks(sel.rounds, plants, align)
    if aligned.height == 0:
        raise AnalysisError(f"none of the {fitting} fitting rounds had a bomb plant")
    cap = max(1, min(int(max_rounds or cfg.overlay_max_rounds), cfg.overlay_max_rounds))
    drawn = aligned.head(cap)
    pr = _i64(sel.fr.player_rounds).select(*ROUND_KEYS, "steamid", "team_key", "side")
    kills = _i64(sel.fr.tables.get("kills", pl.DataFrame()))
    out_rounds: list[dict[str, Any]] = []
    paths = _tick_paths(app, drawn["match_id"].unique().to_list())
    for (mid,), rows in drawn.group_by(["match_id"], maintain_order=True):
        path = paths.get(mid)
        if not path:
            continue
        rate = float(rows["tick_rate"][0])
        every = max(1, round(rate * cfg.overlay_every_s))
        ticks = _read_ticks(path, rows["round_num"].to_list(), every, "tick, steamid, X, Y, Z, is_alive, round_num")
        for r in rows.to_dicts():
            rn = int(r["round_num"])
            players = pr.filter((pl.col("match_id") == mid) & (pl.col("round_num") == rn))
            tk = H.tracks(
                ticks.filter(pl.col("round_num") == rn),
                int(r["zero_tick"]),
                int(r["freeze_end_tick"]),
                int(r["end_tick"]),
                rate,
                players["steamid"].to_list(),
            )
            team_of = {int(s): t for s, t in players.select("steamid", "team_key").iter_rows()}
            rk = (
                kills.filter((pl.col("match_id") == mid) & (pl.col("round_num") == rn))
                if kills.height
                else pl.DataFrame()
            )
            if rk.height and "server_slay" in rk.columns:
                rk = rk.filter(~pl.col("server_slay").fill_null(False))
            plant = plants.filter((pl.col("match_id") == mid) & (pl.col("round_num") == rn)).sort("tick").head(1)
            out_rounds.append(
                {
                    "key": f"{mid}:{rn}",
                    "match_id": mid,
                    "round": rn,
                    "cs2_round": r["demo_round"],
                    "played_at": r["played_at"].date().isoformat() if r["played_at"] else None,
                    "teams": f"{r['our_name']} vs {r['opponent']}",
                    "score": [int(r["us"]), int(r["them"])],
                    "side": r["side"],
                    "buy": r["buy_type"],
                    "their_buy": r["opp_buy_type"],
                    "won": bool(r["won"]),
                    "tick_rate": rate,
                    "zero_tick": int(r["zero_tick"]),
                    "freeze_end_s": round((int(r["freeze_end_tick"]) - int(r["zero_tick"])) / rate, 2),
                    "t": tk["t"],
                    "players": {
                        s: {
                            "name": sel.names.get(int(s), s),
                            "ours": team_of.get(int(s)) == r["team_key"],
                            "focus": sel.steamid is not None and int(s) == sel.steamid,
                            "track": track,
                        }
                        for s, track in tk["players"].items()
                    },
                    "kills": [
                        {
                            "t": round((int(k["tick"]) - int(r["zero_tick"])) / rate, 2),
                            "x": round(k["victim_x"]),
                            "y": round(k["victim_y"]),
                            "z": round(k["victim_z"] or 0),
                            "victim": k["victim_name"],
                            "attacker": k["attacker_name"],
                            "victim_ours": team_of.get(int(k["victim_steamid"] or 0)) == r["team_key"],
                        }
                        for k in (rk.sort("tick").to_dicts() if rk.height else [])
                        if k["victim_x"] is not None
                    ],
                    "plant": (
                        {
                            "t": round((int(plant["tick"][0]) - int(r["zero_tick"])) / rate, 2),
                            "x": round(plant["x"][0]),
                            "y": round(plant["y"][0]),
                            "z": round(plant["z"][0] or 0),
                            "site": plant["bombsite"][0],
                        }
                        if plant.height and "x" in plant.columns and plant["x"][0] is not None
                        else None
                    ),
                }
            )
    ts = [x for r in out_rounds for x in (r["t"][:1] + r["t"][-1:])]
    notes = list(sel.notes)
    if aligned.height > len(out_rounds):
        notes.append(
            f"{len(out_rounds)} of {aligned.height} fitting rounds drawn (newest matches first, at most {cap}); "
            "narrow the filters to see the others"
        )
    if align == "plant" and aligned.height < fitting:
        notes.append(f"{fitting - aligned.height} fitting rounds had no bomb plant and are left out")
    sample = _sample(a, replace(sel, rounds=drawn))
    sample["fitting_rounds"] = fitting
    sample["with_plant"] = aligned.height if align == "plant" else None
    return {
        "map": f.map_name,
        "align": align,
        "align_means": H.ALIGNS[align],
        "who": {"name": sel.name, "player": sel.steamid is not None, "my_team": sel.is_my_team},
        "filters": f.described(),
        "sample": sample,
        "range": [min(ts), max(ts)] if ts else [0, 0],
        "every_s": cfg.overlay_every_s,
        "rounds": out_rounds,
        "won": sum(1 for r in out_rounds if r["won"]),
        "notes": notes,
    }


def options(app: App, map_name: str | None = None) -> dict[str, Any]:
    """What the page's filters can be set to: maps, teams and players on the map, scopes, match types, buys."""
    from stratmax.benchmarks.presets import load_presets
    from stratmax.services.myteam import MyTeamView

    with catalog.read(app.layout, app.timeout) as con:
        maps = con.execute("SELECT map_name, count(*) FROM matches GROUP BY 1 ORDER BY 2 DESC, 1").fetchall()
        mt = [r[0] for r in con.execute("SELECT DISTINCT match_type FROM matches ORDER BY 1").fetchall() if r[0]]
        teams: list[str] = []
        players: list[str] = []
        if map_name:
            mp = norm_map(map_name)
            teams = [
                r[0]
                for r in con.execute(
                    "SELECT DISTINCT t.team_name FROM match_teams t JOIN matches m USING (match_id) "
                    "WHERE m.map_name = ? AND t.team_name IS NOT NULL ORDER BY 1",
                    [mp],
                ).fetchall()
            ]
            players = [
                r[0]
                for r in con.execute(
                    "SELECT DISTINCT p.name FROM match_players p JOIN matches m USING (match_id) "
                    "WHERE m.map_name = ? AND p.name IS NOT NULL ORDER BY lower(p.name)",
                    [mp],
                ).fetchall()
            ]
    try:
        mine = MyTeamView(app).config.team.name
    except AnalysisError:
        mine = None
    from stratmax.services.mistakes import DETECTORS

    presets = sorted(load_presets(app.settings.config_dir))
    return {
        "maps": [{"map": m, "matches": n} for m, n in maps],
        "my_team": mine,
        "teams": teams,
        "players": players,
        "scopes": ["default", "all", "my_team", "opponent", "prospect", "trial", *[f"benchmark:{p}" for p in presets]],
        "match_types": mt,
        "buys": [*FULL_BUY_TYPES, *FILTER_ALIASES],
        "scores": H.SCORE_SITUATIONS,
        "kinds": H.KINDS,
        "aligns": H.ALIGNS,
        "mistake_types": {k: d for k, (d, _f) in DETECTORS.items()},
    }


__all__ = ["MapFilters", "Selection", "heatmap", "options", "overlay", "select_rounds"]
