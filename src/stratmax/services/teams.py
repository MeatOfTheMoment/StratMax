"""Team views for Phase 2: a team is recognised by its name in each match (match_teams.team_name).

Phase 3 replaces this with real team identities and roster history (my team config, stand-ins, renamed teams);
until then results say so. Full team habits (setups, site splits, executes) also come in Phase 3.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from stratmax.analytics import stats, timings
from stratmax.queries.load import grenade_throws, load_frames
from stratmax.services.analysis import (
    STAT_TABLES,
    Analysis,
    AnalysisError,
    Query,
    _named,
    _positions,
    _round,
    _zone_notes,
)
from stratmax.services.core import App
from stratmax.storage import catalog

NAME_NOTE = (
    "this team is matched by the team name shown in each demo; only your own team is recognised by its players "
    "(config/my_team.yaml). Team habits (setups, site splits, executes) come in Phase 3c"
)
LINEUPS = ("current", "all")


def resolve_team(a: Analysis, ref: str, match_ids: list[str]) -> tuple[str, pl.DataFrame]:
    """The team name and its (match_id, team_key) pairs among `match_ids`.

    My own team ("my team", "us", its name or aliases) is recognised by its roster players (D-052); any other team
    by the name shown in the demo (D-045)."""
    from stratmax.services.myteam import MyTeamView

    ref = ref.strip()
    if not match_ids:
        raise AnalysisError("no stored matches fit these filters")
    v = MyTeamView(a.app)
    if v.is_my_team(ref):
        matches = pl.DataFrame({"match_id": match_ids})
        pairs = v.pairs(matches)
        if pairs.height == 0:
            raise AnalysisError(f"none of these matches was recognised as {v.config.team.name} by its players")
        return v.config.team.name, pairs
    marks = ", ".join("?" for _ in match_ids)
    with catalog.read(a.app.layout, a.app.timeout) as con:
        rows = con.execute(
            f"SELECT match_id, team_key, team_name FROM match_teams WHERE match_id IN ({marks}) "  # noqa: S608
            "AND team_name IS NOT NULL",
            match_ids,
        ).fetchall()
    exact = [r for r in rows if r[2].lower() == ref.lower()]
    hits = exact or [r for r in rows if ref.lower() in r[2].lower()]
    names = sorted({r[2] for r in hits})
    if not hits:
        known = ", ".join(sorted({r[2] for r in rows})[:12])
        raise AnalysisError(f"no team called {ref!r} in these matches. Teams: {known}")
    if len(names) > 1:
        raise AnalysisError(f"{ref!r} fits several teams: {', '.join(names)}. Use the full name.")
    pairs = pl.DataFrame(
        [(r[0], r[1]) for r in hits], schema={"match_id": pl.String, "team_key": pl.String}, orient="row"
    )
    return names[0], pairs


def _names(a: Analysis, steamids: list[int]) -> dict[int, str]:
    if not steamids:
        return {}
    marks = ", ".join("?" for _ in steamids)
    with catalog.read(a.app.layout, a.app.timeout) as con:
        return {
            int(s): n
            for s, n in con.execute(
                f"SELECT steamid, last_name FROM players WHERE steamid IN ({marks})",  # noqa: S608 (only ? marks)
                steamids,
            ).fetchall()
        }


def _team_frames(a: Analysis, team: str, q: Query, tables: tuple[str, ...]):
    matches = a.team_matches(q, team)
    name, pairs = resolve_team(a, team, matches["match_id"].to_list())
    used = matches.filter(pl.col("match_id").is_in(pairs["match_id"].unique().to_list()))
    fr = load_frames(a.app.layout, used, tables, a.app.timeout)
    return name, pairs, fr


def _lineup_rounds(a: Analysis, fr, pairs: pl.DataFrame, lineup: str) -> tuple[pl.DataFrame | None, str]:
    """For my team: rounds to keep for `lineup` ("current" = only current active players on our side)."""
    from stratmax.roster import recognition as R
    from stratmax.services.myteam import MyTeamView

    if lineup not in LINEUPS:
        raise AnalysisError(f"lineup must be one of {', '.join(LINEUPS)}, not {lineup!r}")
    if lineup == "all":
        return None, "all rounds of the team, whoever played"
    actives = set(MyTeamView(a.app).current_actives())
    lr = R.lineups(fr.player_rounds, pairs)
    keep = lr.filter(pl.col("lineup").list.eval(pl.element().is_in(list(actives))).list.all())
    return keep.select("match_id", "round_num"), "only rounds where everyone on our side is on today's active roster"


def team_body(a: Analysis, f: pl.DataFrame, name: str) -> dict[str, Any]:
    """Round win rates, team totals and per-player headlines from a team's player-round facts."""
    rounds = f.unique(["match_id", "round_num"]).select("match_id", "round_num", "side", "buy_type", "won_round")
    c = a.cfg.confidence.rounds

    def split(col: str) -> dict[str, dict]:
        g = rounds.group_by(col).agg(rounds=pl.len(), won=pl.col("won_round").sum()).sort(col)
        return {
            str(k): {
                "rounds": int(n),
                "won": int(w),
                "win_pct": round(w / n * 100, 1) if n else None,
                "confidence": c.level(int(n)),
            }
            for k, n, w in g.rows()
        }

    per_player = stats.aggregate(f, a.cfg.rating).sort(["rounds", "steamid"], descending=[True, False])
    names = _names(a, per_player["steamid"].to_list())
    players = [
        {
            "steamid": str(r["steamid"]),
            "name": names.get(int(r["steamid"])),
            "rounds": int(r["rounds"]),
            "kd": None if r["kd"] is None else round(r["kd"], 2),
            "adr": round(r["adr"], 1),
            "kast_pct": round(r["kast"], 1),
            "sm_rating": round(r["sm_rating"], 2),
            "opening_attempts": int(r["opening_attempts"]),
            "confidence": c.level(int(r["rounds"])),
        }
        for r in per_player.to_dicts()
    ]
    return {
        "team": {"name": name, "matches": f["match_id"].n_unique()},
        "rounds": {
            "total": rounds.height,
            "won": int(rounds["won_round"].sum()),
            "win_pct": round(float(rounds["won_round"].mean()) * 100, 1) if rounds.height else None,
            "confidence": c.level(rounds.height),
        },
        "by_side": split("side"),
        "by_buy_type": split("buy_type"),
        "team_totals": a.aggregate_team(f),
        "players": players,
    }


