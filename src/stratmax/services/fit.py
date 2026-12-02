"""Fit report: a watched player against the lineup they would join (Phase 7b, D-099). Never a single score."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from stratmax.analytics import fit as F
from stratmax.analytics import stats, timings
from stratmax.analytics.buys import team_drops
from stratmax.benchmarks.presets import load_presets, references
from stratmax.ingest.pipeline import ScopeTag
from stratmax.queries.load import MatchFilter, grenade_throws, load_frames, norm_map, select_matches
from stratmax.services import prospects as P
from stratmax.services.analysis import STAT_TABLES, Analysis, AnalysisError, Query, _positions
from stratmax.services.core import App, NotFound, ingest_paths
from stratmax.services.myteam import MyTeamView
from stratmax.storage import catalog

KPIS = (
    "sm_rating",
    "adr",
    "kast",
    "opening_share",
    "opening_win_pct",
    "trade_kills_per_round",
    "flashes_per_round",
    "flash_assists_per_round",
    "utility_damage_per_round",
)
SAVE_BUYS = ("full_eco", "semi_eco")


def _presets_of(app: App, ids: list[str]) -> dict[str, list[str]]:
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            f"SELECT match_id, preset_id FROM match_scopes WHERE scope = 'benchmark' AND match_id IN ({marks})",  # noqa: S608
            ids,
        ).fetchall()
    out: dict[str, list[str]] = {}
    for m, p in rows:
        out.setdefault(m, []).append(p)
    return out


def _kpi_rows(a: Analysis, facts: pl.DataFrame) -> dict[int, dict[str, Any]]:
    if facts.height == 0:
        return {}
    agg = stats.aggregate(facts, a.cfg.rating).with_columns(
        opening_share=pl.col("opening_attempts") / pl.col("rounds"),
        trade_kills_per_round=pl.col("trade_kills") / pl.col("rounds"),
        flashes_per_round=pl.col("flashes_thrown") / pl.col("rounds"),
        flash_assists_per_round=pl.col("flash_assists") / pl.col("rounds"),
    )
    return {int(r["steamid"]): r for r in agg.to_dicts()}


def _why(exc: AnalysisError) -> str:
    return f"needs matches that aren't benchmark demos ({exc})"


def _level(a: Analysis, who: str, map_name: str | None) -> dict[str, Any]:
    """Grades against the divisions, from the player's own non-benchmark matches."""
    from stratmax.services.benchmarks import compare_to_tier

    try:
        res = compare_to_tier(a.app, who, Query(map_name=map_name))
    except AnalysisError as exc:
        return {"missing": _why(exc)}
    out: dict[str, Any] = {"sample": res["sample"], "references_used": res["references_used"], "kpis": []}
    for k in res["kpis"]:
        refs = {
            label: {x: r.get(x) for x in ("grade", "median", "n", "thin") if r.get(x) is not None}
            for label, r in k["references"].items()
            if "missing" not in r
        }
        out["kpis"].append({"kpi": k["label"], "value": k["value"], "n": k["n"], "confidence": k["confidence"], **refs})
    return out


def _pressure(a: Analysis, who: str, map_name: str | None) -> dict[str, Any]:
    """Only the written observations: never the player's notes."""
    from stratmax.services.pressure import pressure_report

    try:
        res = pressure_report(a.app, who, Query(map_name=map_name))
    except AnalysisError as exc:
        return {"missing": _why(exc)}
    return {
        "rounds": res["rounds"],
        "confidence": res["confidence"],
        "observations": res["observations"],
        "clutches": res["situations"].get("clutch", {}).get("clutches"),
    }


