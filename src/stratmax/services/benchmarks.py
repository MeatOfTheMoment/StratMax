"""Benchmark presets, grades against them and gap reports (Phase 4c, D-077, D-078).

A player or team is always measured on its own (non-benchmark) matches; the references come only from matches
tagged `benchmark:<preset>` that pass the preset's rules (scopes never mix, CLAUDE.md).
"""

from __future__ import annotations

import logging
from typing import Any

import polars as pl

from stratmax.analytics import stats
from stratmax.benchmarks import grading as G
from stratmax.benchmarks.presets import Preset, apply_rules, load_presets, references
from stratmax.queries.load import MatchFilter, load_frames, norm_map, select_matches
from stratmax.services.analysis import STAT_TABLES, Analysis, AnalysisError, Query
from stratmax.services.core import App

log = logging.getLogger("stratmax.benchmarks")
REF_LABELS = {"current_division": "current division", "target_division": "target division", "tier1": "tier 1"}
MIN_PLAYERS, MIN_MATCHES, MIN_TEAM_ROUNDS = 10, 5, 20
READING = (
    "grade = the share of the benchmark's players (or teams) this result beats, 0-100; thin references (fewer than "
    f"{MIN_PLAYERS} players/teams or {MIN_MATCHES} matches) are shown but not judged; benchmark matches never feed the "
    "player's or team's own numbers"
)


def _presets(app: App) -> dict[str, Preset]:
    ps = load_presets(app.settings.config_dir)
    if not ps:
        raise AnalysisError("no presets in config/presets/")
    return ps


def _preset_matches(app: App, p: Preset, map_name: str | None) -> tuple[pl.DataFrame, pl.DataFrame]:
    m = select_matches(app.layout, MatchFilter(scope=f"benchmark:{p.id}", map_name=norm_map(map_name)), app.timeout)
    if m.height == 0:
        return m, m.with_columns(reason=pl.lit(None, dtype=pl.String))
    return apply_rules(m, p)


# --- KPI tables ---------------------------------------------------------------------------------------------


def _duels_and_shots(a: Analysis, matches: pl.DataFrame, side: str | None) -> tuple[pl.DataFrame, pl.DataFrame]:
    from stratmax.services.movement import match_movement
    from stratmax.services.positioning import match_duels

    zmaps = a.zone_maps(matches["map_name"].unique().to_list())
    duels, shots = [], []
    for m in matches.iter_slices(1):
        d = match_duels(a, m, zmaps[m["map_name"][0]])
        if d.height:
            duels.append(d)
        _j, s = match_movement(a, m)
        if s.height:
            shots.append(s.with_columns(pl.col("round_num").cast(pl.Int64)))
    dl = pl.concat(duels, how="diagonal_relaxed") if duels else pl.DataFrame()
    sh = pl.concat(shots, how="diagonal_relaxed") if shots else pl.DataFrame()
    if side and dl.height:
        dl = dl.filter(pl.col("side") == side.upper())
    if side and sh.height and "side" not in sh.columns:
        pass  # shots carry no side; they are filtered through the player's rounds below
    return dl, sh


def player_table(a: Analysis, matches: pl.DataFrame, q: Query) -> pl.DataFrame:
    """Per player over `matches`: rounds and every player KPI."""
    fr = load_frames(a.app.layout, matches, STAT_TABLES, a.app.timeout)
    facts = a.apply(a.facts(fr), q)
    if facts.height == 0:
        return pl.DataFrame()
    agg = stats.aggregate(facts, a.cfg.rating)
    dl, sh = _duels_and_shots(a, matches, q.side)
    if dl.height:
        dd = (
            dl.filter(pl.col("result").is_in(["won", "lost"]))
            .group_by("steamid")
            .agg(duels_decided=pl.len(), duel_won=(pl.col("result") == "won").sum())
            .with_columns(duel_win_pct=pl.col("duel_won") / pl.col("duels_decided") * 100)
            .drop("duel_won")
        )
        agg = agg.join(dd, on="steamid", how="left")
    if sh.height:
        rounds = facts.select("match_id", pl.col("round_num").cast(pl.Int64), "steamid").unique()
        s = sh.filter(pl.col("accurate").is_not_null()).join(rounds, on=["match_id", "round_num", "steamid"])
        ss = (
            s.group_by("steamid")
            .agg(shots=pl.len(), acc=pl.col("accurate").sum())
            .with_columns(accurate_shot_pct=pl.col("acc") / pl.col("shots") * 100)
        )
        agg = agg.join(ss.drop("acc"), on="steamid", how="left")
    return G.player_kpis(agg)


