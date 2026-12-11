"""Which teams may get full scouting views from benchmark demos, and which of those demos (D-132).

A preset's `scouting:` names teams (by the name shown in the demos), or is `all`: every team in that preset's
benchmark demos. A scouted team's views use the benchmark demos it played in, also in the default scope; every other
view keeps benchmark demos out (CLAUDE.md: benchmark demos are for benchmarks).
"""

from __future__ import annotations

from typing import Any

from stratmax.services.core import App
from stratmax.storage import catalog


def _presets(app: App) -> list[Any]:
    from stratmax.benchmarks.presets import load_presets

    return list(load_presets(app.settings.config_dir).values())


def scouted_matches(app: App, team: str) -> tuple[str | None, dict[str, list[str]]]:
    """(the team's name as the demos show it, {preset id: benchmark match ids it played}) for the presets that scout
    it. The name is matched exactly (case aside), else as a part of one name only, like other team views."""
    presets = [p for p in _presets(app) if p.scout_all or p.scouting]
    ref = (team or "").strip().lower()
    if not presets or not ref:
        return None, {}
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT DISTINCT t.team_name, s.preset_id, t.match_id FROM match_teams t JOIN match_scopes s "
            "USING (match_id) WHERE s.scope = 'benchmark' AND t.team_name IS NOT NULL "
            "AND coalesce(t.is_my_team, false) = false"
        ).fetchall()
    exact = [r for r in rows if r[0].lower() == ref]
    hits = exact or [r for r in rows if ref in r[0].lower()]
    names = {r[0] for r in hits}
    if len(names) != 1:
        return None, {}
    name = names.pop()
    out: dict[str, list[str]] = {}
    for p in presets:
        if p.scout_all or name.lower() in {t.lower() for t in p.scouting}:
            ids = sorted({r[2] for r in hits if r[1] == p.id})
            if ids:
                out[p.id] = ids
    return name, out


def scouted_by(app: App, name: str) -> list[str]:
    """Presets that scout this team (by its name in the demos): a listed name, or a preset with `scouting: all` that
    has a demo of this team."""
    return list(scouted_matches(app, name)[1]) or [
        p.id for p in _presets(app) if name.lower() in {t.lower() for t in p.scouting}
    ]


def scouted_teams(app: App) -> dict[str, dict[str, Any]]:
    """Every scouted team that has benchmark demos: {name: {"matches": n, "last": played_at, "maps": [...]}}."""
    presets = [p for p in _presets(app) if p.scout_all or p.scouting]
    if not presets:
        return {}
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT DISTINCT t.team_name, s.preset_id, t.match_id, m.played_at, m.map_name FROM match_teams t "
            "JOIN match_scopes s USING (match_id) JOIN matches m USING (match_id) WHERE s.scope = 'benchmark' "
            "AND t.team_name IS NOT NULL AND coalesce(t.is_my_team, false) = false"
        ).fetchall()
    allow = {p.id: (p.scout_all, {t.lower() for t in p.scouting}) for p in presets}
    seen: dict[str, dict[str, Any]] = {}
    for name, pid, mid, played, map_name in rows:
        every, listed = allow.get(pid, (False, set()))
        if not (every or name.lower() in listed):
            continue
        t = seen.setdefault(name, {"ids": set(), "last": None, "maps": set()})
        t["ids"].add(mid)
        t["maps"].add(map_name)
        if played and (t["last"] is None or played > t["last"]):
            t["last"] = played
    return {n: {"matches": len(t["ids"]), "last": t["last"], "maps": sorted(t["maps"])} for n, t in seen.items()}


__all__ = ["scouted_by", "scouted_matches", "scouted_teams"]
