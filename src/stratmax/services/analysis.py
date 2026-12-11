"""Phase 1b services: players, stats, comparisons, timings and habit profiles. Plain JSON-friendly output.

Every result says which matches it used (scope and filters), how many rounds it rests on and how confident it is,
and that tier benchmarks do not exist yet (they come in Phases 4 and 6).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any

import polars as pl

from stratmax.analytics import habits, stats, timings
from stratmax.analytics.buy_types import FILTER_ALIASES, FULL_BUY_TYPES, classify_full, classify_simple
from stratmax.maps.zones import ZoneMap, load_zone_map
from stratmax.queries.load import (
    SCOPE_DEFAULT,
    Frames,
    MatchFilter,
    grenade_throws,
    load_frames,
    norm_map,
    position_samples_many,
    select_matches,
)
from stratmax.services.core import App, NotFound, resolve_match_id
from stratmax.settings.analysis import AnalysisSettings, load_analysis, load_buy_types
from stratmax.storage import catalog

_SEE = "not attached to this result: compare_to_tier / get_gap_report grade against the presets that have matches"
BENCHMARKS_MISSING = {
    "current_division": {"missing": _SEE},
    "target_division": {"missing": _SEE},
    "tier1": {"missing": _SEE},
}
SIDES = ("T", "CT")


class AnalysisError(ValueError):
    """A request that cannot be answered as asked (unknown player, no matches, bad filter)."""


@dataclass(frozen=True)
class Query:
    map_name: str | None = None
    side: str | None = None
    round_type: str | None = None
    match_type: str | None = None
    match: str | None = None
    scope: str = SCOPE_DEFAULT
    match_ids: tuple[str, ...] = ()  # only these matches (e.g. one season's, D-145); `match` wins when both are set

    def check(self) -> None:
        if self.side and self.side.upper() not in SIDES:
            raise AnalysisError(f"side must be T or CT, not {self.side!r}")
        if self.round_type and self.round_type not in (*FULL_BUY_TYPES, *FILTER_ALIASES):
            raise AnalysisError(
                f"round type must be one of {', '.join(FULL_BUY_TYPES)} (or eco = both ecos, full = full_buy), "
                f"not {self.round_type!r}"
            )

    def as_dict(self) -> dict[str, Any]:
        out = {k: v for k, v in self.__dict__.items() if v is not None and k not in ("scope", "match_ids")}
        if self.match_ids:
            out["matches"] = len(self.match_ids)
        return out


class Analysis:
    def __init__(self, app: App):
        self.app = app
        self.scout_notes: list[str] = []

    @cached_property
    def cfg(self) -> AnalysisSettings:
        return load_analysis(self.app.settings.config_dir)

    @cached_property
    def buy_settings(self):
        return load_buy_types(self.app.settings.config_dir)

    @cached_property
    def buy_cfg(self):
        return self.buy_settings.simple

    # --- selection ------------------------------------------------------------------------------------------
    def match_filter(self, q: Query) -> MatchFilter:
        q.check()
        ids = (resolve_match_id(self.app, q.match),) if q.match else tuple(q.match_ids)
        return MatchFilter(scope=q.scope, map_name=norm_map(q.map_name), match_type=q.match_type, match_ids=ids)

    def matches(self, q: Query) -> pl.DataFrame:
        m = select_matches(self.app.layout, self.match_filter(q), self.app.timeout)
        if m.height == 0:
            raise AnalysisError(f"no stored matches fit: {self.match_filter(q).describe()}")
        return m

    def team_matches(self, q: Query, team: str) -> pl.DataFrame:
        """The matches for a view of one team: `matches(q)`, and in the default scope also the benchmark demos of a
        team that a preset scouts (D-132); `scout_notes` then says how many. My team never uses benchmark demos."""
        from dataclasses import replace

        from stratmax.services.myteam import MyTeamView
        from stratmax.services.scouting import scouted_matches

        if q.scope != SCOPE_DEFAULT or MyTeamView(self.app).is_my_team(team):
            return self.matches(q)
        name, by_preset = scouted_matches(self.app, team)
        f = self.match_filter(q)
        extra = sorted({m for ids in by_preset.values() for m in ids if not f.match_ids or m in f.match_ids})
        base = select_matches(self.app.layout, f, self.app.timeout)
        if extra:
            more = select_matches(self.app.layout, replace(f, scope="all", match_ids=tuple(extra)), self.app.timeout)
            if more.height:
                base = pl.concat([base, more.filter(~pl.col("match_id").is_in(base["match_id"].to_list()))])
                self.scout_notes = [
                    f"{more.height} benchmark matches of {name} included: scouted in {', '.join(sorted(by_preset))} "
                    "(config/presets, scouting:)"
                ]
        if base.height == 0:
            raise AnalysisError(f"no stored matches fit: {f.describe()}")
        return base

    def resolve_player(self, ref: str) -> tuple[int, str]:
        ref = ref.strip()
        with catalog.read(self.app.layout, self.app.timeout) as con:
            if ref.isdigit():
                row = con.execute("SELECT steamid, last_name FROM players WHERE steamid = ?", [int(ref)]).fetchone()
                if row:
                    return int(row[0]), row[1]
            rows = con.execute(
                "SELECT DISTINCT p.steamid, p.last_name FROM players p JOIN player_names n USING (steamid) "
                "WHERE lower(n.name) = lower(?)",
                [ref],
            ).fetchall()
            if not rows:
                rows = con.execute(
                    "SELECT DISTINCT p.steamid, p.last_name FROM players p JOIN player_names n USING (steamid) "
                    "WHERE lower(n.name) LIKE lower(?)",
                    [f"%{ref}%"],
                ).fetchall()
        if not rows:
            raise AnalysisError(f"no player called {ref!r} (list_players or `stratmax players` shows the names)")
        if len(rows) > 1:
            names = ", ".join(f"{r[1]} ({r[0]})" for r in rows[:8])
            raise AnalysisError(f"{ref!r} fits several players: {names}. Use the full name or the steamid.")
        return int(rows[0][0]), rows[0][1]

    # --- shared context -------------------------------------------------------------------------------------
    def context(self, q: Query, tables: tuple[str, ...]) -> Frames:
        return load_frames(self.app.layout, self.matches(q), tables, self.app.timeout)

    def buy_rounds(self, fr: Frames) -> pl.DataFrame:
        """Full buy type per team-round with its money, mixed-buy flag and the opponent's buy (D-085)."""
        from stratmax.analytics.economy import with_overtime_money
        from stratmax.settings.gamedata import load_economy_rules

        rules = load_economy_rules(self.app.settings.config_dir)
        pr = with_overtime_money(
            fr.player_rounds,
            fr.rounds,
            int(rules.v("match", "overtime_start_money")),
            int(rules.get("match", "overtime_max_rounds", 6)),
        )
        full = classify_full(
            pr,
            fr.rounds.select("match_id", "round_num", "half", "is_overtime", "winner_team_key"),
            self.buy_settings.full,
        )
        tr = fr.team_rounds.select("match_id", "round_num", "team_key", "equip_value_freeze_end_total")
        simple = classify_simple(
            tr, fr.rounds.select("match_id", "round_num", "half", "is_overtime"), self.buy_cfg
        ).select("match_id", "round_num", "team_key", pl.col("buy_type").alias("buy_type_simple"))
        return full.join(simple, on=["match_id", "round_num", "team_key"], how="left")

    def buy_types(self, fr: Frames) -> pl.DataFrame:
        """match_id, round_num, team_key, buy_type (full, Phase 5) and buy_type_simple (Phase 1)."""
        return self.buy_rounds(fr).select("match_id", "round_num", "team_key", "buy_type", "buy_type_simple")

    def facts(self, fr: Frames) -> pl.DataFrame:
        f = stats.player_round_facts(
            fr.player_rounds,
            fr.rounds,
            fr.tables["kills"],
            fr.tables["damages"],
            fr.tables["blinds"],
            grenade_throws(fr.tables["grenades"]),
            fr.tick_rates,
        )
        return f.join(self.buy_types(fr), on=["match_id", "round_num", "team_key"], how="left").join(
            fr.matches.select("match_id", "map_name", "match_type"), on="match_id", how="left"
        )

    def aggregate_team(self, f: pl.DataFrame) -> dict[str, Any]:
        """Team-level totals from the team's player-round facts."""
        rounds = f.select("match_id", "round_num").n_unique()
        agg = f.select(
            kills=pl.col("kills").sum(),
            deaths=pl.col("deaths").sum(),
            damage=pl.col("damage").sum(),
            opening_kills=pl.col("opening_kill").sum(),
            opening_deaths=pl.col("opening_death").sum(),
            trade_kills=pl.col("trade_kills").sum(),
            traded_deaths=pl.col("traded_deaths").sum(),
            utility_damage=pl.col("utility_damage").sum(),
            flash_assists=pl.col("flash_assists").sum(),
        ).row(0, named=True)
        attempts = agg["opening_kills"] + agg["opening_deaths"]
        ev = self.cfg.confidence.events
        return {
            "kills_per_round": round(agg["kills"] / rounds, 2) if rounds else None,
            "deaths_per_round": round(agg["deaths"] / rounds, 2) if rounds else None,
            "damage_per_round": round(agg["damage"] / rounds, 1) if rounds else None,
            "opening_duels": {
                "won": agg["opening_kills"],
                "lost": agg["opening_deaths"],
                "win_pct": round(agg["opening_kills"] / attempts * 100, 1) if attempts else None,
                "n": attempts,
                "confidence": ev.level(attempts),
            },
            "trade_kills": agg["trade_kills"],
            "deaths_traded": agg["traded_deaths"],
            "deaths_traded_pct": round(agg["traded_deaths"] / agg["deaths"] * 100, 1) if agg["deaths"] else None,
            "utility_damage_per_round": round(agg["utility_damage"] / rounds, 1) if rounds else None,
            "flash_assists": agg["flash_assists"],
        }

    @staticmethod
    def apply(df: pl.DataFrame, q: Query) -> pl.DataFrame:
        if q.side and "side" in df.columns:
            df = df.filter(pl.col("side") == q.side.upper())
        if q.round_type and "buy_type" in df.columns:
            df = df.filter(pl.col("buy_type").is_in(list(FILTER_ALIASES.get(q.round_type, (q.round_type,)))))
        return df

    def zone_maps(self, maps: list[str]) -> dict[str, ZoneMap]:
        root = self.app.settings.mapdata_dir
        return {m: load_zone_map(root, m) for m in maps}

    # --- outputs ------------------------------------------------------------------------------------------------
    def stats_block(self, row: dict[str, Any]) -> dict[str, Any]:
        c = self.cfg.confidence
        rounds = int(row["rounds"])

        def m(value, n, kind="rounds", digits=2):
            th = getattr(c, kind)
            v = None if value is None else round(float(value), digits)
            return {"value": v, "n": int(n), "confidence": th.level(int(n))}

        return {
            "kills": m(row["kills"], rounds, digits=0),
            "deaths": m(row["deaths"], rounds, digits=0),
            "assists": m(row["assists"], rounds, digits=0),
            "kd": m(row["kd"], rounds),
            "adr": m(row["adr"], rounds, digits=1),
            "kast_pct": m(row["kast"], rounds, digits=1),
            "headshot_pct": m(row["headshot_pct"], row["kills"], "events", 1),
            "sm_rating": m(row["sm_rating"], rounds),
            "rating_components": {
                "kpr": round(row["kpr"], 3),
                "dpr": round(row["dpr"], 3),
                "apr": round(row["apr"], 3),
                "impact": round(row["impact"], 3),
            },
            "opening_duels": {
                "attempts": int(row["opening_attempts"]),
                "won": int(row["opening_kills"]),
                "lost": int(row["opening_deaths"]),
                "win_pct": m(row["opening_win_pct"], row["opening_attempts"], "events", 1),
            },
            "trades": {"trade_kills": int(row["trade_kills"]), "deaths_traded": int(row["traded_deaths"])},
            "clutches": {
                "played": int(row["clutches_played"]),
                "won": int(row["clutches_won"]),
                "win_pct": m(row["clutch_win_pct"], row["clutches_played"], "events", 1),
                "by_opponents": {
                    f"1v{i}": {"played": int(row[f"clutch_1v{i}_played"]), "won": int(row[f"clutch_1v{i}_won"])}
                    for i in range(1, 6)
                },
            },
            "multi_kill_rounds": {k: int(row[f"multikill_{k}"]) for k in ("2k", "3k", "4k", "5k")},
            "utility": {
                "damage": int(row["utility_damage"]),
                "damage_per_round": round(row["utility_damage_per_round"], 1),
                "flash_assists": int(row["flash_assists"]),
                "enemies_flashed": int(row["enemies_flashed"]),
                "flashes_thrown": int(row["flashes_thrown"]),
                "blind_seconds_dealt": round(row["flash_duration"], 1),
            },
            "time_to_death_s": m(row["time_to_death_median"], row["deaths_timed"], "timings", 1),
            "round_win_pct": m(row["rounds_won"] / rounds * 100 if rounds else None, rounds, digits=1),
        }

    def envelope(
        self,
        q: Query,
        matches: pl.DataFrame,
        rounds: int,
        body: dict[str, Any],
        notes: list[str] | None = None,
        kind: str = "rounds",
    ) -> dict[str, Any]:
        mf = self.match_filter(q)
        return {
            "filters": q.as_dict(),
            "scope": mf.describe(),
            "sample": {
                "rounds": rounds,
                "matches": matches.height,
                "match_ids": matches["match_id"].to_list(),
                "confidence": getattr(self.cfg.confidence, kind).level(rounds),
            },
            **body,
            "references": BENCHMARKS_MISSING,
            "notes": notes or [],
        }