def team_table(a: Analysis, matches: pl.DataFrame, q: Query, pairs: pl.DataFrame | None = None) -> pl.DataFrame:
    """Per team over `matches` (team = the name in each demo, or the given (match_id, team_key) pairs as one team)."""
    fr = load_frames(a.app.layout, matches, STAT_TABLES, a.app.timeout)
    facts = a.apply(a.facts(fr), q)
    if pairs is not None:
        facts = facts.join(pairs, on=["match_id", "team_key"]).with_columns(team=pl.lit("subject"))
    else:
        names = pl.concat(
            [
                fr.matches.select("match_id", team_key=pl.lit("A"), team="team_a_name"),
                fr.matches.select("match_id", team_key=pl.lit("B"), team="team_b_name"),
            ]
        )
        facts = facts.join(names, on=["match_id", "team_key"], how="left").filter(pl.col("team").is_not_null())
    if facts.height == 0:
        return pl.DataFrame()
    rounds = facts.unique(["match_id", "round_num", "team"]).select("team", "side", "won_round")
    sides = rounds.group_by("team").agg(
        rounds_ct=(pl.col("side") == "CT").sum(),
        won_ct=((pl.col("side") == "CT") & pl.col("won_round")).sum(),
        rounds_t=(pl.col("side") == "T").sum(),
        won_t=((pl.col("side") == "T") & pl.col("won_round")).sum(),
        rounds=pl.len(),
    )
    tot = facts.group_by("team").agg(
        kills=pl.col("kills").sum(),
        deaths=pl.col("deaths").sum(),
        traded=pl.col("traded_deaths").sum(),
        ok=pl.col("opening_kill").sum(),
        od=pl.col("opening_death").sum(),
        util=pl.col("utility_damage").sum(),
        fa=pl.col("flash_assists").sum(),
        matches=pl.col("match_id").n_unique(),
    )
    t = sides.join(tot, on="team")
    return t.with_columns(
        round_win_pct_ct=pl.when(pl.col("rounds_ct") > 0).then(pl.col("won_ct") / pl.col("rounds_ct") * 100),
        round_win_pct_t=pl.when(pl.col("rounds_t") > 0).then(pl.col("won_t") / pl.col("rounds_t") * 100),
        opening_attempts=pl.col("ok") + pl.col("od"),
        opening_win_pct=pl.when(pl.col("ok") + pl.col("od") > 0).then(
            pl.col("ok") / (pl.col("ok") + pl.col("od")) * 100
        ),
        deaths_traded_pct=pl.when(pl.col("deaths") > 0).then(pl.col("traded") / pl.col("deaths") * 100),
        kills_per_round=pl.col("kills") / pl.col("rounds"),
        utility_damage_per_round=pl.col("util") / pl.col("rounds"),
        flash_assists_per_round=pl.col("fa") / pl.col("rounds"),
    )


# --- subjects -----------------------------------------------------------------------------------------------


def _subject(a: Analysis, who: str, q: Query) -> tuple[str, dict[str, Any], pl.DataFrame, pl.DataFrame]:
    """(kind, identity, KPI row, matches used) for a player or a team, from its own non-benchmark matches."""
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.teams import resolve_team

    matches = a.matches(q)
    if q.scope.startswith("benchmark"):
        raise AnalysisError("compare a player or team on its own matches; benchmark matches are the references")
    if not MyTeamView(a.app).is_my_team(who):
        try:
            sid, name = a.resolve_player(who)
            table = player_table(a, matches, q)
            row = table.filter(pl.col("steamid") == sid) if table.height else table
            if row.height == 0:
                raise AnalysisError(f"{name} has no rounds that fit these filters")
            used = matches.filter(pl.col("match_id").is_in(_player_matches(a, matches, sid)))
            return "player", {"steamid": str(sid), "name": name}, row, used
        except AnalysisError as exc:
            if "no player called" not in str(exc):
                raise
    tname, pairs = resolve_team(a, who, matches["match_id"].to_list())
    used = matches.filter(pl.col("match_id").is_in(pairs["match_id"].unique().to_list()))
    row = team_table(a, used, q, pairs)
    if row.height == 0:
        raise AnalysisError(f"{tname} has no rounds that fit these filters")
    return "team", {"name": tname}, row, used


