"""FACEIT scouting for The Ops and finding FACEIT matches for demos without an id (Phase 6, step 2, D-122).

Everything here is FACEIT's scoreboard view (rosters, results, the map played, levels and Elo): it is labelled
"from FACEIT, scoreboard only" and never mixed into demo-based stats, grades or benchmark scopes. FACEIT gives no
ban order, so "maps" means the maps a team ended up playing.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from stratmax.faceit.client import FaceitClient, FaceitError
from stratmax.services import faceit as F
from stratmax.services.core import App
from stratmax.storage import catalog

DAY = 86400
HISTORY_DAYS = 365
HISTORY_MAX = 300  # per player, for scouting (league matches are a few among many queue matches)
HISTORY_MAX_OWN = 1000  # per roster player when looking for our own demos (FACEIT pages up to offset 1000)
HISTORY_TTL_S = 6 * 3600
TEAM_TTL_S = DAY
RECENT = 15  # league matches listed per team
DETAILS = 10  # of those, looked up for the map played
SOURCE = "from FACEIT, scoreboard only"
LEAGUE_MIN_SHARED = 5  # first pass on league match lists only; every candidate is then checked with 8 (D-125)


def _from_ts(now: float) -> int:
    """The history window's start, floored to the day so the cached replies are reused all day."""
    return int((now - HISTORY_DAYS * DAY) // DAY * DAY)


def player(client: FaceitClient, steamid: str) -> dict[str, Any] | None:
    try:
        return client.get("players", {"game": "cs2", "game_player_id": str(steamid)}, ttl=7 * DAY)
    except FaceitError as exc:
        if exc.status == 404:
            return None
        raise


def history(
    client: FaceitClient, player_id: str, now: float | None = None, max_items: int = HISTORY_MAX
) -> list[dict[str, Any]]:
    """A FACEIT player's CS2 matches of the last year (newest first), at most `max_items`."""
    params = {"game": "cs2", "from": _from_ts(now or time.time())}
    return list(client.pages(f"players/{player_id}/history", params, 100, HISTORY_TTL_S, max_items))


def _steam_ids(item: dict[str, Any], faction: str | None = None) -> set[str]:
    teams = item.get("teams") if isinstance(item.get("teams"), dict) else {}
    out: set[str] = set()
    for k, t in teams.items():
        if (faction and k != faction) or not isinstance(t, dict):
            continue
        for p in t.get("players") or []:
            if isinstance(p, dict) and p.get("game_player_id"):
                out.add(str(p["game_player_id"]))
    return out


def _score(item: dict[str, Any]) -> tuple[int, int] | None:
    res = item.get("results") if isinstance(item.get("results"), dict) else {}
    sc = res.get("score") if isinstance(res.get("score"), dict) else {}
    a, b = sc.get("faction1"), sc.get("faction2")
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in (a, b)):
        return None
    return tuple(sorted((a, b)))  # type: ignore[return-value]


def candidates(
    items: list[dict[str, Any]],
    demo_players: set[str],
    demo_score: tuple[int, int],
    min_shared: int = F.MIN_SHARED_PLAYERS,
) -> list[dict[str, Any]]:
    """Pure: history items that can be this demo - at least 8 shared players and the same final score. A Bo3's
    score counts maps, not rounds, so a Bo3 needs only the players here (its map is checked afterwards)."""
    want = tuple(sorted(demo_score))
    seen, out = set(), []
    for it in items:
        mid = it.get("match_id")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        bo3 = isinstance(it.get("best_of"), int) and it["best_of"] > 1
        if (bo3 or _score(it) == want) and len(_steam_ids(it) & demo_players) >= min_shared:
            out.append(it)
    return out