# --- public service functions ----------------------------------------------------------------------------------

STAT_TABLES = ("kills", "damages", "blinds", "grenades")


def players_list(app: App, q: Query | None = None, limit: int = 100) -> dict[str, Any]:
    a = Analysis(app)
    q = q or Query()
    m = a.matches(q)
    ids = m["match_id"].to_list()
    with catalog.read(app.layout, app.timeout) as con:
        marks = ", ".join("?" for _ in ids)
        rows = con.execute(
            f"SELECT CAST(mp.steamid AS VARCHAR), p.last_name, count(DISTINCT mp.match_id), sum(mp.rounds_played), "  # noqa: S608
            f"list(DISTINCT m.map_name), list(DISTINCT mp.team_name) FROM match_players mp "
            f"JOIN players p USING (steamid) JOIN matches m USING (match_id) WHERE mp.match_id IN ({marks}) "
            f"GROUP BY 1, 2 ORDER BY 4 DESC, 2 LIMIT ?",
            [*ids, limit],
        ).fetchall()
    items = [
        {
            "steamid": r[0],
            "name": r[1],
            "matches": r[2],
            "rounds": int(r[3] or 0),
            "maps": sorted(r[4]),
            "teams": sorted(t for t in r[5] if t),
        }
        for r in rows
    ]
    return {"scope": a.match_filter(q).describe(), "total": len(items), "items": items}


