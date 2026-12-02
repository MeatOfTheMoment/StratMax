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
