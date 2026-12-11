"""FACEIT connection (Phase 6a, D-093): is a key set, which stored demos carry a FACEIT match id, one live check."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from stratmax.faceit.client import FaceitClient, FaceitError, ReplyCache
from stratmax.faceit.ids import match_id_from_names
from stratmax.services.core import App, resolve_match_id
from stratmax.storage import catalog

KEY_HELP = (
    "no FACEIT_API_KEY found: copy .env.example to .env in the project folder and paste your server-side API key "
    "after FACEIT_API_KEY= (developers.faceit.com, App Studio). Never share the file or paste the key in a chat"
)
MIN_SHARED_PLAYERS = 8  # of 10: enough to say the FACEIT match and the demo are the same teams


PROFILE_TTL_S = 86400  # levels and Elo on the player cards: asked again once a day (D-126)


def api_key() -> str:
    return os.environ.get("FACEIT_API_KEY", "").strip()


def make_client(app: App) -> FaceitClient:
    key = api_key()
    if not key:
        raise FaceitError(KEY_HELP)
    return FaceitClient(key, ReplyCache(app.layout.cache / "http.sqlite"))


def demo_ids(app: App) -> dict[str, str | None]:
    """match id -> the FACEIT match id in its demo's file names (None: no id, or files that disagree)."""
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT m.match_id, f.original_name, f.container_name FROM matches m "
            "LEFT JOIN demo_files f ON f.match_id = m.match_id ORDER BY m.match_id"
        ).fetchall()
    names: dict[str, list[str | None]] = {}
    for mid, *given in rows:
        names.setdefault(mid, []).extend(given)
    return {mid: match_id_from_names(*given) for mid, given in names.items()}


def status(app: App) -> dict[str, Any]:
    """What is set up, without going online. Never returns the key itself."""
    ids = demo_ids(app)
    return {
        "api_key_set": bool(api_key()),
        "downloads_token_set": bool(os.environ.get("FACEIT_DOWNLOADS_TOKEN", "").strip()),
        "matches": len(ids),
        "with_faceit_id": sum(1 for v in ids.values() if v),
        "notes": [] if api_key() else [KEY_HELP],
    }


def _when(value: Any) -> str | None:
    """A FACEIT time as UTC text. The docs don't state the unit: seconds, unless far too large for that."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, UTC).isoformat(timespec="minutes")
    except OverflowError, OSError, ValueError:
        return None


def check(app: App, ref: str | None = None, client: FaceitClient | None = None) -> dict[str, Any]:
    """Look one stored match up at FACEIT and compare its players with the demo's. Stores nothing in the catalog."""
    ids = demo_ids(app)
    mid = resolve_match_id(app, ref) if ref else next((m for m, v in ids.items() if v), None)
    fid = ids.get(mid) if mid else None
    if not mid or not fid:
        raise FaceitError(
            "no stored demo has a FACEIT match id in its file name" if not ref else f"{mid}: no FACEIT id"
        )
    client = client or make_client(app)
    data = client.get(f"matches/{fid}")
    with catalog.read(app.layout, app.timeout) as con:
        demo = {
            str(r[0]) for r in con.execute("SELECT steamid FROM match_players WHERE match_id = ?", [mid]).fetchall()
        }
        row = con.execute(
            "SELECT map_name, team_a_name, team_b_name FROM matches WHERE match_id = ?", [mid]
        ).fetchall()[0]
    teams = data.get("teams")
    teams = [t for t in teams.values() if isinstance(t, dict)] if isinstance(teams, dict) else []
    players = {
        str(p.get("game_player_id"))
        for t in teams
        for p in (t.get("roster") if isinstance(t.get("roster"), list) else [])
        if isinstance(p, dict) and p.get("game_player_id")
    }
    shared = len(demo & players)
    return {
        "match_id": mid,
        "faceit_match_id": fid,
        "demo": {"map": row[0], "teams": [row[1], row[2]], "players": len(demo)},
        "faceit": {
            "teams": [str(t.get("name")) for t in teams],
            "competition": data.get("competition_name"),
            "competition_type": data.get("competition_type"),
            "region": data.get("region"),
            "started_at": _when(data.get("started_at")),
            "started_at_raw": data.get("started_at"),
            "has_demo_url": bool(data.get("demo_url")),
            "has_voting": bool(data.get("voting")),
        },
        "shared_players": shared,
        "same_match": shared >= MIN_SHARED_PLAYERS,
        "rate_limit_headers": {k: v for k, v in client.last_headers.items() if "ratelimit" in k.replace("-", "")},
    }