def player_stats(app: App, player: str, q: Query | None = None) -> dict[str, Any]:
    a = Analysis(app)
    q = q or Query()
    sid, name = a.resolve_player(player)
    fr = a.context(q, STAT_TABLES)
    f = a.apply(a.facts(fr).filter(pl.col("steamid") == sid), q)
    if f.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters ({a.match_filter(q).describe()})")
    row = stats.aggregate(f, a.cfg.rating).row(0, named=True)
    used = fr.matches.filter(pl.col("match_id").is_in(f["match_id"].unique().to_list()))
    notes = [
        "sm_rating is StratMax's approximation of HLTV Rating 2.0 (HLTV's formula is not public); see its components."
    ]
    if (used["round_restores"] > 0).any():
        notes.append("some matches had a server backup restore; only the counted rounds are used")
    by_buy = f.group_by("buy_type").agg(rounds=pl.len()).sort("buy_type").rows()
    body = {
        "player": {"steamid": str(sid), "name": name},
        "stats": a.stats_block(row),
        "rounds_by_buy_type": dict(by_buy),
        "rounds_by_side": dict(f.group_by("side").agg(rounds=pl.len()).rows()),
    }
    return a.envelope(q, used, f.height, body, notes)


def compare(app: App, player_a: str, player_b: str, q: Query | None = None) -> dict[str, Any]:
    q = q or Query()
    sa, sb = player_stats(app, player_a, q), player_stats(app, player_b, q)
    diffs = {}
    for k in ("kd", "adr", "kast_pct", "headshot_pct", "sm_rating", "time_to_death_s", "round_win_pct"):
        va, vb = sa["stats"][k]["value"], sb["stats"][k]["value"]
        diffs[k] = None if va is None or vb is None else round(vb - va, 2)
    return {
        "a": sa,
        "b": sb,
        "difference_b_minus_a": diffs,
        "notes": [
            "each side keeps its own sample size and confidence; compare only metrics where both are at least 'low'"
        ],
    }