def _player_matches(a: Analysis, matches: pl.DataFrame, sid: int) -> list[str]:
    fr = load_frames(a.app.layout, matches, (), a.app.timeout)
    return fr.player_rounds.filter(pl.col("steamid") == sid)["match_id"].unique().to_list()


def _ref_tables(a: Analysis, p: Preset, q: Query, kind: str) -> tuple[pl.DataFrame | None, int, str | None]:
    kept, _left = _preset_matches(a.app, p, q.map_name)
    if kept.height == 0:
        where = f" on {norm_map(q.map_name)}" if q.map_name else ""
        return None, 0, f"no stored matches tagged benchmark:{p.id}{where} pass the preset's rules"
    bq = Query(side=q.side, round_type=q.round_type, scope=f"benchmark:{p.id}")
    if kind == "player":
        t = player_table(a, kept, bq)
        t = t.filter(pl.col("rounds") >= p.min_player_rounds) if t.height else t
    else:
        t = team_table(a, kept, bq)
        t = t.filter(pl.col("rounds") >= MIN_TEAM_ROUNDS) if t.height else t
    if t.height == 0:
        return None, kept.height, f"no {kind}s with enough rounds in preset {p.id}"
    return t, kept.height, None


def compare_to_tier(app: App, who: str, q: Query | None = None, preset: str | None = None) -> dict[str, Any]:
    from stratmax.services.myteam import MyTeamView

    a = Analysis(app)
    q = q or Query()
    presets = _presets(app)
    kind, ident, row, used = _subject(a, who, q)
    mt = MyTeamView(app).config.team
    if preset:
        if preset not in presets:
            raise AnalysisError(f"no preset {preset!r}; presets: {', '.join(presets)}")
        refs = {preset: preset}
    else:
        refs = references(presets, mt.current_division, mt.target_division, mt.region)
    kpis = G.PLAYER_KPIS if kind == "player" else G.TEAM_KPIS
    r = row.row(0, named=True)
    conf = a.cfg.confidence
    tables = {}
    for label, pid in refs.items():
        if pid is None:
            tables[label] = (None, 0, f"no preset for the {REF_LABELS.get(label, label)} in config/presets/", None)
            continue
        t, n_matches, why = _ref_tables(a, presets[pid], q, kind)
        tables[label] = (t, n_matches, why, pid)
    out_kpis, verdicts = [], []
    for k in kpis:
        value = r.get(k.key)
        value = None if value is None else round(float(value), 2)
        n = int(r.get(k.n_col) or 0)
        block: dict[str, Any] = {
            "kpi": k.key,
            "label": k.label,
            "value": value,
            "n": n,
            "confidence": getattr(conf, k.kind).level(n),
            "higher_is_better": k.higher_is_better,
            "references": {},
        }
        for label, (t, n_matches, why, pid) in tables.items():
            if t is None:
                block["references"][label] = {"missing": why, "preset": pid}
                continue
            ref = G.reference(value, t[k.key], k, t.height, n_matches, MIN_PLAYERS, MIN_MATCHES, pid)
            block["references"][label] = ref
            v = G.verdict(k.label, value, ref, presets[pid].name)
            if v and block["confidence"] != "insufficient":
                verdicts.append(v)
        out_kpis.append(block)
    body = {
        kind: ident,
        "references_used": {
            label: (
                {"preset": pid, "name": presets[pid].name, "matches": n_matches}
                if t is not None
                else {"preset": pid, "missing": why}
            )
            for label, (t, n_matches, why, pid) in tables.items()
        },
        "kpis": out_kpis,
        "observations": verdicts,
    }
    notes = [READING]
    if all(t is None for t, *_ in tables.values()):
        notes.append(
            "no reference has data yet: tag benchmark demos (scope benchmark:<preset>) - tier 1 from HLTV downloads, "
            "divisions from FACEIT (Phase 6) or by hand"
        )
    rounds = int(r.get("rounds") or 0)
    return a.envelope(q, used, rounds, body, notes)