def player_links(app: App, steamids: list[str], client: FaceitClient | None = None) -> dict[str, Any]:
    """FACEIT profile link and nickname per Steam id (Phase 13, D-120), cached 7 days. Needs the FACEIT key; the
    lookup is FACEIT's `players?game=cs2&game_player_id=<steamid>` (verified against FACEIT 2026-12-02)."""
    if not api_key():
        return {"links": {}, "why": "add a FACEIT key (Settings > Connections) for FACEIT links"}
    client = client or make_client(app)
    links: dict[str, Any] = {}
    problem = None
    for sid in steamids[:30]:
        try:
            p = client.get("players", {"game": "cs2", "game_player_id": str(sid)}, ttl=PROFILE_TTL_S)
        except FaceitError as exc:
            if exc.status == 404:
                links[str(sid)] = None
                continue
            problem = str(exc)
            break
        url = str(p.get("faceit_url") or "").replace("{lang}", "en")
        links[str(sid)] = {
            "nickname": p.get("nickname"),
            "url": url if url.startswith("https://www.faceit.com/") else None,
            "elo": ((p.get("games") or {}).get("cs2") or {}).get("faceit_elo"),
            "level": ((p.get("games") or {}).get("cs2") or {}).get("skill_level"),
        }
    out: dict[str, Any] = {"links": links}
    if problem:
        out["why"] = problem
    return out


# --- Phase 6b first part (D-121): FACEIT match details for stored demos -------------------------------------------
MATCH_TTL_S = 30 * 86400  # a finished FACEIT match does not change
TYPE_FROM_COMPETITION = {"championship": "official", "matchmaking": "pug"}


def _naive(value: Any) -> datetime | None:
    text = _when(value)
    return datetime.fromisoformat(text).replace(tzinfo=None) if text else None


def _norm_map(name: Any) -> str:
    s = str(name or "").strip().lower()
    return s if s.startswith("de_") or not s else f"de_{s}"