def _positions(a: Analysis, fr: Frames, sid: int | None) -> tuple[pl.DataFrame, dict[str, ZoneMap]]:
    every = a.cfg.timings.sample_every_ticks
    parts = position_samples_many(a.app.layout, list(fr.match_ids), every, a.app.timeout)
    samples = (
        pl.concat([p for p in parts if p.height], how="diagonal_relaxed")
        if any(p.height for p in parts)
        else pl.DataFrame()
    )
    if sid is not None and samples.height:
        samples = samples.filter(pl.col("steamid") == sid)
    zm = a.zone_maps(fr.matches["map_name"].unique().to_list())
    zs = timings.live_zone_samples(samples, fr.rounds, fr.tick_rates, zm, fr.matches)
    if zs.height:
        zs = zs.join(
            fr.player_rounds.select("match_id", "round_num", "steamid", "side", "team_key"),
            on=["match_id", "round_num", "steamid"],
            how="left",
        ).join(a.buy_types(fr), on=["match_id", "round_num", "team_key"], how="left")
    return zs, zm


def _zone_notes(zm: dict[str, ZoneMap]) -> list[str]:
    notes = []
    for name, z in zm.items():
        if z.has_file:
            notes.append(
                f"{name}: zones from mapdata/{name}/zones@{z.version}.yaml"
                + ("" if z.polygons else " (the game's place names; no finer polygons drawn yet)")
            )
        else:
            notes.append(f"{name}: no zone file yet, so the game's own place names are used as zones")
    return notes


