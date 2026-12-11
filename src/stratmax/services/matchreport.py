"""Match report (Phase 15, D-145): one stored match on one page, and as a PDF.

Score flow by round, swing rounds (with why), each player's line, buys and economy (buy types both sides, win % by
buy type, our failed buys), the flagged moments of the match and the strat board plays recognised in it. Everything
comes from stored tables through the services the reports already use; notes are never read. Benchmark matches can
be opened too (the report is about that match only and never mixes it into other numbers).
"""

from __future__ import annotations

import logging
import time
from typing import Any

import polars as pl

from stratmax.analytics import matchflow as MF
from stratmax.queries.load import MatchFilter, load_frames, select_matches
from stratmax.services.analysis import STAT_TABLES, Analysis, AnalysisError, Query
from stratmax.services.core import App, resolve_match_id
from stratmax.storage import catalog

log = logging.getLogger("stratmax.matchreport")
CACHE_S = 600
_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}


def _safe(what: str, fn, default=None):
    try:
        return fn()
    except (AnalysisError, ValueError, KeyError) as exc:
        log.info("match report: %s unavailable: %s", what, exc)
        return {"missing": str(exc)} if default is None else default


def match_report(app: App, match: str, include_private_plays: bool = False) -> dict[str, Any]:
    """The report of one match. Kept for a few minutes (and worked out again after any change to stored matches)."""
    mid = resolve_match_id(app, match)
    db = app.layout.catalog
    key = (mid, include_private_plays, db.stat().st_mtime if db.exists() else 0)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    out = _report(app, mid, include_private_plays)
    _cache[key] = (time.monotonic(), out)
    return out


def _report(app: App, mid: str, include_private_plays: bool) -> dict[str, Any]:
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.teams import team_body

    a = Analysis(app)
    matches = select_matches(app.layout, MatchFilter(scope="all", match_ids=(mid,)), app.timeout)
    if matches.height == 0:
        raise AnalysisError(f"no stored match {mid}")
    m = matches.row(0, named=True)
    fr = load_frames(app.layout, matches, STAT_TABLES, app.timeout)
    with catalog.read(app.layout, app.timeout) as con:
        teams = {
            r[0]: r[1]
            for r in con.execute("SELECT team_key, team_name FROM match_teams WHERE match_id = ?", [mid]).fetchall()
        }
        fc = (
            con.execute("SELECT faceit_url, competition_name FROM faceit_matches WHERE match_id = ?", [mid]).fetchall()
            if _has_table(con, "faceit_matches")
            else []
        )
        scopes = [r[0] for r in con.execute("SELECT scope FROM match_scopes WHERE match_id = ?", [mid]).fetchall()]
    rec, _p = MyTeamView(app).recognise(matches)
    my_key = rec["my_team_key"].first() if rec.height else None
    us = my_key or "A"
    them = "B" if us == "A" else "A"
    names = {"us": teams.get(us) or f"team {us}", "them": teams.get(them) or f"team {them}"}
    if my_key:
        names["us"] = MyTeamView(app).config.team.name or names["us"]

    rounds = fr.rounds.filter(~pl.col("is_knife").fill_null(False)) if "is_knife" in fr.rounds.columns else fr.rounds
    sides = {(int(r["round_num"]), r["team_key"]): r["side"] for r in fr.team_rounds.to_dicts()}
    buys = {
        (int(b["round_num"]), b["team_key"]): {"buy_type": b["buy_type"], "equipment_avg": b["equipment_avg"]}
        for b in a.buy_rounds(fr).to_dicts()
    }
    facts = a.facts(fr)
    openings = {int(r["round_num"]): r["team_key"] for r in facts.filter(pl.col("opening_kill") > 0).to_dicts()}
    cfg = a.cfg.match_report
    flow = MF.score_flow(rounds.to_dicts(), us, sides, buys, openings)
    rate0 = float(fr.tick_rates["tick_rate"].first()) if fr.tick_rates.height else 64.0
    length = {
        int(r["round_num"]): round((int(r["end_tick"]) - int(r["freeze_end_tick"])) / rate0, 1)
        for r in rounds.to_dicts()
    }
    for row in flow:
        row["seconds"] = length.get(row["round"])  # freeze end to round end
    swings = MF.swing_rounds(flow, int(m.get("max_rounds") or 24), cfg.upset_ratio, cfg.streak_min, names)
    lv = a.cfg.confidence.rounds.level
    tick_rate = float(fr.tick_rates["tick_rate"].first()) if fr.tick_rates.height else 64.0

    def side_block(key: str, label: str) -> dict[str, Any]:
        f = facts.filter(pl.col("team_key") == key)
        if f.height == 0:
            return {"name": label, "missing": "no rounds"}
        b = team_body(a, f, label)
        return {
            "name": label,
            "rounds_won": b["rounds"]["won"],
            "by_side": b["by_side"],
            "totals": b["team_totals"],
            "players": b["players"],
        }

    final = flow[-1]["score"] if flow else [0, 0]
    body: dict[str, Any] = {
        "match": {
            "match_id": mid,
            "map": m["map_name"],
            "played_at": m["played_at"].isoformat(sep=" ", timespec="minutes") if m.get("played_at") else None,
            "type": m.get("match_type"),
            "scopes": scopes,
            "us": names["us"],
            "them": names["them"],
            "my_team": bool(my_key),
            "score": f"{final[0]}-{final[1]}",
            "won": final[0] > final[1],
            "competition": fc[0][1] if fc else None,
            "faceit_url": (str(fc[0][0] or "").replace("{lang}", "en") or None) if fc else None,
            "links": {
                "replay": f"/replay?match={mid}",
                "heatmap": f"/maps?map={m['map_name']}&match={mid}&kind=deaths&mode=heatmap",
            },
        },
        "score_flow": flow,
        "swing_rounds": swings,
        "teams": {"us": side_block(us, names["us"]), "them": side_block(them, names["them"])},
        "economy": {
            "us_by_buy": MF.by_buy(flow, True, lv),
            "them_by_buy": MF.by_buy(flow, False, lv),
            "failed_buys": _failed_buys(app, names["us"] if my_key else teams.get(us), mid) if teams.get(us) else [],
        },
        "mistakes": _mistakes(
            app,
            mid,
            m["map_name"],
            my_key is not None,
            tick_rate,
            {int(r["round_num"]): int(r["freeze_end_tick"]) for r in rounds.to_dicts()},
        ),
        "plays": _plays(app, mid, m["map_name"], names["us"] if my_key else teams.get(us), include_private_plays),
    }
    notes = [
        f"'us' is {names['us']}"
        + (
            " (your team, recognised by its players)"
            if my_key
            else " (the team that started on CT; your team is not in this match)"
        ),
        "swing rounds are rounds worth a second look (pistols and what followed, upsets on equipment, streak "
        f"breaks, match point), each with why; an upset is a win with under {cfg.upset_ratio:.0%} of the other "
        "side's equipment per player (config/analysis.yaml, match_report)",
        "equipment = average equipment value per player at freeze end",
        "round = StratMax's round number, as on the scoreboard (other tools take this one); cs2_round = the same round "
        "in CS2's demo player and console, which counts FACEIT's knife round",
    ]
    n = len(flow)
    return {
        "scope": f"match:{mid}",
        "sample": {"rounds": n, "matches": 1, "confidence": lv(n)},
        **body,
        "notes": notes,
    }


