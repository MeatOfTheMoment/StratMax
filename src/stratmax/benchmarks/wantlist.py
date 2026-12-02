"""Want-lists for benchmark presets (Phase 4c, D-082). Pure functions.

No HLTV access ever happens here (CLAUDE.md): the owner pastes HLTV match page URLs and downloads demos by hand.
A URL is only checked for its shape and its slug ("furia-vs-falcons-blast-...") is kept as a hint; demos are matched to
want-list entries by the team names inside the demo, never by file names.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urlparse

_MATCH_PATH = re.compile(r"^/matches/(\d+)/([a-z0-9-]+)/?$")


def norm(name: str | None) -> str:
    """Lowercase letters and digits only: "Team Vitality" -> "teamvitality"."""
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def parse_hltv_url(url: str) -> dict[str, Any]:
    """Check an HLTV match page URL and read the hint in its slug. Raises ValueError for anything else."""
    u = urlparse(url.strip())
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or host not in ("hltv.org", "www.hltv.org"):
        raise ValueError("give an HLTV match page, like https://www.hltv.org/matches/1234567/team-a-vs-team-b-event")
    m = _MATCH_PATH.match(u.path)
    if not m:
        raise ValueError("that HLTV link isn't a match page (it should look like /matches/<number>/<teams-and-event>)")
    slug = m.group(2)
    a, _, rest = slug.partition("-vs-")
    return {
        "hltv_id": int(m.group(1)),
        "url": f"https://www.hltv.org/matches/{m.group(1)}/{slug}",
        "slug": slug,
        "team_a": a.replace("-", " ") if rest else None,
        "team_b_hint": rest.split("-")[0] if rest else None,  # where team B's name ends isn't knowable from the slug
    }


def same_team(demo_name: str | None, wanted: str) -> bool:
    a, b = norm(demo_name), norm(wanted)
    return bool(a and b) and (a == b or a in b or b in a)


def item_matches(slug: str, team_a: str | None, team_b: str | None) -> bool:
    """Both team names from the demo appear in the HLTV slug."""
    s = norm(slug)
    return bool(norm(team_a)) and bool(norm(team_b)) and norm(team_a) in s and norm(team_b) in s


def needs(targets: dict[str, Any], kept: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For each target team and map: how many maps the preset counts now and how many are still missing.

    kept: counted matches with map_name, team_a_name, team_b_name, played_at."""
    rows = []
    for team in targets.get("teams") or []:
        for m in targets.get("maps") or []:
            have = [
                k
                for k in kept
                if k["map_name"] == m and (same_team(k["team_a_name"], team) or same_team(k["team_b_name"], team))
            ]
            want = int(targets.get("per_team_per_map") or 0)
            newest = max((k["played_at"] for k in have if k.get("played_at")), default=None)
            rows.append(
                {
                    "team": team,
                    "map": m,
                    "have": len(have),
                    "want": want,
                    "missing": max(want - len(have), 0),
                    "newest": newest.isoformat(sep=" ", timespec="minutes") if newest else None,
                    "find_on_hltv": f"https://www.hltv.org/search?query={quote(team)}",
                }
            )
    return rows


__all__ = ["item_matches", "needs", "norm", "parse_hltv_url", "same_team"]