def find_links(app: App, client: FaceitClient) -> dict[str, Any]:
    """My team's stored matches without a FACEIT link: look them up in the roster players' FACEIT histories (same
    players and score), then check the match itself (players and map) as `sync` does."""
    from stratmax.services.myteam import get_roster

    F.ensure_schema(app)
    roster = {str(p["steamid"]) for p in get_roster(app)["roster"]}
    with catalog.read(app.layout, app.timeout) as con:
        linked = {r[0] for r in con.execute("SELECT match_id FROM faceit_matches").fetchall()}
        rows = con.execute(
            "SELECT match_id, map_name, match_type, team_a_name, team_b_name, score_a, score_b FROM matches"
        ).fetchall()
        players: dict[str, dict[str, str]] = {}
        for mid, sid, key in con.execute("SELECT match_id, steamid, team_key FROM match_players").fetchall():
            players.setdefault(mid, {})[str(sid)] = str(key)
    info = {r[0]: {"map": r[1], "type": r[2], "teams": (r[3], r[4]), "score": (r[5], r[6])} for r in rows}
    todo = [
        m
        for m in info
        if m not in linked and len(set(players.get(m, {})) & roster) >= 3 and None not in info[m]["score"]
    ]
    out: dict[str, Any] = {"looked_for": len(todo), "linked": [], "not_found": [], "type_set": [], "type_differs": []}
    if not todo:
        return out
    items: list[dict[str, Any]] = []
    for sid in sorted(roster):
        p = player(client, sid)
        if p and p.get("player_id"):
            items += history(client, str(p["player_id"]), max_items=HISTORY_MAX_OWN)
    league: list[dict[str, Any]] = []
    try:  # the leagues' own match lists too: a busy player's history can miss league matches (D-125)
        from stratmax.services import faceit_demos as FD

        listed, _n, _problems = FD.league_matches(app, client, time.time())
        league = [FD.as_history_item(m) for m, _side in listed]
    except FaceitError:
        pass
    found: list[tuple[str, dict[str, Any]]] = []
    for mid in todo:
        demo = players.get(mid, {})
        cands = candidates(items, set(demo), info[mid]["score"])
        # league lists leave out some players' Steam ids: a looser first pass, then the full check below
        cands += candidates(league, set(demo), info[mid]["score"], LEAGUE_MIN_SHARED)
        cands = list({str(c["match_id"]): c for c in cands}.values())  # one match can be in both lists
        good = []
        for c in cands[:3]:
            data = client.get(f"matches/{c['match_id']}", ttl=F.MATCH_TTL_S)
            row, _why = F.link_details(data, demo, info[mid]["map"])
            bo3_maps = {mp for mp, _w in maps_of(data, "faction1")} if int(data.get("best_of") or 1) > 1 else None
            if row and bo3_maps is not None and F._norm_map(info[mid]["map"]) not in bo3_maps:
                row = None  # a Bo3: the demo's map must be one of the maps played
            if row:
                good.append(row)
        if len(good) == 1:
            found.append((mid, good[0]))
        else:
            out["not_found"].append(
                {
                    "match_id": mid,
                    "teams": list(info[mid]["teams"]),
                    "why": "no FACEIT match with these players and score in the last year"
                    if not good
                    else "more than one FACEIT match fits; left alone",
                }
            )
    if found:
        F.store_links(app, found, info, out)
    return out


# --- scouting an opponent (The Ops) -----------------------------------------------------------------------------
def faceit_team_id(app: App, name: str) -> tuple[str | None, str | None]:
    """The FACEIT team id of a team met in a linked match (by the name FACEIT shows), newest match first."""
    F.ensure_schema(app)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT faction1_id, faction1_name, faction2_id, faction2_name FROM faceit_matches "
            "ORDER BY started_at DESC NULLS LAST"
        ).fetchall()
    want = name.strip().lower()
    for f1, n1, f2, n2 in rows:
        for fid, n in ((f1, n1), (f2, n2)):
            if fid and str(n or "").strip().lower() == want:
                return str(fid), str(n)
    return None, None


def _when(ts: Any) -> str | None:
    return F._when(ts)