def team_profile(app: App, team: str, q: Query | None = None, lineup: str = "current") -> dict[str, Any]:
    from stratmax.services.myteam import MyTeamView

    a = Analysis(app)
    q = q or Query()
    name, pairs, fr = _team_frames(a, team, q, STAT_TABLES)
    f = a.apply(a.facts(fr).join(pairs, on=["match_id", "team_key"]), q)
    mine = MyTeamView(app).is_my_team(team)
    notes = []
    if mine:
        keep, how = _lineup_rounds(a, fr, pairs, lineup)
        if keep is not None:
            f = f.join(keep, on=["match_id", "round_num"])
        notes.append(f"lineup: {how}")
        notes.append(
            "recognised by its players (config/my_team.yaml and the roster), so scrims under other names count too"
        )
    else:
        notes += [NAME_NOTE, *a.scout_notes]
    if f.height == 0:
        raise AnalysisError(
            f"{name} has no rounds that fit these filters"
            + (" (try lineup=all)" if mine and lineup == "current" else "")
        )
    body = team_body(a, f, name)
    used = fr.matches.filter(pl.col("match_id").is_in(f["match_id"].unique().to_list()))
    return a.envelope(q, used, body["rounds"]["total"], body, notes)


def team_timings(app: App, team: str, q: Query) -> dict[str, Any]:
    a = Analysis(app)
    if not q.map_name:
        raise AnalysisError("timings need a map (zones are per map), e.g. map=nuke")
    name, pairs, fr = _team_frames(a, team, q, ("damages", "grenades"))
    pr = a.apply(
        fr.player_rounds.join(pairs, on=["match_id", "team_key"]).join(
            a.buy_types(fr), on=["match_id", "round_num", "team_key"], how="left"
        ),
        q,
    )
    if pr.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    team_rounds = pr.select("match_id", "round_num").unique()
    members = pr.select("match_id", "round_num", "steamid")
    zs, zm = _positions(a, fr, None)
    zs = zs.join(members, on=["match_id", "round_num", "steamid"]) if zs.height else zs
    th = a.cfg.confidence.timings
    # Team arrival: the first team member to reach each zone in a round.
    entries = (
        timings.zone_entries(zs).group_by("match_id", "round_num", "zone").agg(pl.col("seconds").min())
        if zs.height
        else pl.DataFrame()
    )
    reach = timings.summarize(entries, ["zone"], "seconds", th) if entries.height else pl.DataFrame()
    throws = timings.throws_in_play(grenade_throws(fr.tables["grenades"]), fr.rounds, fr.tick_rates, zs)
    throws = throws.join(members, on=["match_id", "round_num", "steamid"])
    util = timings.summarize(throws, ["type"], "seconds", th)
    fc = timings.first_contacts(fr.tables["damages"], fr.player_rounds, fr.rounds, fr.tick_rates).join(
        members, on=["match_id", "round_num", "steamid"]
    )
    team_fc = fc.group_by("match_id", "round_num").agg(first_contact_s=pl.col("first_contact_s").min())
    fcs = timings.summarize(team_fc.with_columns(k=pl.lit("first_contact")), ["k"], "first_contact_s", th)
    first = timings.first_throws(throws, [])
    body = {
        "team": {"name": name},
        "seconds_after_freeze_end": {
            "first_player_reaches_zone": _named([_round(r) for r in reach.to_dicts()], zm),
            "first_throw": [_round(r, 2) for r in timings.summarize_first_throws(first, team_rounds.height, th)],
            "every_throw": [_round(r) for r in util.to_dicts()],
            "team_first_contact": _round(fcs.drop("k").to_dicts()[0]) if fcs.height else None,
        },
        "flash_before_first_contact": timings.flash_before_contact(first, team_fc, [], th),
    }
    used = fr.matches.filter(pl.col("match_id").is_in(team_rounds["match_id"].unique().to_list()))
    notes = ["zone times are when the first team member arrived", timings.THROW_NOTE, *_zone_notes(zm), *a.scout_notes]
    return a.envelope(q, used, team_rounds.height, body, notes, kind="timings")


