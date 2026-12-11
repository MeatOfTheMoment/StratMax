"""My team's next league match from FACEIT, for the Overview (Phase 6 step 3, D-124).

Checked with the owner's key (2026-12-02): FACEIT's Data API lists a competition's upcoming matches
(`championships/{id}/matches?type=upcoming`) only for a competition id that is already known; ESEA playoffs and new
seasons cannot be looked up or searched (`championships/{id}` itself is 404 for them). So two ways in:
1. the competitions my team played in lately (from linked matches) are watched for scheduled matches;
2. the owner pastes a FACEIT match room link (or a championship link) for anything else, such as a playoff match.
Pasted links are kept in `data/faceit_next.json`; finished ones drop out by themselves. FACEIT's scoreboard view only.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from stratmax.faceit.client import FaceitClient, FaceitError
from stratmax.services import faceit as F
from stratmax.services import faceit_scout as FS
from stratmax.services.core import App
from stratmax.storage import catalog

DAY = 86400
WATCH_DAYS = 120  # competitions my team played in within this many days are watched
SCHEDULE_TTL_S = 15 * 60
PAGES = 5  # 100 matches a page
MAX_PASTED = 20
DONE = {"finished", "cancelled", "canceled", "aborted"}
MATCH_ID = re.compile(r"\b(1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b", re.I)
CHAMPIONSHIP = re.compile(r"championships?/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
SOURCE = "from FACEIT, scoreboard only"


# --- pure helpers -----------------------------------------------------------------------------------------------------
def parse_link(text: str) -> tuple[str, str]:
    """('match', id) or ('championship', id) from a FACEIT link or a bare match id; ValueError otherwise."""
    t = (text or "").strip()[:500]
    if m := MATCH_ID.search(t):
        return "match", m.group(1).lower()
    if m := CHAMPIONSHIP.search(t):
        return "championship", m.group(1).lower()
    raise ValueError(
        "not a FACEIT match or championship link: open the match room on faceit.com and copy its address "
        "(it contains an id like 1-xxxxxxxx-...)"
    )


def our_side(match: dict[str, Any], team_ids: set[str], roster: set[str]) -> str | None:
    """Which faction of a FACEIT match is my team: a known FACEIT team id, else 3+ roster players in its roster."""
    teams = match.get("teams") if isinstance(match.get("teams"), dict) else {}
    for side in ("faction1", "faction2"):
        t = teams.get(side) if isinstance(teams.get(side), dict) else {}
        if t.get("faction_id") and str(t["faction_id"]) in team_ids:
            return side
    for side in ("faction1", "faction2"):
        t = teams.get(side) if isinstance(teams.get(side), dict) else {}
        people = t.get("roster") if isinstance(t.get("roster"), list) else []
        sids = {str(p.get("game_player_id")) for p in people if isinstance(p, dict) and p.get("game_player_id")}
        if len(sids & roster) >= 3:
            return side
    return None


def entry(match: dict[str, Any], side: str, source: str) -> dict[str, Any]:
    """One upcoming match as the Overview shows it (pure)."""
    teams = match.get("teams") or {}
    other = teams.get("faction2" if side == "faction1" else "faction1") or {}
    when = match.get("scheduled_at") or match.get("started_at")
    ok = isinstance(when, int | float) and not isinstance(when, bool) and when > 0
    return {
        "faceit_match_id": str(match.get("match_id") or ""),
        "scheduled_ts": int(when) if ok else None,
        "status": str(match.get("status") or "").lower() or None,
        "competition": match.get("competition_name"),
        "round": match.get("round") if isinstance(match.get("round"), int) else None,
        "best_of": match.get("best_of") if isinstance(match.get("best_of"), int) else None,
        "us": (teams.get(side) or {}).get("name"),
        "opponent": {"name": other.get("name"), "faceit_team_id": other.get("faction_id")},
        "faceit_url": str(match.get("faceit_url") or "").replace("{lang}", "en") or None,
        "source": source,
    }


# --- what StratMax knows about my team on FACEIT ----------------------------------------------------------------------
def _roster(app: App) -> set[str]:
    from stratmax.services.myteam import get_roster

    return {str(p["steamid"]) for p in get_roster(app)["roster"]}


def my_competitions(
    app: App, now: float | None = None, days: int = WATCH_DAYS
) -> tuple[set[str], list[dict[str, Any]]]:
    """My team's FACEIT team ids and the league competitions it played in within `days` (newest first)."""
    F.ensure_schema(app)
    roster = _roster(app)
    now = now or time.time()
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT match_id, team_a_faction, faction1_id, faction2_id, competition_id, competition_name, "
            "competition_type, started_at FROM faceit_matches ORDER BY started_at DESC NULLS LAST"
        ).fetchall()
        keys: dict[str, dict[str, int]] = {}
        for mid, sid, key in con.execute("SELECT match_id, steamid, team_key FROM match_players").fetchall():
            if str(sid) in roster:
                keys.setdefault(mid, {}).setdefault(str(key), 0)
                keys[mid][str(key)] += 1
    ids: set[str] = set()
    comps: dict[str, dict[str, Any]] = {}
    for mid, a_side, f1, f2, cid, cname, ctype, started in rows:
        k = keys.get(mid) or {}
        mine = max(k, key=lambda x: k[x]) if k and max(k.values()) >= 3 else None
        if not mine or a_side not in ("faction1", "faction2"):
            continue
        side = a_side if mine == "A" else ("faction2" if a_side == "faction1" else "faction1")
        tid = f1 if side == "faction1" else f2
        if tid:
            ids.add(str(tid))
        fresh = started is not None and (now - started.timestamp()) < days * DAY
        if cid and str(ctype or "").lower() == "championship" and fresh and cid not in comps:
            comps[cid] = {"id": cid, "name": cname, "last_played": started.isoformat(timespec="minutes")}
    return ids, list(comps.values())


