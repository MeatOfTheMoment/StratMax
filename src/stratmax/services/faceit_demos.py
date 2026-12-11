"""Demo link list (Phase 6 step 4, D-125): my team's FACEIT league matches, and whether each one's demo is stored.

Checked with the owner's key (2026-12-02): `championships/{id}/matches?type=past` items carry `demo_url` (one per map
played; none for a forfeit). Those files sit on FACEIT's CDN and cannot be fetched without Downloads API access
(D-095), so the list links each match's room on faceit.com, where its demo can be downloaded by hand into the inbox.
Nothing is downloaded here. FACEIT's scoreboard view only.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from stratmax.faceit.client import FaceitClient, FaceitError
from stratmax.services import faceit as F
from stratmax.services import faceit_next as FN
from stratmax.services.core import App
from stratmax.storage import catalog

DAY = 86400
LIST_DAYS = 365
# Kept on this computer (data/cache/http.sqlite, D-126): a season that is over hardly changes, so its match list is
# asked again after DONE_TTL_S; a season with a match in the ACTIVE_DAYS before it was last asked, after ACTIVE_TTL_S.
DONE_TTL_S = 30 * DAY
ACTIVE_TTL_S = 3600
ACTIVE_DAYS = 21
PAGES = 10
SOURCE = "from FACEIT, scoreboard only"


def _local(ts: Any) -> str | None:
    """A FACEIT time (seconds) as local date and time, the way the owner reads it."""
    if isinstance(ts, bool) or not isinstance(ts, int | float) or ts <= 0:
        return None
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def is_bye(match: dict[str, Any], side: str) -> bool:
    other = (match.get("teams") or {}).get("faction2" if side == "faction1" else "faction1") or {}
    return str(other.get("faction_id") or "").lower() == "bye" or str(other.get("name") or "").lower() == "bye"


def demo_state(maps_on_faceit: int, stored_maps: int, status: str | None) -> str:
    """Pure: 'stored', 'partly stored', 'missing' or 'no demo on FACEIT' (a forfeit, or not played)."""
    if stored_maps and (not maps_on_faceit or stored_maps >= maps_on_faceit):
        return "stored"
    if stored_maps:
        return "partly stored"
    if not maps_on_faceit:
        return "no demo on FACEIT"
    return "missing"


def row(match: dict[str, Any], side: str, stored_maps: int) -> dict[str, Any]:
    """One finished league match as the list shows it (pure)."""
    teams = match.get("teams") or {}
    other = "faction2" if side == "faction1" else "faction1"
    res = match.get("results") if isinstance(match.get("results"), dict) else {}
    sc = res.get("score") if isinstance(res.get("score"), dict) else {}
    urls = [u for u in (match.get("demo_url") or []) if isinstance(u, str)]
    status = str(match.get("status") or "").lower() or None
    when = match.get("finished_at") or match.get("started_at") or match.get("scheduled_at")
    return {
        "date": _local(when),
        "against": (teams.get(other) or {}).get("name"),
        "league": match.get("competition_name"),
        "result": "win" if res.get("winner") == side else "loss" if res.get("winner") == other else None,
        "score": f"{sc.get(side, '?')}-{sc.get(other, '?')}" if sc else None,
        "maps_on_faceit": len(urls),
        "stored_maps": stored_maps,
        "demo": demo_state(len(urls), stored_maps, status),
        "match_room": str(match.get("faceit_url") or "").replace("{lang}", "en") or None,
    }


def league_matches(
    app: App, client: FaceitClient, now: float
) -> tuple[list[tuple[dict[str, Any], str]], int, list[str]]:
    """My team's finished league and tournament matches of the last year as FACEIT lists them, each with my team's
    side; also how many competitions were looked at and what failed."""
    ids, comps = FN.my_competitions(app, now, days=LIST_DAYS)
    roster = FN._roster(app)
    found = {c["id"]: c.get("name") for c in comps}
    problems: list[str] = []
    try:
        for cid, name in FN.history_competitions(client, ids, roster, now, LIST_DAYS).items():
            found.setdefault(cid, name)
    except FaceitError as exc:
        problems.append(f"player histories: {exc}")
    out: dict[str, tuple[dict[str, Any], str]] = {}
    for cid, name in found.items():
        items, err, asked_at = past_matches(client, cid, DONE_TTL_S)
        if is_active(items, asked_at):
            items, err, asked_at = past_matches(client, cid, ACTIVE_TTL_S)
        if err:
            problems.append(f"{name or cid}: {err}")
        for m in items:
            side = FN.our_side(m, ids, roster)
            started = m.get("started_at") or m.get("scheduled_at") or 0
            fresh = isinstance(started, int | float) and now - started < LIST_DAYS * DAY
            done = str(m.get("status") or "").lower() == "finished"
            if side and m.get("match_id") and fresh and done and not is_bye(m, side):
                out.setdefault(str(m["match_id"]), (m, side))
    return list(out.values()), len(found), problems


def past_matches(client: FaceitClient, cid: str, ttl: float) -> tuple[list[dict[str, Any]], str | None, float | None]:
    """A competition's finished matches (every page), an error if the first page failed, and when the oldest page
    used was asked from FACEIT."""
    items: list[dict[str, Any]] = []
    asked: float | None = None
    for page in range(PAGES):
        try:
            params = {"type": "past", "offset": 100 * page, "limit": 100}
            r = client.get(f"championships/{cid}/matches", params, ttl=ttl)
        except FaceitError as exc:
            # FACEIT refuses offsets past the end of some old seasons: stop quietly there
            return items, (str(exc) if page == 0 else None), asked
        if client.last_at is not None:
            asked = client.last_at if asked is None else min(asked, client.last_at)
        got = [x for x in r.get("items") or [] if isinstance(x, dict)]
        items += got
        if len(got) < 100:
            break
    return items, None, asked


def is_active(items: list[dict[str, Any]], asked_at: float | None) -> bool:
    """Pure: did the competition have a match in the ACTIVE_DAYS before its list was asked (so new ones can follow)?"""
    times = [
        t
        for m in items
        if isinstance(t := (m.get("finished_at") or m.get("started_at") or m.get("scheduled_at")), int | float)
    ]
    if not times or asked_at is None:
        return True
    return asked_at - max(times) < ACTIVE_DAYS * DAY


def as_history_item(match: dict[str, Any]) -> dict[str, Any]:
    """Pure: a listed league match in the shape of a player-history item (rosters as `players`), so the search for
    our own demos without an id can use it too (D-125)."""
    teams = match.get("teams") if isinstance(match.get("teams"), dict) else {}
    return {
        **match,
        "teams": {
            k: {**t, "players": t.get("roster") or t.get("players") or []}
            for k, t in teams.items()
            if isinstance(t, dict)
        },
    }


def my_league_matches(
    app: App,
    client: FaceitClient | None = None,
    only_missing: bool = False,
    now: float | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """My team's finished FACEIT league matches of the last year, each with whether its demo is stored. FACEIT's
    replies are kept on this computer (D-126); only the stored-or-not check is done fresh every time."""
    client = client or F.make_client(app)
    client.refresh = client.refresh or refresh
    now = now or time.time()
    listed, n_comps, problems = league_matches(app, client, now)
    with catalog.read(app.layout, app.timeout) as con:
        stored: dict[str, int] = {}
        for (fid,) in con.execute("SELECT faceit_match_id FROM faceit_matches").fetchall():
            stored[str(fid)] = stored.get(str(fid), 0) + 1
    rows = [row(m, side, stored.get(str(m["match_id"]), 0)) for m, side in listed]
    every = sorted(rows, key=lambda r: r["date"] or "", reverse=True)
    counts: dict[str, int] = {}
    for r in every:
        counts[r["demo"]] = counts.get(r["demo"], 0) + 1
    shown = [r for r in every if r["demo"] in ("missing", "partly stored")] if only_missing else every
    return {
        "counts": counts,
        "matches": shown,
        **({"problems": problems} if problems else {}),
        "notes": [
            f"{len(every)} league and tournament matches of your team on FACEIT in the last year (in {n_comps}"
            f" competitions), {counts.get('missing', 0)} without a stored demo",
            "open a match room and download its demo there (FACEIT allows no automatic downloads yet); put the file in"
            " your inbox folder, then Demos > Library: Import, then Settings > Connections > FACEIT sync",
            "a demo counts as stored once FACEIT sync has linked it",
            *([age] if (age := client.data_age_note()) else []),
        ],
        "source": SOURCE,
    }
