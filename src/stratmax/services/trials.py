"""Trial report: a watched player's trial matches against the usual lineup and the fit report (Phase 7c, D-100)."""

from __future__ import annotations

from typing import Any

import polars as pl

from stratmax.analytics import stats
from stratmax.analytics import trial as T
from stratmax.queries.load import MatchFilter, load_frames, norm_map, select_matches
from stratmax.roster import recognition as R
from stratmax.services import prospects as P
from stratmax.services.analysis import STAT_TABLES, Analysis, AnalysisError
from stratmax.services.core import App
from stratmax.services.fit import fit_report
from stratmax.services.myteam import MyTeamView


def _wins(f: pl.DataFrame, level) -> dict[str, Any]:
    r = f.unique(["match_id", "round_num"])
    n, won = r.height, int(r["won_round"].sum())
    return {"n": n, "won": won, "win_pct": round(won / n * 100, 1) if n else None, "confidence": level(n)}


def _team_block(a: Analysis, f: pl.DataFrame) -> dict[str, Any]:
    t = a.aggregate_team(f)
    return {"round_wins": _wins(f, a.cfg.confidence.rounds.level), **t}


def trial_report(app: App, player: str, replacing: str | None = None, map_name: str | None = None) -> dict[str, Any]:
    a = Analysis(app)
    sid, name = P.resolve(app, player)
    watch = P.watched(app)
    if sid not in watch:
        raise AnalysisError(f"{name or sid} is not on your watchlist (add_prospect / `stratmax prospects add`)")
    name = watch[sid]["name"] or name
    mp = norm_map(map_name) if map_name else None
    trial_ids = [m for m in P.trial_matches(app, sid) if not mp or m["map"] == mp]
    if not trial_ids:
        raise AnalysisError(
            f"no trial matches with {name or sid}" + (f" on {mp}" if mp else "") + ": tag the matches they played with "
            "your team as trial (menu 1.10 / `stratmax scope add MATCH trial`)"
        )
    ids = {m["match_id"] for m in trial_ids}
    view = MyTeamView(app)
    names = {int(s): n for s, n in view.entries().select("steamid", "name").iter_rows()}
    actives = [s for s in view.current_actives() if s != sid]
    maps = sorted({m["map"] for m in trial_ids})

    # Team: rounds with the prospect in the trial matches, against rounds of the usual lineup on the same maps.
    own = select_matches(app.layout, MatchFilter(), app.timeout)
    own = own.filter(pl.col("map_name").is_in(maps))
    pairs = view.pairs(own)
    used = own.filter(pl.col("match_id").is_in(pairs["match_id"].unique().to_list()))
    fr = load_frames(app.layout, used, STAT_TABLES, app.timeout)
    lr = R.lineups(fr.player_rounds, pairs)
    trial_rounds = R.rounds_with(lr, [sid]).filter(pl.col("match_id").is_in(list(ids)))
    usual_rounds = lr.filter(pl.col("lineup").list.eval(pl.element().is_in(actives)).list.all()).select(
        "match_id", "round_num"
    )
    facts = a.facts(fr).join(pairs, on=["match_id", "team_key"])
    ft = facts.join(trial_rounds, on=["match_id", "round_num"])
    fu = facts.join(usual_rounds, on=["match_id", "round_num"])
    if ft.height == 0:
        raise AnalysisError(f"{name or sid} has no counted rounds in the trial matches")
    limits = a.cfg.pressure.observe_differences
    rl = a.cfg.confidence.rounds.level
    by_map, observations = [], []
    for m in maps:
        for side in ("CT", "T"):
            x = ft.filter((pl.col("map_name") == m) & (pl.col("side") == side))
            y = fu.filter((pl.col("map_name") == m) & (pl.col("side") == side))
            if not x.height:
                continue
            row: dict[str, Any] = {"map": m, "side": side, "trial": _team_block(a, x)}
            row["usual"] = _team_block(a, y) if y.height else None
            if y.height:
                observations += T.team_differences(row["trial"], row["usual"], limits, f"{m} {side}")
            by_map.append(row)
    overall = {"trial": _team_block(a, ft), "usual": _team_block(a, fu) if fu.height else None}
    if fu.height:
        observations = T.team_differences(overall["trial"], overall["usual"], limits, "all trial maps") + observations

    mates = []
    for s in actives:
        x, y = ft.filter(pl.col("steamid") == s), fu.filter(pl.col("steamid") == s)
        if not x.height or not y.height:
            continue
        rx, ry = (stats.aggregate(z, a.cfg.rating).row(0, named=True) for z in (x, y))
        mates.append(
            {
                "player": names.get(s),
                "n_trial": x.height,
                "n_usual": y.height,
                "confidence": rl(min(x.height, y.height)),
                "sm_rating": {"trial": round(float(rx["sm_rating"]), 2), "usual": round(float(ry["sm_rating"]), 2)},
                "adr": {"trial": round(float(rx["adr"]), 1), "usual": round(float(ry["adr"]), 1)},
            }
        )

    # The fit report without the trial matches, next to the same numbers from the trial alone.
    during = fit_report(app, str(sid), replacing, map_name, only=ids, full=False)
    try:
        before = fit_report(app, str(sid), replacing, map_name, exclude=ids, full=False)
    except AnalysisError as exc:
        expected: dict[str, Any] = {
            "missing": f"the fit report can't be checked: there are no other matches of this player ({exc})"
        }
    else:
        expected = {
            "rounds_before": before["sample"]["rounds"],
            "confidence_before": before["sample"]["confidence"],
            "roles": T.roles_check(before["role_fit"]["player"], during["role_fit"]["player"]),
            "numbers": T.numbers_check(before["numbers"], during["numbers"], limits),
            "conflicts": T.overlap_check(
                before["positions"]["overlaps"], during["positions"]["overlaps"], a.cfg.fit.conflict_overlap
            ),
        }
    n = ft.select("match_id", "round_num").n_unique()
    types = sorted({m["match_type"] for m in trial_ids})
    return {
        "player": {"steamid": str(sid), "name": name},
        "considered_for": {k: watch[sid][k] for k in ("role", "slot")},
        "sample": {"rounds": n, "matches": len(ids), "match_ids": sorted(ids), "confidence": rl(n)},
        "trial_matches": trial_ids,
        "team": {"overall": overall, "by_map_and_side": by_map, "observations": observations},
        "your_players": mates,
        "fit_report_check": expected,
        "still_open": during["trial_plan"],
        "cannot_be_seen_in_demos": during["cannot_be_seen_in_demos"],
        "notes": [
            "trial rounds = rounds with this player on your team in matches marked trial; usual = rounds with only "
            "your current players, same maps",
            f"match types in the trial: {', '.join(types)}; scrims and officials aren't played alike",
            "a difference is only written out when it is large and neither side is thin; it is an observation, not a "
            "cause, and opponents differ",
            "the fit report check leaves the trial matches out, so it compares what was known before with the trial",
        ],
    }