def history_competitions(
    client: FaceitClient, ids: set[str], roster: set[str], now: float, days: int = WATCH_DAYS
) -> dict[str, str | None]:
    """League competitions of my team in the roster players' FACEIT histories (cached for hours): this is how a
    playoff or a new season is found once a first match has been played there."""
    out: dict[str, str | None] = {}
    for sid in sorted(roster):
        p = FS.player(client, sid)
        if not (p and p.get("player_id")):
            continue
        for it in FS.history(client, str(p["player_id"]), now):
            if str(it.get("competition_type") or "").lower() != "championship" or not it.get("competition_id"):
                continue
            started = it.get("started_at") or 0
            if not isinstance(started, int | float) or now - started > days * DAY:
                continue
            teams = it.get("teams") if isinstance(it.get("teams"), dict) else {}
            ours = any(
                isinstance(t, dict) and (str(t.get("team_id") or "") in ids or len(FS._steam_ids(it, k) & roster) >= 3)
                for k, t in teams.items()
            )
            if ours:
                out.setdefault(str(it["competition_id"]), it.get("competition_name"))
    return out


# --- pasted links -----------------------------------------------------------------------------------------------------
def _store(app: App):
    return app.layout.root / "faceit_next.json"


def load_pasted(app: App) -> dict[str, list[str]]:
    try:
        d = json.loads(_store(app).read_text(encoding="utf-8"))
    except OSError, ValueError:
        d = {}
    pick = lambda k: [str(x) for x in (d.get(k) or []) if isinstance(x, str)][:MAX_PASTED]  # noqa: E731
    return {"matches": pick("matches"), "championships": pick("championships")}


def _save_pasted(app: App, d: dict[str, list[str]]) -> None:
    path = _store(app)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def add_link(app: App, text: str, client: FaceitClient | None = None) -> dict[str, Any]:
    """Keep a pasted FACEIT link; a match must be one of my team's (checked now). Returns the new next-match view."""
    kind, fid = parse_link(text)
    client = client or F.make_client(app)
    if kind == "match":
        try:
            data = client.get(f"matches/{fid}", ttl=SCHEDULE_TTL_S)
        except FaceitError as exc:
            raise ValueError(f"FACEIT has no match {fid} ({exc})") from exc
        ids, _ = my_competitions(app)
        if not our_side(data, ids, _roster(app)):
            raise ValueError("your team is not in that FACEIT match (checked by FACEIT team and roster players)")
        if str(data.get("status") or "").lower() in DONE:
            raise ValueError(f"that match is {str(data.get('status')).lower()} already: paste your next match")
    else:
        try:
            client.get(f"championships/{fid}/matches", {"type": "upcoming", "limit": 1}, ttl=SCHEDULE_TTL_S)
        except FaceitError as exc:
            raise ValueError(f"FACEIT has no championship {fid} ({exc})") from exc
    d = load_pasted(app)
    key = "matches" if kind == "match" else "championships"
    if fid not in d[key]:
        d[key] = ([fid] + d[key])[:MAX_PASTED]
        _save_pasted(app, d)
    return next_matches(app, client)