def gap_report(app: App, who: str, q: Query | None = None, target: str | None = None) -> dict[str, Any]:
    """KPIs where the player or team is furthest behind the target division (or the given preset)."""
    from stratmax.services.myteam import MyTeamView

    q = q or Query()
    if target is None:
        mt = MyTeamView(app).config.team
        target = references(_presets(app), mt.current_division, mt.target_division, mt.region)["target_division"]
        if target is None:
            raise AnalysisError("no preset matches the target division in config/my_team.yaml")
    res = compare_to_tier(app, who, q, target)
    ref_key = target
    gaps, skipped = [], []
    for k in res["kpis"]:
        ref = k["references"].get(ref_key, {})
        if "missing" in ref:
            skipped.append({"kpi": k["label"], "why": ref["missing"]})
            continue
        if k["confidence"] == "insufficient" or ref.get("thin") or ref.get("grade") is None:
            skipped.append({"kpi": k["label"], "why": "thin sample" if ref.get("thin") else "too few of your own"})
            continue
        gaps.append(
            {
                "kpi": k["label"],
                "value": k["value"],
                "n": k["n"],
                "target_median": ref["median"],
                "gap_to_median": round(k["value"] - ref["median"], 2),
                "grade": ref["grade"],
                "confidence": k["confidence"],
            }
        )
    gaps.sort(key=lambda g: g["grade"])
    res["gaps"] = gaps[:6]
    res["not_compared"] = skipped
    res["target"] = target
    res.pop("observations", None)
    res["notes"].append("gaps are sorted by grade (lowest first) and need at least 'low' confidence on both sides")
    return res


# --- leaderboards (Phase 15, D-145) ---------------------------------------------------------------------------------

LB_CACHE_S = 600
_lb_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}


def _team_of(app: App, matches: pl.DataFrame) -> dict[int, str]:
    """steamid -> the team name the player showed most often in these matches (as the demos name it)."""
    from stratmax.storage import catalog

    ids = matches["match_id"].to_list()
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            f"SELECT steamid, team_name, count(*) AS n FROM match_players WHERE match_id IN ({marks}) "  # noqa: S608
            "GROUP BY 1, 2 ORDER BY 1, 3 DESC",
            ids,
        ).fetchall()
    out: dict[int, str] = {}
    for sid, team, _n in rows:
        out.setdefault(int(sid), team or "?")
    return out


def _lb_tables(app: App, p: Preset, q: Query) -> dict[str, Any]:
    """The preset's player table and my active players' table (their own non-benchmark matches), cached."""
    from stratmax.services.myteam import MyTeamView
    from stratmax.storage import catalog

    db = app.layout.catalog
    import time

    key = (p.id, q.map_name, q.side, q.round_type, q.match_type, db.stat().st_mtime if db.exists() else 0)
    hit = _lb_cache.get(key)
    if hit and time.monotonic() - hit[0] < LB_CACHE_S:
        return hit[1]
    a = Analysis(app)
    kept, _left = _preset_matches(app, p, q.map_name)
    bq = Query(side=q.side, round_type=q.round_type, scope=f"benchmark:{p.id}")
    field = player_table(a, kept, bq) if kept.height else pl.DataFrame()
    actives = MyTeamView(app).current_actives()
    if not actives:
        raise AnalysisError("your roster has no active players yet (Teams > Roster)")
    own = a.matches(q)
    marks = ", ".join("?" for _ in actives)
    with catalog.read(app.layout, app.timeout) as con:
        theirs = {
            r[0]
            for r in con.execute(
                f"SELECT DISTINCT match_id FROM match_players WHERE steamid IN ({marks})",  # noqa: S608
                [int(s) for s in actives],
            ).fetchall()
        }
    own = own.filter(pl.col("match_id").is_in(sorted(theirs)))
    mine = player_table(a, own, q) if own.height else pl.DataFrame()
    if mine.height:
        mine = mine.filter(pl.col("steamid").cast(pl.Int64).is_in([int(s) for s in actives]))
    out = {
        "field": field,
        "field_matches": kept.height,
        "teams": _team_of(app, kept) if kept.height else {},
        "mine": mine,
        "own_matches": own.height,
    }
    _lb_cache[key] = (time.monotonic(), out)
    return out