def timings_of(app: App, who: str, q: Query) -> dict[str, Any]:
    """Timings of a player, or of a team when no player has that name."""
    from stratmax.services.analysis import player_timings

    try:
        return player_timings(app, who, q)
    except AnalysisError as player_error:
        try:
            return team_timings(app, who, q)
        except AnalysisError:
            raise player_error from None


HABIT_TABLES = ("kills", "damages", "grenades", "bomb")


def _i64(df: pl.DataFrame) -> pl.DataFrame:
    return df.with_columns(pl.col("round_num").cast(pl.Int64)) if df.height and "round_num" in df.columns else df


def team_habits(app: App, team: str, q: Query, lineup: str = "current") -> dict[str, Any]:
    """Setups and stacks (CT), site split by buy, execute composition (T) and retake vs save (CT) for one map."""
    from stratmax.analytics import team as T
    from stratmax.analytics.stats import without_server_slays
    from stratmax.services.myteam import MyTeamView

    a = Analysis(app)
    if not q.map_name:
        raise AnalysisError("team habits need a map (zones are per map), e.g. map=nuke")
    name, pairs, fr = _team_frames(a, team, q, HABIT_TABLES)
    mine = MyTeamView(app).is_my_team(team)
    notes = [
        "definitions are provisional (glossary 'team_habits'); every number has its rounds and confidence",
    ]
    buys = _i64(a.buy_types(fr))
    pr = a.apply(
        _i64(fr.player_rounds.join(pairs, on=["match_id", "team_key"])).join(
            buys, on=["match_id", "round_num", "team_key"], how="left"
        ),
        q,
    )
    if mine:
        keep, how = _lineup_rounds(a, fr, pairs, lineup)
        if keep is not None:
            pr = pr.join(_i64(keep), on=["match_id", "round_num"])
        notes.append(f"lineup: {how}")
    else:
        notes += [NAME_NOTE, *a.scout_notes]
    if pr.height == 0:
        raise AnalysisError(
            f"{name} has no rounds that fit these filters"
            + (" (try lineup=all)" if mine and lineup == "current" else "")
        )
    team_rounds = pr.select("match_id", "round_num", "team_key", "side").unique()
    members = pr.select("match_id", "round_num", "steamid", "team_key")
    zs, zmaps = _positions(a, fr, None)
    zm = next(iter(zmaps.values()))
    zs = (
        _i64(zs).drop("team_key", strict=False).join(members, on=["match_id", "round_num", "steamid"])
        if zs.height
        else zs
    )
    area_of, site_of = zm.area_of(), zm.site_of()
    level = lambda kind, n: getattr(a.cfg.confidence, kind).level(n)  # noqa: E731

    snap = T.setup_snapshot(zs, a.cfg.timings.setup_seconds) if zs.height else pl.DataFrame()
    form = T.formations(snap, area_of) if snap.height else pl.DataFrame()
    if form.height:
        size = members.group_by("match_id", "round_num", "team_key").agg(team_size=pl.len())
        form = form.join(size, on=["match_id", "round_num", "team_key"], how="left").with_columns(
            full_team=pl.col("alive_at_setup") >= pl.col("team_size")
        )

    setups = T.summarize_setups(form, level) if form.height else {}
    for side_block in setups.values():
        for row in side_block.get("exact_setups", []):
            row["zones"] = [zm.display_name(z) for z in row["zones"]]
        for row in side_block.get("zones_held", []):
            row["zone"] = zm.display_name(row["zone"])

    bomb = _i64(fr.tables.get("bomb", pl.DataFrame()))
    plants = (
        bomb.filter(pl.col("event") == "finish_plant")
        if bomb.height
        else pl.DataFrame(
            schema={"match_id": pl.String, "round_num": pl.Int64, "tick": pl.Int64, "bombsite": pl.String}
        )
    )
    tick_info = _i64(fr.rounds.select("match_id", "round_num", "freeze_end_tick").join(fr.tick_rates, on="match_id"))
    t_rounds = team_rounds.filter(pl.col("side") == "T")
    t_zs = zs.filter(pl.col("side") == "T") if zs.height else zs
    entries = (
        T.site_entries(t_zs, site_of)
        if t_zs.height and site_of
        else pl.DataFrame(
            schema={
                "match_id": pl.String,
                "round_num": pl.Int64,
                "team_key": pl.String,
                "site": pl.String,
                "seconds": pl.Float64,
                "tick": pl.Int64,
            }
        )
    )
    hits = T.site_hits(t_rounds, plants, _i64(entries), tick_info) if t_rounds.height else pl.DataFrame()
    throws = _i64(timings.throws_in_play(grenade_throws(fr.tables["grenades"]), fr.rounds, fr.tick_rates))
    throws = throws.join(members, on=["match_id", "round_num", "steamid"]) if throws.height else throws
    ex = T.execute_composition(hits, t_zs, throws, site_of) if hits.height else pl.DataFrame()
    ct_rounds = team_rounds.filter(pl.col("side") == "CT")
    pp = (
        T.post_plant(
            ct_rounds,
            plants,
            _i64(fr.player_rounds),
            _i64(without_server_slays(fr.tables["kills"])),
            _i64(fr.tables["damages"]),
            _i64(fr.rounds),
            zs.filter(pl.col("side") == "CT") if zs.height else None,
            site_of,
        )
        if ct_rounds.height
        else pl.DataFrame()
    )
    body = {
        "team": {"name": name},
        "map": zm.map_name,
        "rounds": {"CT": ct_rounds.height, "T": t_rounds.height},
        "setups": setups,
        "site_split_T": T.summarize_site_split(hits, buys, level) if hits.height else None,
        "executes_T": T.summarize_executes(ex, level) if ex.height else {},
        "after_plant_CT": T.summarize_post_plant(pp, level) if pp.height else None,
        "areas": {"source": f"zone file {zm.version or '(none)'}", "areas": sorted(set(area_of.values()))},
    }
    if not area_of:
        notes.append(f"{zm.map_name} has no areas in its zone file yet, so formations and stacks can't be named")
    else:
        notes.append("areas (A, B, mid, ...) come from the zone file and are a draft for the owner to check (D-065)")
    notes.extend(_zone_notes(zmaps))
    used = fr.matches.filter(pl.col("match_id").is_in(team_rounds["match_id"].unique().to_list()))
    return a.envelope(q, used, team_rounds.height, body, notes)