def remove_link(app: App, fid: str) -> dict[str, Any]:
    d = load_pasted(app)
    d = {k: [x for x in v if x != str(fid)] for k, v in d.items()}
    _save_pasted(app, d)
    return {"removed": str(fid)}


# --- the view ---------------------------------------------------------------------------------------------------------
def next_matches(app: App, client: FaceitClient | None = None, now: float | None = None) -> dict[str, Any]:
    """My team's scheduled or running FACEIT league matches, soonest first."""
    client = client or F.make_client(app)
    now = now or time.time()
    ids, comps = my_competitions(app, now)
    roster = _roster(app)
    pasted = load_pasted(app)
    problems: list[str] = []
    try:  # playoffs and new seasons show up here once a first match is played
        seen = {c["id"] for c in comps}
        more = history_competitions(client, ids, roster, now)
        comps += [{"id": c, "name": n} for c, n in more.items() if c not in seen]
    except FaceitError as exc:
        problems.append(f"player histories: {exc}")
    known = {c["id"] for c in comps}
    watched = comps + [{"id": c, "name": None, "pasted": True} for c in pasted["championships"] if c not in known]
    found: dict[str, dict[str, Any]] = {}
    for comp in watched:
        for typ in ("ongoing", "upcoming"):
            for page in range(PAGES):
                try:
                    r = client.get(
                        f"championships/{comp['id']}/matches",
                        {"type": typ, "offset": 100 * page, "limit": 100},
                        ttl=SCHEDULE_TTL_S,
                    )
                except FaceitError as exc:
                    problems.append(f"{comp.get('name') or comp['id']}: {exc}")
                    break
                items = [x for x in r.get("items") or [] if isinstance(x, dict)]
                for m in items:
                    side = our_side(m, ids, roster)
                    if side and m.get("match_id"):
                        comp["name"] = comp.get("name") or m.get("competition_name")
                        found.setdefault(str(m["match_id"]), entry(m, side, "league"))
                if len(items) < 100:
                    break
    keep = []
    for mid in pasted["matches"]:
        try:
            m = client.get(f"matches/{mid}", ttl=SCHEDULE_TTL_S)
        except FaceitError as exc:
            problems.append(f"pasted match {mid}: {exc}")
            keep.append(mid)
            continue
        if str(m.get("status") or "").lower() in DONE:
            continue  # played (or cancelled): drops out of the list
        keep.append(mid)
        side = our_side(m, ids, roster)
        if side:
            found.setdefault(mid, entry(m, side, "link"))
    if keep != pasted["matches"]:
        _save_pasted(app, {**pasted, "matches": keep})
    matches = sorted(
        (e for e in found.values() if (e["status"] or "") not in DONE),
        key=lambda e: (e["scheduled_ts"] is None, e["scheduled_ts"] or 0),
    )
    notes = []
    if not comps and not pasted["championships"]:
        notes.append(
            "no league match of your team is linked to FACEIT yet (Settings > Connections > FACEIT),"
            " so no league is watched"
        )
    else:
        notes.append(f"watching {len(watched)} leagues and tournaments your team played in lately")
    notes.append(
        "FACEIT lists a playoff or a new season only after your first match there: paste the match room link of a"
        " first match to add it"
    )
    return {
        "configured": True,
        "next": matches[0] if matches else None,
        "matches": matches,
        "watched": [{"id": c["id"], "name": c.get("name"), "pasted": bool(c.get("pasted"))} for c in watched],
        "pasted": keep,
        "problems": problems,
        "notes": notes,
        "source": SOURCE,
    }