def leaderboard(
    app: App,
    stat: str | None = None,
    preset: str | None = None,
    q: Query | None = None,
    min_rounds: int | None = None,
) -> dict[str, Any]:
    """My active players ranked among a benchmark preset's players: one stat in full (top, bottom, my players where
    they fall), or every stat as my players' places only. Default preset: the target division."""
    from stratmax.benchmarks import leaderboard as LB
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.teams import _names

    q = q or Query()
    if q.scope.startswith("benchmark"):
        raise AnalysisError("your players are measured on their own matches; the preset gives the benchmark field")
    presets = _presets(app)
    if preset is None:
        mt = MyTeamView(app).config.team
        preset = references(presets, mt.current_division, mt.target_division, mt.region)["target_division"]
        if preset is None:
            raise AnalysisError("no preset matches the target division in config/my_team.yaml; pick a preset")
    if preset not in presets:
        raise AnalysisError(f"no preset {preset!r}; presets: {', '.join(presets)}")
    kpis = {k.key: k for k in G.PLAYER_KPIS}
    if stat is not None and stat not in kpis:
        by_label = {k.label.lower(): k.key for k in G.PLAYER_KPIS}
        stat = by_label.get(stat.strip().lower(), stat)
        if stat not in kpis:
            raise AnalysisError(f"stat must be one of {', '.join(kpis)}, not {stat!r}")
    p = presets[preset]
    a = Analysis(app)
    t = _lb_tables(app, p, q)
    if t["field"].height == 0:
        where = f" on {norm_map(q.map_name)}" if q.map_name else ""
        raise AnalysisError(
            f"no stored benchmark demos of {p.name}{where} pass the preset's rules: the leaderboard needs them "
            "(Benchmarks > Want-list)"
        )
    conf = a.cfg.confidence
    field_rows = t["field"].to_dicts()
    mine_rows = t["mine"].to_dicts() if t["mine"].height else []
    mine_ids = {int(r["steamid"]) for r in mine_rows}
    field_rows = [r for r in field_rows if int(r["steamid"]) not in mine_ids]  # my players are never in the field
    names = _names(a, sorted({int(r["steamid"]) for r in field_rows + mine_rows}))
    floor = max(p.min_player_rounds, a.cfg.leaderboard.min_rounds if min_rounds is None else int(min_rounds))

    def rows_for(k, rows, team=False):
        out = []
        for r in rows:
            v = r.get(k.key)
            sid = int(r["steamid"])
            row = {
                "steamid": str(sid),
                "name": names.get(sid) or str(sid),
                "value": None if v is None else round(float(v), 2),
                "n": int(r.get(k.n_col) or 0),
                "rounds": int(r.get("rounds") or 0),
            }
            if team:
                row["team"] = t["teams"].get(sid, "?")
            out.append(row)
        return out

    def one(k):
        b = LB.board(
            rows_for(k, field_rows, True),
            rows_for(k, mine_rows),
            k.higher_is_better,
            floor,
            getattr(conf, k.kind).level,
        )
        return {"stat": k.key, "label": k.label, "higher_is_better": k.higher_is_better, **b}

    body: dict[str, Any] = {
        "preset": {"id": p.id, "name": p.name, "matches": t["field_matches"]},
        "min_rounds": floor,
        "your_matches": t["own_matches"],
    }

    def row_out(r):
        if "gap" in r:
            return {"rank": "...", "name": f"{r['gap']} more player{'s' if r['gap'] > 1 else ''}"}
        return {
            "rank": r["rank"],
            "name": r["name"],
            "team": r["team"],
            "value": r["value"],
            "n": r["n"],
            "confidence": r["confidence"],
            "yours": r["mine"],
        }

    if stat:
        b = one(kpis[stat])
        b["rows"] = [row_out(r) for r in b["rows"]]
        body["board"] = b
    else:
        # one row per stat, one column per player of mine: "rank of N (value)"
        body["stats"], skipped = [], []
        for k in G.PLAYER_KPIS:
            b = one(k)
            row = {"stat": k.label, "field": b["field"], "median": b["median"], "best": b["best"]}
            for m in b["mine"]:
                row[m["name"]] = f"{m['rank']} of {m['of']} ({m['value']:g}, n {m['n']})"
            body["stats"].append(row)
            skipped += [f"{m['name']} on {k.label}: {m['why']}" for m in b["not_ranked"]]
        body["not_ranked"] = skipped
    notes = [
        f"the field: every player in {p.name}'s benchmark demos with at least {floor} rounds (config/analysis.yaml "
        "leaderboard, or the preset's own minimum if higher); your "
        "players are measured on their own matches (benchmark demos never count for them) and placed in that field",
        "rank 1 = best (for deaths per round, fewest); grade = share of the field beaten (0-100)",
    ]
    if t["field_matches"] < MIN_MATCHES:
        notes.append(f"thin: only {t['field_matches']} benchmark matches; treat ranks as rough")
    if not stat:
        notes.append("pass a stat to see the whole board (top, bottom and your players where they fall)")
    return {
        "scope": "my players vs " + f"benchmark:{p.id}",
        "filters": q.as_dict(),
        "sample": {"benchmark_matches": t["field_matches"], "your_matches": t["own_matches"]},
        **body,
        "notes": notes,
    }