def _has_table(con, name: str) -> bool:
    return bool(
        con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = ?", [name]).fetchone()[0]
    )


def _failed_buys(app: App, team: str, mid: str) -> list[dict[str, Any]] | dict[str, str]:
    from stratmax.services.economy import buy_decisions

    res = _safe("buy decisions", lambda: buy_decisions(app, team, Query(match=mid, scope="all")))
    if "missing" in res:
        return res
    keep = ("round_num", "kind", "buy_type", "opp_buy_type", "why", "explanation")
    return [{k: v for k, v in r.items() if k in keep or k.startswith("money")} for r in res["failed_buys"]["list"]]


def _mistakes(
    app: App, mid: str, map_name: str, mine: bool, tick_rate: float, freeze: dict[int, int]
) -> dict[str, Any]:
    from stratmax.services.mistakes import mistake_log

    res = _safe(
        "mistake log",
        lambda: mistake_log(
            app, "my team" if mine else None, Query(match=mid, map_name=map_name, scope="all"), limit=300
        ),
    )
    if "missing" in res:
        return res
    items = []
    for e in res["entries"]:
        rn = int(e["round"])
        secs = max(0, round((e["tick"] - freeze.get(rn, e["tick"])) / tick_rate) - 3)  # a few seconds before
        items.append(
            {
                "round": rn,
                "type": e["type"],
                "player": e.get("player"),
                "explanation": e["explanation"],
                "replay": f"/replay?match={mid}&round={rn}&t={secs}",
            }
        )
    return {"total": res.get("total", len(items)), "by_type": res.get("counts", {}), "moments": items}


def _plays(app: App, mid: str, map_name: str, team: str | None, include_private: bool) -> dict[str, Any]:
    from stratmax.services.playbook import recognise

    if not team:
        return {"missing": "no team to look for plays of"}
    res = _safe(
        "plays", lambda: recognise(app, team, map_name, match=mid, scope="all", include_private=include_private)
    )
    if "missing" in res:
        return res
    hits = [
        {"round": r["round"], "side": r["side"], "play": r["play"], "score": r["match_score"], "won": r["won"]}
        for r in res["rounds"]
        if r["play"]
    ]
    return {"rounds_checked": len(res["rounds"]), "summary": res["summary"], "recognised": hits}


