"""My team (Phase 3a): roster history, which side is us in each match, lineups, lineup comparisons."""

from __future__ import annotations

from datetime import date
from functools import cached_property
from typing import Any

import polars as pl

from stratmax.queries.load import MatchFilter, select_matches
from stratmax.roster import recognition as R
from stratmax.roster import store
from stratmax.services.analysis import Analysis, AnalysisError, Query
from stratmax.services.core import App
from stratmax.settings.team import MyTeam, load_my_team
from stratmax.storage import catalog

MY_TEAM_WORDS = {"my team", "us", "we", "our team", "ours", "my_team"}


class MyTeamView:
    def __init__(self, app: App):
        self.app = app

    @cached_property
    def config(self) -> MyTeam:
        mt = load_my_team(self.app.settings.config_dir)
        if mt is None:
            raise AnalysisError("config/my_team.yaml is missing: StratMax does not know your team yet")
        return mt

    def entries(self) -> pl.DataFrame:
        store.ensure_seeded(self.app.layout, self.config, self.app.timeout)
        return store.entries(self.app.layout, self.app.timeout)

    def is_my_team(self, ref: str) -> bool:
        r = ref.strip().lower()
        return r in MY_TEAM_WORDS or r in {n.lower() for n in self.config.team.names()}

    def recognise(self, matches: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
        ids = matches["match_id"].to_list()
        if not ids:
            empty_m = pl.DataFrame(schema={"match_id": pl.String, "my_team_key": pl.String})
            return empty_m, pl.DataFrame(schema={"match_id": pl.String, "steamid": pl.UInt64})
        marks = ", ".join("?" for _ in ids)
        with catalog.read(self.app.layout, self.app.timeout) as con:
            mp = con.execute(
                f"SELECT match_id, steamid, team_key, name FROM match_players "  # noqa: S608
                f"WHERE match_id IN ({marks})",
                ids,
            ).fetchall()
            dates = con.execute(
                f"SELECT match_id, played_at FROM matches WHERE match_id IN ({marks})",  # noqa: S608
                ids,
            ).fetchall()
        mp_df = pl.DataFrame(
            mp,
            schema={"match_id": pl.String, "steamid": pl.UInt64, "team_key": pl.String, "name": pl.String},
            orient="row",
        )
        d_df = pl.DataFrame(dates, schema={"match_id": pl.String, "played_at": pl.Datetime}, orient="row")
        return R.recognise(mp_df, d_df, self.entries(), self.config.recognition.min_roster_players)

    def pairs(self, matches: pl.DataFrame) -> pl.DataFrame:
        rec, _ = self.recognise(matches)
        return rec.filter(pl.col("my_team_key").is_not_null()).select(
            "match_id", pl.col("my_team_key").alias("team_key")
        )

    def current_actives(self) -> list[int]:
        st = R.status_at(self.entries(), date.today())
        return st.filter(pl.col("status") == "active")["steamid"].to_list()


def get_roster(app: App, when: date | None = None) -> dict[str, Any]:
    v = MyTeamView(app)
    when = when or date.today()
    ent = v.entries()
    st = R.status_at(ent, when)
    t = v.config.team
    return {
        "team": {
            "name": t.name,
            "aliases": t.aliases,
            "region": t.region,
            "current_division": t.current_division,
            "target_division": t.target_division,
            "map_pool": t.map_pool,
            "faceit_team_id": t.faceit_team_id,
        },
        "date": when.isoformat(),
        "roster": [
            {
                "steamid": str(r["steamid"]),
                "name": r["name"],
                "status": r["status"],
                "role": r["role"],
                "since": r["start_date"].isoformat() if r["start_date"] else None,
                "until": r["end_date"].isoformat() if r["end_date"] else None,
            }
            for r in st.sort("status", "name").to_dicts()
        ],
        "history": [
            {
                "entry_id": r["entry_id"],
                "steamid": str(r["steamid"]),
                "name": r["name"],
                "status": r["status"],
                "role": r["role"],
                "start": r["start_date"].isoformat() if r["start_date"] else None,
                "end": r["end_date"].isoformat() if r["end_date"] else None,
                "note": r["note"],
                "source": r["source"],
            }
            for r in ent.to_dicts()
        ],
        "notes": [
            "the roster history lives in StratMax's database; my_team.yaml only filled it the first time",
            f"a side counts as {t.name} when at least {v.config.recognition.min_roster_players} of its players "
            "were on the roster (active, stand-in, benched or trial) at the match date",
        ],
    }


def set_roster_entry(
    app: App,
    player: str,
    status: str,
    role: str | None = None,
    start: date | None = None,
    end: date | None = None,
    note: str | None = None,
    source: str = "cli",
    display_name: str | None = None,
) -> dict[str, Any]:
    """display_name: the name to show for a Steam id not seen in any demo yet (the demo name wins later)."""
    v = MyTeamView(app)
    v.entries()  # make sure the seed is in first
    ref = player.strip()
    try:
        sid, name = Analysis(app).resolve_player(ref)
    except AnalysisError:
        if not ref.isdigit():
            raise
        if not (len(ref) == 17 and ref.startswith("7656")):
            raise AnalysisError(f"{ref!r} is no Steam id (17 digits, 7656...) and no name seen in a demo") from None
        sid, name = int(ref), (display_name or "").strip()[:40] or None  # not seen in any demo yet
    res = store.set_entry(app.layout, app.timeout, sid, name, status, role, start, end, note, source)
    from stratmax.services.core import tag_own_matches

    tag_own_matches(app)  # the my_team tags follow the roster (D-092)
    return {
        "player": {"steamid": str(sid), "name": name},
        "status": status,
        "role": role,
        **res,
        "roster_now": get_roster(app)["roster"],
    }


def my_matches(app: App, q: Query | None = None) -> dict[str, Any]:
    """Every stored match with which side is us, the opponent and any stand-ins."""
    v = MyTeamView(app)
    a = Analysis(app)
    q = q or Query()
    mf = a.match_filter(q) if (q.map_name or q.match_type or q.match) else MatchFilter(scope=q.scope)
    matches = select_matches(app.layout, mf, app.timeout)
    rec, _players = v.recognise(matches)
    rows = []
    for m in matches.join(rec, on="match_id", how="left").sort("played_at", descending=True).to_dicts():
        mine = m["my_team_key"]
        if mine is None:
            continue
        opp = "B" if mine == "A" else "A"
        names = {"A": m["team_a_name"], "B": m["team_b_name"]}
        score = {"A": m["score_a"], "B": m["score_b"]}
        rows.append(
            {
                "match_id": m["match_id"],
                "map": m["map_name"],
                "match_type": m["match_type"],
                "played_at": m["played_at"].isoformat(sep=" ", timespec="minutes") if m["played_at"] else None,
                "our_name_in_demo": names[mine],
                "opponent": names[opp],
                "score": f"{score[mine]}-{score[opp]}",
                "won": score[mine] > score[opp],
                "roster_players": m["roster_players"],
                "stand_ins": m["stand_ins"] or [],
            }
        )
    not_ours = matches.height - len(rows)
    return {
        "team": v.config.team.name,
        "matches": rows,
        "other_stored_matches": not_ours,
        "notes": [
            f"{len(rows)} of {matches.height} stored matches were recognised as {v.config.team.name} by their players"
        ],
    }


def compare_lineups(
    app: App, lineup_a: list[str], lineup_b: list[str], q: Query | None = None, exclude_b_from_a: bool = True
) -> dict[str, Any]:
    """My team's results in rounds where every player of lineup A played vs rounds with every player of lineup B.

    Typical use: "our Nuke CT side with X vs with Y": lineup_a=[X], lineup_b=[Y]. With exclude_b_from_a, rounds that
    contain both are left out of both sides, so the two groups do not overlap.
    """
    from stratmax.services.teams import team_body

    a = Analysis(app)
    v = MyTeamView(app)
    q = q or Query()
    resolve = a.resolve_player
    ids_a = [resolve(p)[0] for p in lineup_a]
    ids_b = [resolve(p)[0] for p in lineup_b]
    if not ids_a or not ids_b:
        raise AnalysisError("give at least one player for each lineup")
    matches = a.matches(q)
    pairs = v.pairs(matches)
    if pairs.height == 0:
        raise AnalysisError(f"no stored match was recognised as {v.config.team.name} for these filters")
    from stratmax.queries.load import load_frames
    from stratmax.services.analysis import STAT_TABLES

    used = matches.filter(pl.col("match_id").is_in(pairs["match_id"].unique().to_list()))
    fr = load_frames(app.layout, used, STAT_TABLES, app.timeout)
    lr = R.lineups(fr.player_rounds, pairs)
    ra = R.rounds_with(lr, ids_a, ids_b if exclude_b_from_a else None)
    rb = R.rounds_with(lr, ids_b, ids_a if exclude_b_from_a else None)
    facts = a.apply(a.facts(fr).join(pairs, on=["match_id", "team_key"]), q)
    out = {}
    for label, rounds, names in (("a", ra, lineup_a), ("b", rb, lineup_b)):
        f = facts.join(rounds, on=["match_id", "round_num"])
        out[label] = {"with": names, "rounds": f.select("match_id", "round_num").n_unique()}
        if f.height:
            out[label]["results"] = team_body(a, f, v.config.team.name)
        else:
            other = lineup_b if label == "a" else lineup_a
            out[label]["note"] = f"no rounds in these matches where {', '.join(names)} played" + (
                f" without {', '.join(other)}" if exclude_b_from_a else ""
            )
    return {
        "team": v.config.team.name,
        "filters": q.as_dict(),
        "lineup_a": out["a"],
        "lineup_b": out["b"],
        "notes": [
            "rounds where both lineups' players played are left out of both groups"
            if exclude_b_from_a
            else "the two groups can share rounds",
            "compare only where both sides have at least 'low' confidence",
        ],
    }


__all__ = ["MyTeamView", "compare_lineups", "get_roster", "my_matches", "set_roster_entry"]