# --- presets ---------------------------------------------------------------------------------------------------------


def list_presets(app: App) -> dict[str, Any]:
    from stratmax.services.myteam import MyTeamView

    presets = _presets(app)
    mt = MyTeamView(app).config.team
    roles = {v: k for k, v in references(presets, mt.current_division, mt.target_division, mt.region).items() if v}
    items = []
    for p in presets.values():
        kept, left = _preset_matches(app, p, None)
        items.append(
            {
                "id": p.id,
                "name": p.name,
                "tier": p.tier,
                "division": p.division,
                "region": p.region,
                "source": p.source,
                "your_reference": REF_LABELS.get(roles.get(p.id, "")),
                "matches_tagged": kept.height + left.height,
                "matches_counted": kept.height,
                "by_map": dict(kept.group_by("map_name").len().sort("map_name").rows()) if kept.height else {},
            }
        )
    return {"presets": items, "notes": ["tag a match with scope benchmark:<id> to add it to a preset"]}


def preset_status(app: App, preset: str) -> dict[str, Any]:
    presets = _presets(app)
    if preset not in presets:
        raise AnalysisError(f"no preset {preset!r}; presets: {', '.join(presets)}")
    p = presets[preset]
    kept, left = _preset_matches(app, p, None)
    maps = []
    for (m,), g in kept.group_by(["map_name"]) if kept.height else []:
        teams = sorted({t for t in g["team_a_name"].to_list() + g["team_b_name"].to_list() if t})
        maps.append(
            {
                "map": m,
                "matches": g.height,
                "teams": teams,
                "thin": g.height < MIN_MATCHES,
                "newest": str(g["played_at"].max()) if g["played_at"].drop_nulls().len() else None,
            }
        )
    return {
        "preset": {"id": p.id, "name": p.name, "tier": p.tier, "division": p.division, "region": p.region},
        "rules": {
            "max_age_days": p.max_age_days,
            "max_maps_per_team_per_map": p.max_maps_per_team_per_map,
            "patch_cutoff": p.patch_cutoff.isoformat() if p.patch_cutoff else None,
            "teams": list(p.teams) or "all",
            "min_player_rounds": p.min_player_rounds,
        },
        "by_map": sorted(maps, key=lambda r: (-r["matches"], r["map"])),
        "left_out": [
            {"match_id": r["match_id"], "map": r["map_name"], "reason": r["reason"]}
            for r in left.sort("map_name", "match_id").to_dicts()
        ],
        "notes": [
            f"a map is thin with fewer than {MIN_MATCHES} matches",
            "left-out matches stay stored; they are only not counted under the current rules",
        ],
    }


__all__ = [
    "compare_to_tier",
    "gap_report",
    "leaderboard",
    "list_presets",
    "player_table",
    "preset_status",
    "team_table",
]