def markdown(rep: dict[str, Any]) -> str:
    """The report as Markdown for `make_document` (pure)."""
    m = rep["match"]
    mp = m["map"].replace("de_", "").title()
    lines = [
        f"**{m['us']} {m['score']} {m['them']}** on {mp}, {m['played_at'] or 'date unknown'}"
        + (f", {m['type']}" if m["type"] else "")
        + (f" ({m['competition']})" if m["competition"] else ""),
        "",
        "## Score flow",
        "",
        "| Round | Side | Result | Score | Our buy | Their buy | Opening | How |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rep["score_flow"]:
        lines.append(
            f"| {r['round']} | {r['side'] or '-'} | {'won' if r['won'] else 'lost'} | {r['score'][0]}-{r['score'][1]} "
            f"| {(r['our_buy'] or '-').replace('_', ' ')} (${r['our_equipment'] or 0}) "
            f"| {(r['their_buy'] or '-').replace('_', ' ')} (${r['their_equipment'] or 0}) | {r['opening'] or '-'} "
            f"| {(r['reason'] or '-').replace('_', ' ')} |"
        )
    lines += ["", "## Swing rounds", ""]
    lines += [f"- Round {s['round']}: {s['why']}" for s in rep["swing_rounds"]] or ["- none"]
    for k in ("us", "them"):
        t = rep["teams"][k]
        lines += ["", f"## {t['name']}", ""]
        if "missing" in t:
            lines.append(t["missing"])
            continue
        lines += ["| Player | Rounds | K/D | ADR | KAST % | Rating | Opening duels |", "|---|---|---|---|---|---|---|"]
        for p in t["players"]:
            lines.append(
                f"| {p['name']} | {p['rounds']} | {p['kd']} | {p['adr']} | {p['kast_pct']} | {p['sm_rating']} "
                f"| {p['opening_attempts']} |"
            )
    lines += ["", "## Buys", "", "| Buy | Ours: won | Theirs: won |", "|---|---|---|"]
    e = rep["economy"]
    for b in sorted(set(e["us_by_buy"]) | set(e["them_by_buy"])):
        u, t = e["us_by_buy"].get(b), e["them_by_buy"].get(b)
        lines.append(
            f"| {b.replace('_', ' ')} | {f'{u["won"]} / {u["rounds"]}' if u else '-'} "
            f"| {f'{t["won"]} / {t["rounds"]}' if t else '-'} |"
        )
    mk = rep["mistakes"]
    lines += ["", "## Flagged moments", ""]
    if "missing" in mk:
        lines.append(mk["missing"])
    else:
        lines += [
            f"- Round {x['round']}: {x['player'] or ''} {(x['type'] or '').replace('_', ' ')}: {x['explanation']}"
            for x in mk["moments"][:40]
        ] or ["- none"]
    pl_ = rep["plays"]
    lines += ["", "## Plays recognised", ""]
    if "missing" in pl_:
        lines.append(pl_["missing"])
    else:
        lines += [f"- Round {x['round']} ({x['side']}): {x['play']}" for x in pl_["recognised"]] or ["- none"]
    for c in rep.get("clips") or []:
        lines += ["", f"![{c['caption']}](clip:{c['file']})"]
    lines += ["", "*" + "; ".join(rep["notes"]) + "*"]
    return "\n".join(lines)


CLIP_KINDS = ("upset", "streak_break", "match_point", "broke_pistol")
MAX_CLIPS, CLIP_SECONDS = 4, 20


def save_pdf(app: App, rep: dict[str, Any], with_clips: bool = False) -> dict[str, Any]:
    """The report as a PDF; with_clips adds a GIF of the last 20 s of up to four swing rounds (their first frame
    shows in the PDF; the GIFs stay in exports/clips)."""
    from stratmax.services.clips import export_clip
    from stratmax.services.documents import make_document

    m = rep["match"]
    title = f"Match report {m['us']} vs {m['them']} {m['map'].replace('de_', '').title()} {m['score']}"
    rep = dict(rep)
    if with_clips:
        made, seen = [], set()
        secs = {r["round"]: r.get("seconds") for r in rep["score_flow"]}
        for s in rep["swing_rounds"]:
            if s["kind"] not in CLIP_KINDS or s["round"] in seen or len(made) >= MAX_CLIPS:
                continue
            seen.add(s["round"])
            end = secs.get(s["round"]) or CLIP_SECONDS
            try:
                c = export_clip(
                    app, m["match_id"], s["round"], 0, 0, None, True, 512, seconds=(max(0, end - CLIP_SECONDS), end)
                )
            except (AnalysisError, OSError) as exc:
                log.info("match report clip of round %s failed: %s", s["round"], exc)
                continue
            from pathlib import Path

            made.append({"file": Path(c["file"]).name, "caption": f"Round {s['round']}: {s['why']}"})
        rep["clips"] = made
    return make_document(app, title, markdown(rep))


__all__ = ["markdown", "match_report", "save_pdf"]