def maps_of(details: dict[str, Any], side: str) -> list[tuple[str, bool]]:
    """Pure: the maps of a FACEIT match in order, each with whether `side` (faction1/faction2) won it. The pick
    list is the maps played; `detailed_results` has one winner per map (Bo3: several)."""
    vote = details.get("voting") if isinstance(details.get("voting"), dict) else {}
    vmap = vote.get("map") if isinstance(vote.get("map"), dict) else {}
    picks = [F._norm_map(p) for p in (vmap.get("pick") or []) if isinstance(p, str)]
    per = details.get("detailed_results") if isinstance(details.get("detailed_results"), list) else []
    out = []
    for i, mp in enumerate(picks):
        r = per[i] if i < len(per) and isinstance(per[i], dict) else {}
        if r.get("winner") in ("faction1", "faction2"):
            out.append((mp, r["winner"] == side))
    return out


def map_pool_of(details: dict[str, Any]) -> list[str]:
    """Pure: the match's map pool (`voting.map.entities`), in FACEIT's order; [] when the reply has none."""
    vote = details.get("voting") if isinstance(details.get("voting"), dict) else {}
    vmap = vote.get("map") if isinstance(vote.get("map"), dict) else {}
    out = []
    for e in vmap.get("entities") or []:
        if isinstance(e, dict):
            name = e.get("class_name") or e.get("game_map_id") or e.get("guid")
            if isinstance(name, str) and name.strip() and F._norm_map(name) not in out:
                out.append(F._norm_map(name))
    return out


UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def team_scout(
    app: App, name: str, client: FaceitClient | None = None, team_id: str | None = None, refresh: bool = False
) -> dict[str, Any]:
    """FACEIT's view of one team: roster with level and Elo, recent league results, maps played and record.
    `team_id` (a FACEIT team id, e.g. the next opponent's) skips the lookup by name in linked matches."""
    if team_id and UUID.match(team_id.strip().lower()):
        tid, fname = team_id.strip().lower(), name
    else:
        tid, fname = faceit_team_id(app, name)
    if not tid:
        return {
            "found": False,
            "why": "no FACEIT match with this team is linked yet"
            " (Settings > Connections > FACEIT: Sync links your demos to FACEIT)",
            "source": SOURCE,
        }
    client = client or F.make_client(app)
    client.refresh = client.refresh or refresh
    team = client.get(f"teams/{tid}", ttl=TEAM_TTL_S)
    try:
        stats = client.get(f"teams/{tid}/stats/cs2", ttl=TEAM_TTL_S)
    except FaceitError as exc:
        if exc.status != 404:
            raise
        stats = {}
    members = [m for m in team.get("members") or [] if isinstance(m, dict) and m.get("user_id")][:10]
    # the team's league matches: from its members' histories, the matches where a faction is this team
    league: dict[str, dict[str, Any]] = {}
    for m in members:
        for it in history(client, str(m["user_id"])):
            teams = it.get("teams") if isinstance(it.get("teams"), dict) else {}
            side = next((k for k, t in teams.items() if isinstance(t, dict) and t.get("team_id") == tid), None)
            other = next((t for k, t in teams.items() if k != side and isinstance(t, dict)), {}) if side else {}
            done = str(it.get("status") or "finished").lower() == "finished"
            if side and it.get("match_id") and done and str(other.get("team_id")) != "bye":
                league.setdefault(str(it["match_id"]), {**it, "_side": side})
    recent = sorted(league.values(), key=lambda it: it.get("started_at") or 0, reverse=True)[:RECENT]
    played: Counter[str] = Counter()
    for it in recent[:5]:
        for sid in _steam_ids(it, it["_side"]):
            played[sid] += 1
    with catalog.read(app.layout, app.timeout) as con:
        stored = dict(con.execute("SELECT faceit_match_id, match_id FROM faceit_matches").fetchall())
    results, maps = [], {}
    pool: dict[str, Any] = {}
    for k, it in enumerate(recent):
        side = it["_side"]
        other = "faction2" if side == "faction1" else "faction1"
        res = it.get("results") if isinstance(it.get("results"), dict) else {}
        sc = res.get("score") if isinstance(res.get("score"), dict) else {}
        won = res.get("winner") == side
        played_maps = []  # (map, won) per map of the match: one in a Bo1, several in a Bo3
        if k < DETAILS:
            try:
                d = client.get(f"matches/{it['match_id']}", ttl=F.MATCH_TTL_S)
                played_maps = maps_of(d, side)
                if not pool and (got := map_pool_of(d)):
                    pool = {"maps": got, "competition": d.get("competition_name"), "date": _when(it.get("started_at"))}
                dsc = (d.get("results") or {}).get("score") if isinstance(d.get("results"), dict) else None
                if isinstance(dsc, dict) and dsc:
                    sc = dsc  # rounds in a Bo1, maps won in a Bo3
            except FaceitError:
                played_maps = []
        for mp, w in played_maps:
            rec = maps.setdefault(mp, {"map": mp, "played": 0, "won": 0})
            rec["played"] += 1
            rec["won"] += int(w)
        results.append(
            {
                "date": _when(it.get("started_at")),
                "opponent": ((it.get("teams") or {}).get(other) or {}).get("nickname"),
                "competition": it.get("competition_name"),
                "result": "win" if won else "loss",
                "score": f"{sc.get(side, '?')}-{sc.get(other, '?')}",
                "maps": [{"map": mp, "won": w} for mp, w in played_maps],
                "faceit_url": str(it.get("faceit_url") or "").replace("{lang}", "en") or None,
                "stored_match": stored.get(str(it["match_id"])),
            }
        )
    roster = []
    for m in members:
        try:
            p = client.get(f"players/{m['user_id']}", ttl=TEAM_TTL_S)
        except FaceitError:
            p = {}
        cs2 = ((p.get("games") or {}).get("cs2")) or {}
        sid = str(cs2.get("game_player_id") or "")
        roster.append(
            {
                "nickname": p.get("nickname") or m.get("nickname"),
                "steamid": sid or None,
                "level": cs2.get("skill_level"),
                "elo": cs2.get("faceit_elo"),
                "country": p.get("country") or m.get("country"),
                "recent_matches": played.get(sid, 0),
                "faceit_url": str(p.get("faceit_url") or m.get("faceit_url") or "").replace("{lang}", "en") or None,
            }
        )
    roster.sort(key=lambda r: (-r["recent_matches"], -(r["elo"] or 0)))
    lifetime = []
    for seg in stats.get("segments") or []:
        if not isinstance(seg, dict) or str(seg.get("type", "")).lower() != "map":
            continue
        if str(seg.get("mode", "5v5")).lower() != "5v5" or " " in str(seg.get("label", "")).strip():
            continue  # aim, awp and other side modes
        st = seg.get("stats") or {}
        try:
            n, w = int(st.get("Matches") or 0), int(st.get("Wins") or 0)
        except ValueError:
            continue
        if n:
            lifetime.append({"map": F._norm_map(seg.get("label")), "played": n, "won": w})
    lifetime.sort(key=lambda r: -r["played"])
    won = sum(1 for r in results if r["result"] == "win")
    return {
        "found": True,
        "team": {
            "name": team.get("name") or fname,
            "faceit_url": str(team.get("faceit_url") or "").replace("{lang}", "en") or None,
        },
        "roster": roster,
        "recent": results,
        "record": {"won": won, "lost": len(results) - won, "matches": len(results)},
        "maps_recent": sorted(maps.values(), key=lambda r: -r["played"]),
        "maps_lifetime": lifetime,
        "map_pool": pool or None,
        "source": SOURCE,
        "notes": [
            f"{len(results)} recent FACEIT matches of this team (last {HISTORY_DAYS} days, from"
            f" its members' histories); "
            f"the map is looked up for the newest {DETAILS}",
            "FACEIT gives no pick and ban order: maps are the maps they ended up playing",
            "lifetime maps: FACEIT's own team stats (all their matches as this team)",
            "recent matches: the number of the team's last 5 matches each player played",
            *([age] if (age := client.data_age_note()) else []),
        ],
        "checked_at": datetime.now(UTC).isoformat(timespec="minutes"),
    }
