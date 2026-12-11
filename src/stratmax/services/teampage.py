"""The Teams pages of the app (Phase 13, D-120): My Team's player cards, a team's performance per match and its
match history, and The Ops (the opposition).

Everything comes from stored matches (benchmark matches left out, as everywhere outside benchmarks) and the same
player-round facts as the reports, so each number carries its rounds. Notes are summarised for the cards without
showing private, kept-from-AI, vision or mental note text.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import polars as pl

from stratmax.analytics import stats
from stratmax.services.analysis import STAT_TABLES, Analysis, AnalysisError, Query
from stratmax.services.core import App

CARD_STATUSES = ("active", "stand-in", "trial", "benched")  # shown as cards, in this order; former are folded
METRICS = {
    "kd": ("K/D", 2),
    "kpr": ("K/R (kills per round)", 2),
    "headshot_pct": ("HS %", 1),
    "hs_kills": ("Headshots", 0),
    "adr": ("ADR", 1),
    "sm_rating": ("Rating", 2),
    "kills": ("Kills", 0),
}
SENSITIVE = ("vision", "mental")  # never shown as text on a card (a shared screen shows the cards)
ROLLING = 3


def _r(v: Any, digits: int) -> Any:
    if v is None:
        return None
    return round(float(v)) if digits == 0 else round(float(v), digits)


def _team_facts(app: App, team: str, q: Query) -> tuple[str, pl.DataFrame, pl.DataFrame, pl.DataFrame, bool]:
    """(team name, the team's player-round facts, its (match_id, team_key) pairs, the matches, is it my team)."""
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.teams import _team_frames

    a = Analysis(app)
    name, pairs, fr = _team_frames(a, team, q, STAT_TABLES)
    f = a.facts(fr).join(pairs, on=["match_id", "team_key"])
    return name, f, pairs, fr.matches, MyTeamView(app).is_my_team(team)


def _history(matches: pl.DataFrame, pairs: pl.DataFrame, mine: bool) -> list[dict[str, Any]]:
    rows = []
    sides = dict(pairs.select("match_id", "team_key").iter_rows())
    for m in matches.sort("played_at", descending=True, nulls_last=True).to_dicts():
        key = sides.get(m["match_id"])
        if key is None:
            continue
        us, them = (m["score_a"], m["score_b"]) if key == "A" else (m["score_b"], m["score_a"])
        rows.append(
            {
                "match_id": m["match_id"],
                "played_at": m["played_at"].isoformat(sep=" ", timespec="minutes") if m["played_at"] else None,
                "mode": m["match_type"] or "unknown",
                "map": m["map_name"],
                "opponent": m["team_b_name"] if key == "A" else m["team_a_name"],
                "score": f"{us}-{them}",
                "result": "win" if us > them else ("loss" if us < them else "draw"),
                "links": {
                    "replay": f"/replay?match={m['match_id']}",
                    "heatmap": f"/maps?map={m['map_name']}&match={m['match_id']}&kind=deaths&mode=heatmap",
                    **({"flagged": f"/players?o=mistakes&player=my%20team&match={m['match_id']}"} if mine else {}),
                },
            }
        )
    return rows


def performance(app: App, team: str = "my team", q: Query | None = None) -> dict[str, Any]:
    """Per player and match: K/D, K/R, HS %, headshots, ADR, rating (for the chart) and the match history."""
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.teams import _names

    a = Analysis(app)
    q = q or Query()
    name, f, pairs, matches, mine = _team_facts(app, team, q)
    if f.height == 0:
        raise AnalysisError(f"{name} has no rounds in the stored matches")
    per = stats.aggregate(f, a.cfg.rating, by=("steamid", "match_id"))
    order = (
        matches.filter(pl.col("match_id").is_in(f["match_id"].unique().to_list()))
        .sort("played_at", nulls_last=False)
        .select("match_id", "played_at", "map_name", "match_type")
    )
    idx = {mid: i for i, mid in enumerate(order["match_id"].to_list())}
    names = _names(a, per["steamid"].unique().to_list())
    lv = a.cfg.confidence.rounds.level
    players: dict[int, dict[str, Any]] = {}
    for r in per.to_dicts():
        sid = int(r["steamid"])
        p = players.setdefault(sid, {"steamid": str(sid), "name": names.get(sid, str(sid)), "rounds": 0, "points": []})
        p["rounds"] += int(r["rounds"])
        p["points"].append(
            {
                "i": idx[r["match_id"]],
                "match_id": r["match_id"],
                "rounds": int(r["rounds"]),
                **{k: _r(r[k], d) for k, (_label, d) in METRICS.items()},
            }
        )
    for p in players.values():
        p["points"].sort(key=lambda x: x["i"])
        p["confidence"] = lv(p["rounds"])
    if mine:
        actives = {int(s) for s in MyTeamView(app).current_actives()}
        default_on = [str(s) for s in actives if s in players]
    else:
        last = order["match_id"].to_list()[-1:]
        recent = per.filter(pl.col("match_id").is_in(last)).sort(["rounds", "steamid"], descending=[True, False])
        default_on = [str(s) for s in recent["steamid"].head(5).to_list()]
    plist = sorted(players.values(), key=lambda p: (p["steamid"] not in default_on, -p["rounds"]))
    return {
        "team": name,
        "my_team": mine,
        "matches": [
            {
                "i": i,
                "match_id": m["match_id"],
                "played_at": m["played_at"].isoformat(sep=" ", timespec="minutes") if m["played_at"] else None,
                "map": m["map_name"],
                "mode": m["match_type"],
            }
            for i, m in enumerate(order.to_dicts())
        ],
        "players": plist,
        "default_on": default_on,
        "metrics": {k: label for k, (label, _d) in METRICS.items()},
        "rolling": ROLLING,
        "history": _history(matches, pairs, mine),
        "sample": {"rounds": f.select("match_id", "round_num").n_unique(), "matches": order.height},
        "notes": [
            "each point is one match: the player's rounds in it are in the point's details",
            "headshot % counts kills; a match with few kills swings a lot",
            *(
                ["recognised by its players (your roster), whatever name the demo shows"]
                if mine
                else ["this team is matched by the team name shown in each demo"]
            ),
        ],
    }


def _note_summary(app: App) -> dict[str, dict[str, Any]]:
    """Per steamid: note counts by category and the latest note's text when it is safe on a shared screen."""
    from stratmax.services.notes import Notes

    try:
        rows = Notes(app).list(via_ai=False)["notes"]
    except Exception:  # no notes file yet, or it cannot be read: the cards show no notes
        return {}
    out: dict[str, dict[str, Any]] = {}
    for n in rows:
        s = out.setdefault(n["player"]["steamid"], {"total": 0, "by_category": {}, "latest": None, "private": 0})
        s["total"] += 1
        s["by_category"][n["category"]] = s["by_category"].get(n["category"], 0) + 1
        if n["private"]:
            s["private"] += 1
        safe = not n["private"] and n["share_with_ai"] and n["category"] not in SENSITIVE
        if safe and (s["latest"] is None or (n["date"] or "") >= (s["latest"]["date"] or "")):
            text = str(n["text"] or "")
            s["latest"] = {"date": n["date"], "category": n["category"], "text": text[:160]}
    return out


def my_team_cards(app: App) -> dict[str, Any]:
    """The roster as cards: status, role, stats from my team's matches, notes summary, Steam and Leetify links."""
    from stratmax.services.myteam import get_roster
    from stratmax.services.steam import leetify_url, profile_url
    from stratmax.settings.team import ROLES, STATUSES

    a = Analysis(app)
    roster = get_roster(app, date.today())
    agg: dict[int, dict[str, Any]] = {}
    matches_won: dict[int, tuple[int, int]] = {}
    sample = {"rounds": 0, "matches": 0}
    try:
        _name, f, pairs, matches, _mine = _team_facts(app, "my team", Query())
        if f.height:
            for r in stats.aggregate(f, a.cfg.rating).to_dicts():
                agg[int(r["steamid"])] = r
            hist = {h["match_id"]: h["result"] == "win" for h in _history(matches, pairs, True)}
            for sid, mids in f.group_by("steamid").agg(pl.col("match_id").unique()).iter_rows():
                won = sum(1 for m in mids if hist.get(m))
                matches_won[int(sid)] = (won, len(mids))
            sample = {"rounds": f.select("match_id", "round_num").n_unique(), "matches": pairs.height}
    except AnalysisError:
        pass  # no recognised matches yet: cards without stats
    notes = _note_summary(app)
    lv = a.cfg.confidence.rounds.level
    cards, former = [], []
    for p in roster["roster"]:
        sid = int(p["steamid"])
        r = agg.get(sid)
        won, played = matches_won.get(sid, (0, 0))
        card = {
            **p,
            "stats": None
            if not r
            else {
                "matches": played,
                "won": won,
                "win_pct": round(won / played * 100, 1) if played else None,
                "rounds": int(r["rounds"]),
                "kd": _r(r["kd"], 2),
                "adr": _r(r["adr"], 1),
                "headshot_pct": _r(r["headshot_pct"], 1),
                "kast_pct": _r(r["kast"], 1),
                "sm_rating": _r(r["sm_rating"], 2),
                "confidence": lv(int(r["rounds"])),
            },
            "notes": notes.get(str(sid)),
            "links": {"steam": profile_url(sid), "leetify": leetify_url(sid)},
        }
        (cards if p["status"] in CARD_STATUSES else former).append(card)
    cards.sort(key=lambda c: (CARD_STATUSES.index(c["status"]), (c["name"] or "").lower()))
    return {
        "team": roster["team"],
        "cards": cards,
        "former": former,
        "statuses": list(STATUSES),
        "roles": list(ROLES),
        "sample": sample,
        "notes": [
            "stats count your team's stored matches (benchmark matches left out) and only the rounds each player "
            "played for your team; sm_rating approximates HLTV 2.0",
            "note text shows only for notes that are not private, not kept from AI and not vision or mental notes",
        ],
    }


def opponents(app: App) -> dict[str, Any]:
    """The Ops: every team met in stored matches (not my team), teams in opponent demos and teams scouted from
    benchmark demos (D-132), with the record against us."""
    from stratmax.benchmarks.presets import load_presets
    from stratmax.services.myteam import my_matches
    from stratmax.services.scouting import scouted_teams
    from stratmax.storage import catalog

    vs: dict[str, dict[str, Any]] = {}
    for m in my_matches(app, Query())["matches"]:
        t = vs.setdefault(
            m["opponent"],
            {"team": m["opponent"], "met": 0, "won": 0, "last_met": None, "maps": set(), "stored_matches": 0},
        )
        t["met"] += 1
        t["won"] += m["won"]
        t["last_met"] = max(t["last_met"] or "", m["played_at"] or "") or None
        t["maps"].add(m["map"])
    from stratmax.services.myteam import MyTeamView

    mine_name = MyTeamView(app).config.team.name
    a = Analysis(app)
    try:
        ids = a.matches(Query())["match_id"].to_list()
    except AnalysisError:  # nothing stored yet
        ids = []
    scout: list = []
    if ids:
        marks = ", ".join("?" for _ in ids)
        with catalog.read(app.layout, app.timeout) as con:
            rows = con.execute(
                f"SELECT team_name, count(DISTINCT match_id) FROM match_teams WHERE match_id IN ({marks}) "  # noqa: S608
                "AND team_name IS NOT NULL AND coalesce(is_my_team, false) = false GROUP BY 1",
                ids,
            ).fetchall()
            # scouting demos: matches tagged opponent (your team need not play in them)
            scout = con.execute(
                f"SELECT t.team_name, count(DISTINCT t.match_id), max(m.played_at), list(DISTINCT m.map_name) "  # noqa: S608
                f"FROM match_teams t JOIN matches m USING (match_id) WHERE t.match_id IN ({marks}) "
                "AND t.team_name IS NOT NULL AND t.match_id IN (SELECT match_id FROM match_scopes WHERE scope = "
                "'opponent') GROUP BY 1",
                ids,
            ).fetchall()
        for name, n in rows:
            if name in vs:
                vs[name]["stored_matches"] = n
        for name, n, last, maps in scout:
            if mine_name and name.lower() == mine_name.lower():
                continue
            t = vs.setdefault(
                name, {"team": name, "met": 0, "won": 0, "last_met": None, "maps": set(), "stored_matches": n}
            )
            t["opponent_demos"] = n
            t["maps"].update(maps)
            t.setdefault("last_seen", last.isoformat(sep=" ", timespec="minutes") if last else None)
    scouted = scouted_teams(app)
    listed = {t.lower() for p in load_presets(app.settings.config_dir).values() for t in p.scouting}
    for name, s in scouted.items():
        if mine_name and name.lower() == mine_name.lower():
            continue
        t = vs.setdefault(
            name, {"team": name, "met": 0, "won": 0, "last_met": None, "maps": set(), "stored_matches": 0}
        )
        t["benchmark_demos"] = s["matches"]
        t["maps"].update(s["maps"])
        if s["last"] and not t.get("last_seen"):
            t["last_seen"] = s["last"].isoformat(sep=" ", timespec="minutes")
    out = []
    for t in vs.values():
        out.append(
            {
                **t,
                "maps": sorted(t["maps"]),
                "lost": t["met"] - t["won"],
                "opponent_demos": t.get("opponent_demos", 0),
                "benchmark_demos": t.get("benchmark_demos", 0),
                "scouting_enabled": t["team"] in scouted or t["team"].lower() in listed,
            }
        )
    out.sort(key=lambda t: t["last_met"] or t.get("last_seen") or "", reverse=True)
    return {
        "teams": out,
        "notes": [
            "teams your team met in stored matches, and teams in demos tagged opponent (by the name shown in the "
            "demo); benchmark demos only for teams a preset scouts (config/presets, scouting:)",
        ],
    }


__all__ = ["METRICS", "my_team_cards", "opponents", "performance"]