def _named(rows: list[dict], zm: dict[str, ZoneMap], key: str = "zone") -> list[dict]:
    names = {}
    for z in zm.values():
        for spec in z.places.values():
            names[spec["zone"]] = spec.get("name", spec["zone"])
        for p in z.polygons:
            names[p.zone] = p.name
    for r in rows:
        r["zone_name"] = names.get(r[key], r[key])
    return rows


def _round(d: dict, digits: int = 1) -> dict:
    return {k: round(v, digits) if isinstance(v, float) else v for k, v in d.items()}


def player_timings(app: App, player: str, q: Query) -> dict[str, Any]:
    a = Analysis(app)
    if not q.map_name:
        raise AnalysisError("timings need a map (zones are per map), e.g. --map nuke")
    sid, name = a.resolve_player(player)
    fr = a.context(q, ("damages", "grenades"))
    zs, zm = _positions(a, fr, sid)
    zs = a.apply(zs, q)
    pr = a.apply(
        fr.player_rounds.filter(pl.col("steamid") == sid).join(
            a.buy_types(fr), on=["match_id", "round_num", "team_key"], how="left"
        ),
        q,
    )
    if pr.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    th = a.cfg.confidence.timings
    entries = timings.summarize(timings.zone_entries(zs), ["zone"], "seconds", th) if zs.height else pl.DataFrame()
    throws = timings.throws_in_play(grenade_throws(fr.tables["grenades"]), fr.rounds, fr.tick_rates, zs)
    throws = throws.filter(pl.col("steamid") == sid).join(
        pr.select("match_id", "round_num"), on=["match_id", "round_num"]
    )
    util = timings.summarize(throws, ["type"], "seconds", th)
    fc = timings.first_contacts(fr.tables["damages"], fr.player_rounds, fr.rounds, fr.tick_rates)
    fc = fc.filter(pl.col("steamid") == sid).join(pr.select("match_id", "round_num"), on=["match_id", "round_num"])
    fcs = timings.summarize(fc.with_columns(k=pl.lit("first_contact")), ["k"], "first_contact_s", th)
    first = timings.first_throws(throws, ["steamid"])
    body = {
        "player": {"steamid": str(sid), "name": name},
        "seconds_after_freeze_end": {
            "reach_zone": _named([_round(r) for r in entries.to_dicts()], zm),
            "first_throw": [_round(r, 2) for r in timings.summarize_first_throws(first, pr.height, th)],
            "every_throw": [_round(r) for r in util.to_dicts()],
            "first_contact": _round(fcs.drop("k").to_dicts()[0]) if fcs.height else None,
        },
        "flash_before_first_contact": timings.flash_before_contact(first, fc, ["steamid"], th),
        "team_first_contact_rate": {
            "value": round(float(fc["team_first_contact"].mean()), 3) if fc.height else None,
            "n": fc.height,
            "meaning": "share of rounds in which this player was in their team's first fight of the round",
        },
    }
    notes = [
        "times are medians with the 25th-75th percentile spread; low-n rows are marked by confidence",
        timings.THROW_NOTE,
        *_zone_notes(zm),
    ]
    used = fr.matches.filter(pl.col("match_id").is_in(pr["match_id"].unique().to_list()))
    return a.envelope(q, used, pr.height, body, notes, kind="timings")


