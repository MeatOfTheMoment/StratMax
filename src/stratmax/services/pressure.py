"""Pressure report service (Phase 3b, D-058): one player, or every current roster player of my team."""

from __future__ import annotations

from typing import Any

import polars as pl

from stratmax.analytics import pressure as P
from stratmax.analytics import timings
from stratmax.analytics.stats import without_server_slays
from stratmax.queries.load import Frames, grenade_throws
from stratmax.services.analysis import STAT_TABLES, Analysis, AnalysisError, Query, _positions
from stratmax.services.core import App
from stratmax.services.myteam import MyTeamView
from stratmax.services.notes import WORDING, mental_notes
from stratmax.storage import catalog

READING = (
    "observed behaviour with sample sizes, compared with the same player's other rounds; contributing factors at "
    "most, never proven causes"
)


def _rules(app: App, match_ids: list[str], a: Analysis) -> pl.DataFrame:
    pc = a.cfg.pressure
    found: dict[str, dict[str, int]] = {m: {} for m in match_ids}
    if match_ids:
        marks = ", ".join("?" for _ in match_ids)
        with catalog.read(app.layout, app.timeout) as con:
            rows = con.execute(
                f"SELECT match_id, name, value FROM match_convars WHERE match_id IN ({marks}) "  # noqa: S608
                "AND name IN ('mp_maxrounds', 'mp_overtime_maxrounds')",
                match_ids,
            ).fetchall()
        for mid, name, value in rows:
            try:
                found[mid][name] = int(float(value))
            except TypeError, ValueError:
                continue
    return pl.DataFrame(
        {
            "match_id": match_ids,
            "max_rounds": [found[m].get("mp_maxrounds", pc.default_max_rounds) for m in match_ids],
            "ot_max_rounds": [found[m].get("mp_overtime_maxrounds", pc.default_ot_max_rounds) for m in match_ids],
        },
        schema={"match_id": pl.String, "max_rounds": pl.Int64, "ot_max_rounds": pl.Int64},
    )


class _Shared:
    """Frames and per-round tables computed once for every player in a report."""

    def __init__(self, app: App, q: Query):
        self.a = Analysis(app)
        self.app = app
        self.q = q
        self.fr: Frames = self.a.context(q, STAT_TABLES)
        self.facts = self.a.facts(self.fr)
        from stratmax.analytics.decisions import failed_buys
        from stratmax.services.economy import economy_context

        rules = _rules(app, self.fr.matches["match_id"].to_list(), self.a)
        econ = economy_context(self.a, self.fr)
        ctx = P.team_round_context(self.fr.rounds, failed_buys(econ["er"], econ["sim"]), rules)
        self.flags = P.situation_flags(self.facts, ctx)
        self.fc = timings.first_contacts(
            self.fr.tables["damages"], self.fr.player_rounds, self.fr.rounds, self.fr.tick_rates
        ).select("match_id", pl.col("round_num").cast(pl.Int32), pl.col("steamid").cast(pl.UInt64), "first_contact_s")
        th = grenade_throws(self.fr.tables["grenades"])
        self.util = (
            th.group_by(
                "match_id", pl.col("round_num").cast(pl.Int32), steamid=pl.col("thrower_steamid").cast(pl.UInt64)
            ).agg(utility_thrown=pl.len())
            if th.height
            else pl.DataFrame(
                schema={"match_id": pl.String, "round_num": pl.Int32, "steamid": pl.UInt64, "utility_thrown": pl.Int64}
            )
        )
        self.duels = P.duels_around_teammate_death(
            without_server_slays(self.fr.tables["kills"]), self.fr.player_rounds
        ).with_columns(pl.col("round_num").cast(pl.Int32))

    def level(self, kind: str, n: int) -> str:
        return getattr(self.a.cfg.confidence, kind).level(n)

    def setup(self, sid: int) -> pl.DataFrame:
        """Per round: whether the player stood in their usual setup zone (most common per side) at setup time."""
        zs, _zm = _positions(self.a, self.fr, sid)
        schema = {"match_id": pl.String, "round_num": pl.Int32, "steamid": pl.UInt64, "in_usual_setup": pl.Boolean}
        if zs.height == 0:
            return pl.DataFrame(schema=schema)
        at = (
            zs.filter((pl.col("seconds") >= self.a.cfg.timings.setup_seconds) & pl.col("zone").is_not_null())
            .sort("tick")
            .group_by("match_id", "round_num", "steamid", maintain_order=True)
            .first()
        )
        if at.height == 0:
            return pl.DataFrame(schema=schema)
        usual = (
            at.group_by("side", "zone")
            .agg(n=pl.len())
            .sort("n", "zone", descending=[True, False])
            .group_by("side")
            .first()
        )
        return at.join(usual.select("side", usual_zone=pl.col("zone")), on="side", how="left").select(
            "match_id",
            pl.col("round_num").cast(pl.Int32),
            pl.col("steamid").cast(pl.UInt64),
            in_usual_setup=pl.col("zone") == pl.col("usual_zone"),
        )

    def player_rows(self, sid: int) -> pl.DataFrame:
        keys = ["match_id", "round_num", "steamid"]
        f = self.a.apply(self.flags.filter(pl.col("steamid") == sid), self.q)
        f = (
            f.join(self.fc, on=keys, how="left")
            .join(self.util, on=keys, how="left")
            .join(self.setup(sid), on=keys, how="left")
        )
        return f.with_columns(pl.col("utility_thrown").fill_null(0))