def link_details(
    data: dict[str, Any], demo_players: dict[str, str], map_name: str | None
) -> tuple[dict[str, Any] | None, str]:
    """Pure: is this FACEIT match reply the stored demo (8 of 10 players shared, same map)? Returns the row for
    `faceit_matches` (without match_id and fetched_at) and why, or (None, why not). `demo_players` is
    steamid -> team_key ("A"/"B") of the demo's players."""
    teams = data.get("teams") if isinstance(data.get("teams"), dict) else {}
    factions: dict[str, dict[str, Any]] = {
        k: v for k, v in teams.items() if k in ("faction1", "faction2") and isinstance(v, dict)
    }
    roster: dict[str, set[str]] = {}
    for k, t in factions.items():
        people = (t.get("roster") if isinstance(t.get("roster"), list) else []) or []
        # a substitute who played counts (FACEIT moves stand-ins there; checked on the owner's demos 2026-12-02)
        subs = t.get("substitutes") if isinstance(t.get("substitutes"), list) else []
        people = people + [p for p in subs if isinstance(p, dict) and p.get("playing") is True]
        roster[k] = {str(p.get("game_player_id")) for p in people if isinstance(p, dict) and p.get("game_player_id")}
    shared = sum(len(roster.get(k, set()) & set(demo_players)) for k in roster)
    if shared < MIN_SHARED_PLAYERS:
        return None, f"only {shared} players shared with the demo (at least {MIN_SHARED_PLAYERS} needed)"
    voting = data.get("voting") if isinstance(data.get("voting"), dict) else {}
    vmap = voting.get("map") if isinstance(voting.get("map"), dict) else {}
    picks = [p for p in (vmap.get("pick") or []) if isinstance(p, str)]
    pick = _norm_map(picks[0]) if len(picks) == 1 else None
    if pick and map_name and pick != _norm_map(map_name):
        return None, f"FACEIT's map is {pick}, the demo's {map_name}"
    # which faction is our team A: the one sharing most players with the demo's team A
    a_players = {s for s, k in demo_players.items() if k == "A"}
    overlap = {k: len(roster.get(k, set()) & a_players) for k in ("faction1", "faction2")}
    team_a = max(overlap, key=lambda k: overlap[k]) if any(overlap.values()) else None
    res = data.get("results") if isinstance(data.get("results"), dict) else {}
    score = res.get("score") if isinstance(res.get("score"), dict) else {}
    urls = [u for u in (data.get("demo_url") or []) if isinstance(u, str) and u.startswith("https://")]

    def _int(v: Any) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    import json

    row = {
        "faceit_match_id": str(data.get("match_id") or ""),
        "competition_id": data.get("competition_id"),
        "competition_name": data.get("competition_name"),
        "competition_type": data.get("competition_type"),
        "organizer_id": data.get("organizer_id"),
        "region": data.get("region"),
        "started_at": _naive(data.get("started_at")),
        "finished_at": _naive(data.get("finished_at")),
        "best_of": _int(data.get("best_of")),
        "match_round": _int(data.get("round")),
        "match_group": _int(data.get("group")),
        "map_pick": pick,
        "team_a_faction": team_a,
        "faction1_id": factions.get("faction1", {}).get("faction_id"),
        "faction1_name": factions.get("faction1", {}).get("name"),
        "faction2_id": factions.get("faction2", {}).get("faction_id"),
        "faction2_name": factions.get("faction2", {}).get("name"),
        "winner": res.get("winner") if res.get("winner") in ("faction1", "faction2") else None,
        "score1": _int(score.get("faction1")),
        "score2": _int(score.get("faction2")),
        "demo_urls": json.dumps(urls),
        "faceit_url": str(data.get("faceit_url") or "").replace("{lang}", "en") or None,
        "shared_players": shared,
    }
    return row, f"{shared} players shared" + (f", map {pick}" if pick else "")


def ensure_schema(app: App) -> None:
    """An older catalog gets `faceit_matches` (schema 8) before it is read or written."""
    from stratmax.version import CATALOG_SCHEMA_VERSION

    with catalog.read(app.layout, app.timeout) as con:
        v = con.execute("SELECT value FROM schema_meta WHERE key = 'catalog_schema_version'").fetchone()
    if v is None or int(v[0]) < CATALOG_SCHEMA_VERSION:
        catalog.migrate(app.layout, app.timeout)