def player_profile(app: App, player: str, q: Query) -> dict[str, Any]:
    a = Analysis(app)
    sid, name = a.resolve_player(player)
    fr = a.context(q, (*STAT_TABLES,))
    f = a.apply(a.facts(fr).filter(pl.col("steamid") == sid), q)
    if f.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    zs, zm = _positions(a, fr, sid)
    zs = a.apply(zs, q)
    by = ["side"]
    shares = habits.zone_time_shares(zs, by) if zs.height else pl.DataFrame()
    setup = habits.setup_positions(zs, a.cfg.timings.setup_seconds, by) if zs.height else pl.DataFrame()
    throws = timings.throws_in_play(grenade_throws(fr.tables["grenades"]), fr.rounds, fr.tick_rates, zs)
    throws = throws.filter(pl.col("steamid") == sid).join(
        f.select("match_id", "round_num"), on=["match_id", "round_num"]
    )
    usage = habits.utility_usage(throws, f.height, [])
    row = stats.aggregate(f, a.cfg.rating).row(0, named=True)
    fc = timings.first_contacts(fr.tables["damages"], fr.player_rounds, fr.rounds, fr.tick_rates)
    fc = fc.filter(pl.col("steamid") == sid).join(f.select("match_id", "round_num"), on=["match_id", "round_num"])

    def top(df: pl.DataFrame, n: int) -> dict[str, list[dict]]:
        if df.height == 0:
            return {}
        out = {}
        for side in df["side"].drop_nulls().unique().sort().to_list():
            rows = df.filter(pl.col("side") == side).head(n).to_dicts()
            out[side] = _named([_round({k: v for k, v in r.items() if k != "side"}, 3) for r in rows], zm)
        return out

    usage_rows = []
    for r in usage.to_dicts() if usage.height else []:
        tz = r.pop("thrown_from_zones", None) or []
        r["thrown_from_zones"] = _named([{"zone": z["zone"], "count": z["count"]} for z in tz if z.get("zone")], zm)
        usage_rows.append(_round(r, 2))
    body = {
        "player": {"steamid": str(sid), "name": name},
        "positions": {
            "time_share_by_zone": top(shares, 8),
            "setup_position": {"seconds_after_freeze_end": a.cfg.timings.setup_seconds, "by_side": top(setup, 5)},
        },
        "utility": usage_rows,
        "first_contact": {
            "team_first_contact_rate": round(float(fc["team_first_contact"].mean()), 3) if fc.height else None,
            "median_seconds": round(float(fc["first_contact_s"].median()), 1)
            if fc["first_contact_s"].drop_nulls().len()
            else None,
            "n": fc.height,
        },
        "tendency": habits.tendency(int(row["opening_attempts"]), int(row["rounds"]), a.cfg.tendencies),
        "rounds_by_side": dict(f.group_by("side").agg(rounds=pl.len()).rows()),
    }
    from stratmax.services.roles import player_roles  # here: roles depend on this module

    body["roles"] = player_roles(app, sid, q)  # roster and watched players only (Phase 14, D-143)
    from stratmax.services.notes import WORDING, Notes  # here: notes depend on this module

    notes = Notes(app).for_player(sid)
    extra = []
    if notes:
        body["team_notes"] = notes  # MCP output keeps only the shareable ones (privacy.redact)
        extra.append(WORDING)
    used = fr.matches.filter(pl.col("match_id").is_in(f["match_id"].unique().to_list()))
    return a.envelope(q, used, f.height, body, [*_zone_notes(zm), *extra])


__all__ = [
    "AnalysisError",
    "NotFound",
    "Query",
    "compare",
    "player_profile",
    "player_stats",
    "player_timings",
    "players_list",
]