def _player_report(sh: _Shared, sid: int, name: str, compact: bool = False) -> dict[str, Any]:
    f = sh.player_rows(sid)
    if f.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    th = sh.a.cfg.pressure.observe_differences
    situations: dict[str, Any] = {}
    obs: list[str] = []
    for s in P.ROUND_SITUATIONS:
        inside = P.group_metrics(f.filter(pl.col(s)), sh.level)
        other = P.group_metrics(f.filter(~pl.col(s)), sh.level)
        entry: dict[str, Any] = {
            "meaning": P.MEANINGS[s],
            "rounds": inside["rounds"],
            "confidence": inside["confidence"],
        }
        if s == "clutch":
            won = int(f.filter(pl.col("clutch"))["clutch_won"].fill_null(False).sum())
            n = inside["rounds"]
            entry["clutches"] = {
                "played": n,
                "won": won,
                "win_pct": P._pct(won, n),
                "confidence": sh.level("events", n),
            }
        if inside["rounds"] and s != "clutch":
            if not compact:
                entry["in_situation"] = inside
                entry["other_rounds"] = other
            entry["difference"] = P.differences(inside, other)
            o = P.observations(s, inside, other, th)
            entry["observations"] = o
            obs.extend(o)
        situations[s] = entry
    d = sh.duels.filter(pl.col("steamid") == sid).join(f.select("match_id", "round_num"), on=["match_id", "round_num"])
    dm = P.duel_metrics(d, sh.level)
    b, af = dm["before_first_teammate_death"], dm["after_first_teammate_death"]
    if (
        b["win_pct"] is not None
        and af["win_pct"] is not None
        and "insufficient" not in (b["confidence"], af["confidence"])
        and abs(af["win_pct"] - b["win_pct"]) >= th.get("duel_win_pct", 15)
    ):
        obs.append(
            f"after a teammate dies: fight win % {'higher' if af['win_pct'] > b['win_pct'] else 'lower'} "
            f"({af['win_pct']:.0f} % vs {b['win_pct']:.0f} % before; n={af['fights']} vs {b['fights']} fights)"
        )
    situations["after_teammate_death"] = {"meaning": P.MEANINGS["after_teammate_death"], **dm}
    notes = mental_notes(sh.app, sid)
    out: dict[str, Any] = {
        "player": {"steamid": str(sid), "name": name},
        "rounds": f.height,
        "confidence": sh.level("rounds", f.height),
        "observations": obs,
        "situations": situations,
    }
    if notes:
        out["related_notes"] = notes
        out["related_notes_reading"] = (
            "a mental note exists for this player; read the observations next to it as " + WORDING
        )
    return out


def _thin(report: dict[str, Any]) -> list[str]:
    return [
        s
        for s, e in report["situations"].items()
        if e.get("confidence") in ("insufficient", "low") and s != "after_teammate_death"
    ]


def pressure_report(app: App, player: str, q: Query | None = None) -> dict[str, Any]:
    q = q or Query()
    sh = _Shared(app, q)
    team = MyTeamView(app)
    if team.is_my_team(player):
        return team_pressure(app, q, sh)
    sid, name = sh.a.resolve_player(player)
    rep = _player_report(sh, sid, name)
    used = sh.fr.matches.filter(
        pl.col("match_id").is_in(sh.flags.filter(pl.col("steamid") == sid)["match_id"].unique().to_list())
    )
    notes = [READING, *_situation_notes(rep)]
    return sh.a.envelope(q, used, rep["rounds"], rep, notes)


def _situation_notes(rep: dict[str, Any]) -> list[str]:
    thin = _thin(rep)
    out = []
    if thin:
        out.append("thin samples (insufficient or low confidence): " + ", ".join(thin))
    if not rep["observations"]:
        out.append("no difference was large enough, with enough rounds behind it, to write as an observation")
    return out


def team_pressure(app: App, q: Query | None = None, sh: _Shared | None = None) -> dict[str, Any]:
    """The pressure report for every current active roster player (compact: numbers and observations)."""
    q = q or Query()
    sh = sh or _Shared(app, q)
    team = MyTeamView(app)
    players = []
    seen = set(sh.flags["steamid"].unique().to_list())
    names = {int(s): n for s, n in team.entries().select("steamid", "name").iter_rows()}
    for sid in team.current_actives():
        if sid not in seen:
            players.append(
                {
                    "player": {"steamid": str(sid), "name": names.get(sid)},
                    "rounds": 0,
                    "note": "no rounds in these matches",
                }
            )
            continue
        try:
            rep = _player_report(sh, sid, names.get(sid) or str(sid), compact=True)
        except AnalysisError as exc:
            players.append({"player": {"steamid": str(sid), "name": names.get(sid)}, "rounds": 0, "note": str(exc)})
            continue
        rep["thin_samples"] = _thin(rep)
        players.append(rep)
    rounds = sum(p.get("rounds", 0) for p in players)
    body = {"team": team.config.team.name, "players": players}
    return sh.a.envelope(
        q, sh.fr.matches, rounds, body, [READING, "per player: get_pressure_report(player) has every number"]
    )


__all__ = ["pressure_report", "team_pressure"]