def sync(app: App, refresh: bool = False, client: FaceitClient | None = None, search: bool = True) -> dict[str, Any]:
    """Link every stored demo whose file name has a FACEIT match id to that FACEIT match (D-121): its real start time
    becomes `played_at`, its competition `competition`, and the match type is filled only while it is unknown."""
    ensure_schema(app)
    ids = {m: f for m, f in demo_ids(app).items() if f}
    with catalog.read(app.layout, app.timeout) as con:
        done = {r[0] for r in con.execute("SELECT match_id FROM faceit_matches").fetchall()}
        info = {
            r[0]: {"map": r[1], "type": r[2], "teams": (r[3], r[4])}
            for r in con.execute(
                "SELECT match_id, map_name, match_type, team_a_name, team_b_name FROM matches"
            ).fetchall()
        }
        players: dict[str, dict[str, str]] = {}
        for mid, sid, key in con.execute("SELECT match_id, steamid, team_key FROM match_players").fetchall():
            players.setdefault(mid, {})[str(sid)] = str(key)
    todo = [m for m in ids if refresh or m not in done]
    out: dict[str, Any] = {
        "with_faceit_id": len(ids),
        "already_linked": len([m for m in ids if m in done]) if not refresh else 0,
        "linked": [],
        "not_linked": [],
        "type_set": [],
        "type_differs": [],
    }
    client = client or (make_client(app) if todo or search else None)
    if not todo:
        if search and client:
            _search(app, client, out)
        return out
    rows: list[tuple[str, dict[str, Any]]] = []
    for mid in todo:
        fid = ids[mid]
        try:
            data = client.get(f"matches/{fid}", ttl=MATCH_TTL_S)
        except FaceitError as exc:
            if exc.status in (401, 403) or exc.status is None:
                out["problem"] = str(exc)
                break
            out["not_linked"].append({"match_id": mid, "faceit_match_id": fid, "why": str(exc)})
            continue
        row, why = link_details(data, players.get(mid, {}), info.get(mid, {}).get("map"))
        if row is None:
            out["not_linked"].append({"match_id": mid, "faceit_match_id": fid, "why": why})
            continue
        rows.append((mid, row))
    store_links(app, rows, info, out)
    if search and not out.get("problem"):
        _search(app, client, out)
    out["about"] = (
        "a demo is linked only when at least 8 of its players are in the FACEIT match and the map is the one played; "
        "a match type you set is never changed"
    )
    return out


def store_links(app: App, rows: list[tuple[str, dict[str, Any]]], info: dict[str, Any], out: dict[str, Any]) -> None:
    """Write checked links (from `link_details`) and update the matches: date, competition, type only when unknown."""
    now = datetime.now(UTC).replace(tzinfo=None)
    if rows:
        cols = ["match_id", *rows[0][1].keys(), "fetched_at"]
        with catalog.write(app.layout, app.timeout) as con:
            for mid, row in rows:
                con.execute("DELETE FROM faceit_matches WHERE match_id = ?", [mid])
                con.execute(
                    f"INSERT INTO faceit_matches ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",  # noqa: S608
                    [mid, *row.values(), now],
                )
                con.execute(
                    "UPDATE matches SET played_at = COALESCE(?, played_at), "
                    "played_at_source = CASE WHEN ? IS NULL THEN played_at_source ELSE 'faceit' END, "
                    "competition = COALESCE(?, competition), faceit_match_id = ?, updated_at = ? WHERE match_id = ?",
                    [row["started_at"], row["started_at"], row["competition_name"], row["faceit_match_id"], now, mid],
                )
                current = info.get(mid, {}).get("type")
                suggested = TYPE_FROM_COMPETITION.get(str(row["competition_type"] or ""))
                if suggested and current in (None, "", "unknown"):
                    con.execute("UPDATE matches SET match_type = ? WHERE match_id = ?", [suggested, mid])
                    out["type_set"].append({"match_id": mid, "match_type": suggested})
                elif suggested and current != suggested:
                    out["type_differs"].append(
                        {"match_id": mid, "yours": current, "faceit": row["competition_type"], "kept": current}
                    )
                out["linked"].append(
                    {
                        "match_id": mid,
                        "teams": list(info.get(mid, {}).get("teams", ())),
                        "played_at": row["started_at"].isoformat(timespec="minutes") if row["started_at"] else None,
                        "competition": row["competition_name"],
                    }
                )


def _search(app: App, client: FaceitClient, out: dict[str, Any]) -> None:
    from stratmax.services.faceit_scout import find_links

    try:
        out["found_by_history"] = find_links(app, client)
    except FaceitError as exc:
        out["found_by_history"] = {"linked": [], "problem": str(exc)}