def fit_report(
    app: App,
    player: str,
    replacing: str | None = None,
    map_name: str | None = None,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
    full: bool = True,
) -> dict[str, Any]:
    """The fit report. `only`/`exclude` limit the prospect's matches and full=False leaves out pressure and grades
    (both used by the trial report)."""
    a = Analysis(app)
    sid, name = P.resolve(app, player)
    watch = P.watched(app)
    if sid not in watch:
        raise AnalysisError(
            f"{name or sid} is not on your watchlist; full profiles are only built for watched players "
            "(add_prospect / `stratmax prospects add`)"
        )
    entry, name = watch[sid], watch[sid]["name"] or name
    view = MyTeamView(app)
    actives = [s for s in view.current_actives() if s != sid]
    names = {int(s): n for s, n in view.entries().select("steamid", "name").iter_rows()}
    rid = None
    if replacing:
        rid, rname = a.resolve_player(replacing)
        if rid not in actives:
            raise AnalysisError(f"{rname} is not one of your current players, so there is nobody to replace")
    joining = [s for s in actives if s != rid]
    mp = norm_map(map_name) if map_name else None
    seen = [r for r in P.appearances(app, [sid]) if not mp or r["map"] == mp]
    if only is not None:
        seen = [r for r in seen if r["match_id"] in only]
    if exclude:
        seen = [r for r in seen if r["match_id"] not in exclude]
    if not seen:
        raise AnalysisError(f"no stored match has {name or sid}" + (f" on {mp}" if mp else "") + "; add demos first")
    preset_ids = _presets_of(app, [r["match_id"] for r in seen])
    for r in seen:
        r["presets"] = preset_ids.get(r["match_id"], [])

    # The lineup is measured on its own non-benchmark matches; the prospect on every match they are in.
    own = select_matches(app.layout, MatchFilter(map_name=mp), app.timeout)
    pairs = view.pairs(own) if own.height else pl.DataFrame(schema={"match_id": pl.String, "team_key": pl.String})
    ids = list(dict.fromkeys([*(r["match_id"] for r in seen), *pairs["match_id"].to_list()]))
    ms = select_matches(app.layout, MatchFilter(scope="all", match_ids=tuple(ids)), app.timeout)
    fr = load_frames(app.layout, ms, (*STAT_TABLES, "positions"), app.timeout)
    facts = a.facts(fr)
    everyone = [sid, *actives]
    pid_matches = [r["match_id"] for r in seen]
    keep = pl.concat(
        [
            fr.player_rounds.filter((pl.col("steamid") == sid) & pl.col("match_id").is_in(pid_matches)),
            fr.player_rounds.filter(pl.col("steamid").is_in(actives)).join(pairs, on=["match_id", "team_key"]),
        ]
    ).select("match_id", "round_num", "steamid")
    key = ["match_id", "round_num", "steamid"]
    f = facts.join(keep, on=key)
    mine, theirs = f.filter(pl.col("steamid") == sid), f.filter(pl.col("steamid") != sid)
    if mine.height == 0:
        raise AnalysisError(f"{name or sid} has no counted rounds in these matches")
    c, conf = a.cfg.fit, a.cfg.confidence
    rl, ev = conf.rounds.level, conf.events.level
    few = conf.rounds.insufficient_below
    enough = lambda n: n >= few  # noqa: E731
    label = lambda s: names.get(s) or (name if s == sid else str(s))  # noqa: E731

    # --- positions, roles
    zs, zm = _positions(a, fr, None)
    zs = zs.join(keep, on=key) if zs.height else zs
    setups = pl.DataFrame()
    if zs.height:
        setups = (
            zs.filter((pl.col("seconds") >= a.cfg.timings.setup_seconds) & pl.col("zone").is_not_null())
            .sort("tick")
            .group_by(*key, maintain_order=True)
            .first()
            .select(*key, "map_name", "side", "zone")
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
    flashes = live.filter(pl.col("type") == "flashbang").group_by(key).agg(thrown=pl.len())
    from stratmax.services.economy import _loadouts

    loads, transfers, ends = _loadouts(app, fr)
    prim = loads.select(*key, "primary")
    alone = F.alone_shares(fr.tables["positions"], fr.player_rounds, fr.rounds, a.cfg.duels.alone_range)
    cast = [pl.col("round_num").cast(pl.Int32), pl.col("steamid").cast(pl.UInt64)]
    ev_rows = F.role_evidence(
        f.with_columns(cast),
        prim.with_columns(cast),
        alone.with_columns(cast) if alone.height else alone,
        setups.with_columns(cast) if setups.height else setups,
        flashes.with_columns(cast),
    )
    roles: dict[str, Any] = {}
    labels: dict[str, list[str]] = {}
    lineup_roles: dict[str, dict[str, list[str]]] = {"CT": {}, "T": {}}
    for e in ev_rows:
        got = F.role_labels(e, c, few)
        if e["steamid"] == sid:
            labels[e["side"]] = [x["role"] for x in got]
            roles[e["side"]] = {
                "labels": got,
                "evidence": {
                    k: round(v, 3) if isinstance(v, float) else v for k, v in e.items() if k not in ("steamid", "side")
                },
                "confidence": rl(e["rounds"]),
            }
        elif e["steamid"] in joining:
            lineup_roles[e["side"]][label(e["steamid"])] = [x["role"] for x in got]
    missing = {
        side: [
            r
            for r in F.ROLE_MEANING
            if not any(r in v for v in lineup_roles[side].values())
            and not (r == "lurker" and side == "CT")
            and not (r in ("anchor", "rotator") and side == "T")
        ]
        for side in ("CT", "T")
    }
    role_part = {
        "player": roles,
        "lineup": lineup_roles,
        "not_shown_by_lineup": missing,
        "fills": {s: [r for r in labels.get(s, []) if r in missing[s]] for s in ("CT", "T")},
        "already_covered": {s: [r for r in labels.get(s, []) if r not in missing[s]] for s in ("CT", "T")},
        "role_considered": entry["role"],
        "meaning": F.ROLE_MEANING,
        "reading": "labels are provisional thresholds (config/analysis.yaml, fit); a player can have several or none",
    }
    if rid:
        role_part["replaced_player"] = {
            e["side"]: [x["role"] for x in F.role_labels(e, c, few)] for e in ev_rows if e["steamid"] == rid
        }

    # --- maps
    pool = view.config.team.map_pool
    maps = []
    for m in [x for x in pool if not mp or x == mp] + [x for x in sorted({r["map"] for r in seen}) if x not in pool]:
        g = mine.filter(pl.col("map_name") == m)
        row = _kpi_rows(a, g).get(sid, {})
        maps.append(
            {
                "map": m,
                "in_our_pool": m in pool,
                "rounds": g.height,
                "matches": g["match_id"].n_unique(),
                "confidence": rl(g.height),
                "sm_rating": round(float(row["sm_rating"]), 2) if row else None,
                "adr": round(float(row["adr"]), 1) if row else None,
            }
        )

    # --- position overlap
    overlaps, open_spots = [], []
    if setups.height:
        sh = F.position_shares(setups)
        for m, side in sorted(sh.filter(pl.col("steamid") == sid).select("map_name", "side").unique().rows()):
            zone_names = {v["zone"]: v.get("name", v["zone"]) for v in zm[m].places.values()}
            zone_names |= {x.zone: x.name for x in zm[m].polygons}
            for other in actives:
                o = F.overlap(sh, sid, other, m, side)
                if o:
                    o["shared_zones"] = [zone_names.get(z, z) for z in o["shared_zones"]]
                    n = min(o["n"], o["n_other"])
                    overlaps.append(
                        {
                            "map": m,
                            "side": side,
                            "with": label(other),
                            "replaced": other == rid,
                            **o,
                            "confidence": rl(n),
                        }
                    )
            total = int(
                sh.filter((pl.col("steamid") == sid) & (pl.col("map_name") == m) & (pl.col("side") == side))[
                    "of_rounds"
                ][0]
            )
            for z in F.open_zones(sh, sid, joining, m, side, c.open_zone_from, c.open_zone_others_below):
                open_spots.append(
                    {"map": m, "side": side, **z, "zone": zone_names.get(z["zone"], z["zone"]), "confidence": rl(total)}
                )
    conflicts = [
        o
        for o in overlaps
        if not o["replaced"] and o["overlap"] >= c.conflict_overlap and o["confidence"] != "insufficient"
    ]

    # --- tempo
    fc = timings.first_contacts(fr.tables["damages"], fr.player_rounds, fr.rounds, fr.tick_rates).join(keep, on=key)
    fc = fc.join(fr.player_rounds.select(*key, "side"), on=key)
    first = timings.first_throws(live.join(keep, on=key), ["steamid"]).join(
        fr.player_rounds.select(*key, "side"), on=key
    )
    tempo: dict[str, Any] = {}
    for side in ("CT", "T"):
        rows = {}
        for s in everyone:
            x = fc.filter((pl.col("steamid") == s) & (pl.col("side") == side))
            y = first.filter((pl.col("steamid") == s) & (pl.col("side") == side) & (pl.col("type") == "flashbang"))
            if x.height:
                rows[s] = {
                    "first_contact_s": x["first_contact_s"].median(),
                    "first_flash_s": y["seconds"].median() if y.height else None,
                    "in_teams_first_contact": float(x["team_first_contact"].mean()),
                }
        n = fc.filter((pl.col("steamid") == sid) & (pl.col("side") == side)).height
        tempo[side] = {
            "n": n,
            "confidence": conf.timings.level(n),
            **F.compare_rows(rows, sid, joining, ["first_contact_s", "first_flash_s", "in_teams_first_contact"]),
        }

    # --- utility and economy
    kpi = _kpi_rows(a, f)
    n = mine.height
    per_type = {}
    for ty in ("flashbang", "smoke", "he", "molotov"):
        cnt = live.filter(pl.col("type") == ty).join(keep, on=key).group_by("steamid").len()
        got = dict(cnt.iter_rows())
        rows = {s: {ty: got.get(s, 0) / kpi[s]["rounds"]} for s in everyone if s in kpi}
        per_type[ty] = F.compare_rows(rows, sid, joining, [ty])[ty]
    utility = {
        "n": n,
        "confidence": rl(n),
        "thrown_per_round": per_type,
        **F.compare_rows(kpi, sid, joining, ["utility_damage_per_round", "flash_assists_per_round"]),
    }
    held = fr.player_rounds.select(*key, "team_key", "equip_value_freeze_end").join(keep, on=key)
    held = held.join(a.buy_types(fr), on=["match_id", "round_num", "team_key"], how="left")
    bought_from = a.buy_settings.full.player_bought_from
    eco_rows, eco_n = {}, 0
    for s in everyone:
        e = held.filter((pl.col("steamid") == s) & pl.col("buy_type").is_in(SAVE_BUYS))
        if s == sid:
            eco_n = e.height
        if e.height:
            eco_rows[s] = {"well_armed_in_team_saves": float((e["equip_value_freeze_end"] >= bought_from).mean())}
    from stratmax.settings.gamedata import load_price_table

    drops = team_drops(
        transfers, fr.player_rounds.select(*key, "team_key"), ends, load_price_table(app.settings.config_dir).slots
    )
    rounds_of = {s: kpi[s]["rounds"] for s in everyone if s in kpi}
    drop_rows = {}
    for s, total in rounds_of.items():
        k = keep.filter(pl.col("steamid") == s).select("match_id", "round_num")
        d = drops.join(k, on=["match_id", "round_num"])
        drop_rows[s] = {
            "drops_given_per_100_rounds": d.filter(pl.col("giver") == s).height / total * 100,
            "drops_received_per_100_rounds": d.filter(pl.col("receiver") == s).height / total * 100,
        }
    economy = {
        "rounds_when_team_saved": {"n": eco_n, "confidence": ev(eco_n)},
        **F.compare_rows(eco_rows, sid, joining, ["well_armed_in_team_saves"]),
        "drops": {
            "n": n,
            "confidence": rl(n),
            **F.compare_rows(drop_rows, sid, joining, ["drops_given_per_100_rounds", "drops_received_per_100_rounds"]),
        },
    }

    # --- consistency, level, replacement, shared history
    pm = stats.aggregate(mine, a.cfg.rating, ("match_id",)).filter(pl.col("rounds") >= c.min_match_rounds)
    cons = F.consistency(pm)
    cons["reading"] = (
        f"SM rating per match, matches with at least {c.min_match_rounds} rounds; match dates are file times"
    )
    presets = load_presets(app.settings.config_dir)
    team = view.config.team
    refs = references(presets, team.current_division, team.target_division, team.region)
    level = {
        "where_the_rounds_come_from": F.level_mix(seen, team.current_division, {k: v.name for k, v in presets.items()}),
        "grades": _level(a, str(sid), mp) if full else {"missing": "not part of this report"},
        "reading": "stats from different levels are shown apart and never converted: inside a division every kill is "
        "also a death, so its averages don't show how hard it is. Grades use only the non-benchmark matches",
    }
    if refs.get("current_division") and not level["grades"].get("missing"):
        used = level["grades"]["references_used"].get("current_division", {})
        if used.get("missing"):
            level["current_division_missing"] = used["missing"]
    replacement = None
    if rid:
        both = []
        for m, side in sorted(mine.select("map_name", "side").unique().rows()):
            x = mine.filter((pl.col("map_name") == m) & (pl.col("side") == side))
            y = theirs.filter((pl.col("steamid") == rid) & (pl.col("map_name") == m) & (pl.col("side") == side))
            if x.height and y.height:
                rx, ry = _kpi_rows(a, x)[sid], _kpi_rows(a, y)[rid]
                both.append(
                    {
                        "map": m,
                        "side": side,
                        "n": x.height,
                        "n_replaced": y.height,
                        "confidence": rl(min(x.height, y.height)),
                        "kpis": {
                            k: {
                                "player": None if rx[k] is None else round(float(rx[k]), 2),
                                "replaced": None if ry[k] is None else round(float(ry[k]), 2),
                            }
                            for k in KPIS
                        },
                    }
                )
        replacement = {
            "replaced": label(rid),
            "same_maps_and_sides": both,
            "reading": "different matches and opponents: read differences as hints",
        }
    shared = P.shared_history(app, str(sid), map_name)

    # --- summary and open questions, in words and with n
    fits, concerns, questions = [], [], []
    for side in ("CT", "T"):
        for r in role_part["fills"][side]:
            rounds = roles[side]["evidence"]["rounds"]
            also = rid and r in role_part["replaced_player"].get(side, [])
            fits.append(
                f"{side}: shows {r} (n={rounds}, {rl(rounds)}), which none of the others shows"
                + (f"; {label(rid)} shows it too" if also else "")
            )
    for o in open_spots:
        if o["confidence"] != "insufficient":
            fits.append(
                f"{o['map']} {o['side']}: sets up at {o['zone']} in {o['share']:.0%} of rounds ({o['rounds']} times, "
                f"{o['confidence']}), a spot the others rarely hold"
            )
    for o in conflicts:
        concerns.append(
            f"{o['map']} {o['side']}: overlaps {o['overlap']:.0%} with {o['with']} "
            f"(n={o['n']} and {o['n_other']}, {o['confidence']})"
        )
    if entry["role"] and entry["role"] not in {r for v in labels.values() for r in v}:
        questions.append(f"the demos don't show them as {entry['role']}, the role you have in mind")
    thin_maps = [m["map"] for m in maps if m["in_our_pool"] and not enough(m["rounds"])]
    if thin_maps:
        questions.append("too few rounds to judge on: " + ", ".join(thin_maps))
    if shared["sample"]["confidence"] == "insufficient":
        questions.append("hardly any rounds together with your players")
    if all(x["level"].startswith("unknown") for x in level["where_the_rounds_come_from"]):
        questions.append("the competition level of these demos is unknown")
    different = []
    for side in ("CT", "T"):
        different += F.outside_lineup(
            tempo[side],
            {
                "first_contact_s": f"{side} first contact (seconds, median)",
                "first_flash_s": f"{side} first flash (seconds, median)",
                "in_teams_first_contact": f"{side} share of rounds in the team's first contact",
            },
            tempo[side]["confidence"],
            tempo[side]["n"],
        )
    grenades = {"flashbang": "flashes", "smoke": "smokes", "he": "HE grenades", "molotov": "molotovs"}
    different += F.outside_lineup(
        {**per_type, **utility},
        {
            **{k: f"{v} per round" for k, v in grenades.items()},
            "utility_damage_per_round": "utility damage per round",
            "flash_assists_per_round": "flash assists per round",
        },
        utility["confidence"],
        n,
    )
    different += F.outside_lineup(
        economy["drops"],
        {
            "drops_given_per_100_rounds": "weapons dropped for teammates per 100 rounds",
            "drops_received_per_100_rounds": "weapons received from teammates per 100 rounds",
        },
        economy["drops"]["confidence"],
        n,
    )
    used_ids = set(mine["match_id"].unique().to_list())
    return {
        "player": {"steamid": str(sid), "name": name},
        "considered_for": {"role": entry["role"], "slot": entry["slot"], "reason": entry["reason"]},
        "replacing": label(rid) if rid else None,
        "lineup": [label(s) for s in joining],
        "map": mp,
        "sample": {
            "rounds": n,
            "matches": len(used_ids),
            "match_ids": sorted(used_ids),
            "confidence": rl(n),
            "by_context": P._summary([r for r in seen if r["match_id"] in used_ids])["by_context"],
        },
        "summary": {
            "points_for": fits,
            "points_against": concerns,
            "different_from_lineup": different,
            "open_questions": questions,
        },
        "numbers": {
            k: {
                "value": None if kpi[sid][k] is None else round(float(kpi[sid][k]), 2),
                "n": int(kpi[sid]["opening_attempts"]) if k == "opening_win_pct" else n,
                "confidence": ev(int(kpi[sid]["opening_attempts"])) if k == "opening_win_pct" else rl(n),
            }
            for k in KPIS
        },
        "role_fit": role_part,
        "map_pool": maps,
        "positions": {"overlaps": overlaps, "open_spots": open_spots, "conflict_from": c.conflict_overlap},
        "tempo": tempo,
        "utility": utility,
        "economy": economy,
        "pressure": _pressure(a, str(sid), mp) if full else {"missing": "not part of this report"},
        "consistency": cons,
        "level": level,
        "replacement": replacement,
        "shared_history": {k: shared[k] for k in ("sample", "teammates", "notes")},
        "cannot_be_seen_in_demos": F.CANT_SHOW,
        "trial_plan": F.trial_plan(
            entry["role"],
            entry["slot"],
            [m for m in maps if m["in_our_pool"]],
            conflicts,
            labels,
            shared["sample"]["rounds"],
            enough,
        ),
        "notes": [
            "there is no overall score on purpose; read each part with its n and confidence",
            "the lineup is measured on your own matches; the prospect on every stored match they are in",
            "everything is an observation, not a cause; describe people with gameplay observations only",
        ],
    }


def evaluate_player(
    app: App, player: str, demos: list[str] | None = None, replacing: str | None = None, map_name: str | None = None
) -> dict[str, Any]:
    """Store the given demos (tagged prospect), then the fit report."""
    reports = []
    if demos:
        sid, _ = P.resolve(app, player)
        if sid not in P.watched(app):
            raise AnalysisError("add the player to the watchlist first (add_prospect / `stratmax prospects add`)")
        reports = ingest_paths(app, [Path(d.strip().strip('"')) for d in demos], [ScopeTag("prospect")])
    res = fit_report(app, player, replacing, map_name)
    if reports:
        res["stored_demos"] = [
            {
                "source": r["source"],
                "error": r["error"],
                "files": [
                    {"status": x["status"], "match_id": x["match_id"], "tags": x.get("tags", [])} for x in r["files"]
                ],
            }
            for r in reports
        ]
    return res


__all__ = ["NotFound", "evaluate_player", "fit_report"]
