"""Want-lists and refresh for benchmark presets (Phase 4c, D-082, D-083).

Targets (teams, maps, how many recent maps each) live in the catalog per preset; the checklist shows what's missing
with links the owner opens by hand (no HLTV automation, D-014). After every ingest, new matches are compared with the
want-lists by the team names inside the demo: a match that fits a pasted HLTV link or a target team is tagged
`benchmark:<preset>` and ticked off; anything else is reported so the owner can decide.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import polars as pl

from stratmax.benchmarks import wantlist as W
from stratmax.benchmarks.presets import Preset, apply_rules, load_presets
from stratmax.queries.load import MatchFilter, norm_map, select_matches
from stratmax.services.core import App, NotFound
from stratmax.storage import catalog
from stratmax.version import CATALOG_SCHEMA_VERSION

STATUSES = ("wanted", "got", "skipped")
READING = (
    "StratMax never downloads from HLTV: open the links, download the demos yourself and drop them in the inbox "
    "(or menu 1.1). Arriving demos are matched by the team names inside them and ticked off."
)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _preset(app: App, preset: str) -> Preset:
    ps = load_presets(app.settings.config_dir)
    if preset not in ps:
        raise ValueError(f"no preset {preset!r}; presets: {', '.join(ps)}")
    return ps[preset]


# --- targets and items -------------------------------------------------------------------------------------------


def _ready(app: App) -> None:
    """Bring an older catalog up to date first (the want-list tables came with catalog schema 4)."""
    with catalog.read(app.layout, app.timeout) as con:
        v = con.execute("SELECT value FROM schema_meta WHERE key = 'catalog_schema_version'").fetchone()
    if v is None or int(v[0]) < CATALOG_SCHEMA_VERSION:
        catalog.migrate(app.layout, app.timeout)


def get_targets(app: App) -> dict[str, dict[str, Any]]:
    _ready(app)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute("SELECT preset_id, teams, maps, per_team_per_map FROM preset_targets").fetchall()
    return {p: {"teams": list(t or []), "maps": list(m or []), "per_team_per_map": n} for p, t, m, n in rows}


def set_targets(
    app: App,
    preset: str,
    teams: list[str] | None = None,
    maps: list[str] | None = None,
    per_team_per_map: int | None = None,
    add: bool = False,
) -> dict[str, Any]:
    """Set (or with add=True extend) a preset's want-list targets."""
    _preset(app, preset)
    cur = get_targets(app).get(preset, {"teams": [], "maps": [], "per_team_per_map": 5})
    clean_teams = [t.strip() for t in teams or [] if t and t.strip()]
    clean_maps = [norm_map(m) for m in maps or [] if m and m.strip()]
    new_teams = sorted(set(cur["teams"]) | set(clean_teams)) if add else (clean_teams or cur["teams"])
    new_maps = sorted(set(cur["maps"]) | set(clean_maps)) if add else (clean_maps or cur["maps"])
    n = per_team_per_map if per_team_per_map is not None else cur["per_team_per_map"]
    if n is None or not 1 <= int(n) <= 50:
        raise ValueError("maps per team per map must be between 1 and 50")
    with catalog.write(app.layout, app.timeout) as con:
        con.execute(
            "INSERT OR REPLACE INTO preset_targets VALUES (?, ?, ?, ?, ?)",
            [preset, new_teams, new_maps, int(n), _now()],
        )
    return {"preset": preset, "teams": new_teams, "maps": new_maps, "per_team_per_map": int(n)}


def add_item(app: App, preset: str, url: str, map_name: str | None = None, note: str | None = None) -> dict[str, Any]:
    _preset(app, preset)
    _ready(app)
    info = W.parse_hltv_url(url)
    with catalog.write(app.layout, app.timeout) as con:
        dup = con.execute(
            "SELECT item_id FROM want_list_items WHERE preset_id = ? AND url = ?", [preset, info["url"]]
        ).fetchone()
        if dup:
            return {"item_id": dup[0], "added": False, "url": info["url"], "note": "already on the want-list"}
        row = con.execute(
            "INSERT INTO want_list_items (preset_id, url, team_a, team_b, map_name, status, match_ids, note, "
            "added_at, updated_at) VALUES (?, ?, ?, ?, ?, 'wanted', [], ?, ?, ?) RETURNING item_id",
            [preset, info["url"], info["team_a"], info["team_b_hint"], norm_map(map_name), note, _now(), _now()],
        ).fetchone()
    return {"item_id": row[0], "added": True, "url": info["url"], "teams_hint": info["slug"]}


def set_item_status(app: App, item_id: int, status: str) -> dict[str, Any]:
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    with catalog.write(app.layout, app.timeout) as con:
        row = con.execute(
            "UPDATE want_list_items SET status = ?, updated_at = ? WHERE item_id = ? RETURNING url",
            [status, _now(), int(item_id)],
        ).fetchone()
    if not row:
        raise NotFound(f"no want-list item {item_id}")
    return {"item_id": int(item_id), "status": status, "url": row[0]}


def _items(app: App, preset: str | None = None) -> list[dict[str, Any]]:
    _ready(app)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT item_id, preset_id, url, team_a, team_b, map_name, status, match_ids, note, added_at "
            "FROM want_list_items" + (" WHERE preset_id = ?" if preset else "") + " ORDER BY item_id",
            [preset] if preset else [],
        ).fetchall()
    keys = ["item_id", "preset", "url", "team_a", "team_b_hint", "map", "status", "match_ids", "note", "added_at"]
    out = [dict(zip(keys, r, strict=True)) for r in rows]
    for o in out:
        o["match_ids"] = list(o["match_ids"] or [])
        o["added_at"] = str(o["added_at"]) if o["added_at"] else None
    return out


def _kept(app: App, p: Preset) -> tuple[pl.DataFrame, pl.DataFrame]:
    m = select_matches(app.layout, MatchFilter(scope=f"benchmark:{p.id}"), app.timeout)
    if m.height == 0:
        return m, m.with_columns(reason=pl.lit(None, dtype=pl.String))
    return apply_rules(m, p)


def want_list(app: App, preset: str | None = None) -> dict[str, Any]:
    """What each preset still needs: per target team and map, and the pasted HLTV pages still to download."""
    ps = load_presets(app.settings.config_dir)
    targets = get_targets(app)
    chosen = [preset] if preset else sorted(set(targets) | {i["preset"] for i in _items(app)})
    if preset:
        _preset(app, preset)
    out = []
    for pid in chosen:
        p = ps.get(pid)
        if p is None:
            continue
        kept, _left = _kept(app, p)
        t = targets.get(pid)
        need = W.needs(t, kept.to_dicts()) if t else []
        items = _items(app, pid)
        out.append(
            {
                "preset": pid,
                "name": p.name,
                "targets": t or {"missing": "no targets yet: set teams, maps and how many maps per team"},
                "missing_maps": sum(r["missing"] for r in need),
                "by_team_and_map": need,
                "checklist": [i for i in items if i["status"] == "wanted"],
                "done": [i for i in items if i["status"] == "got"],
                "skipped": [i for i in items if i["status"] == "skipped"],
            }
        )
    return {"want_lists": out, "notes": [READING]}


# --- after ingest ----------------------------------------------------------------------------------------------------


def after_ingest(app: App, match_ids: list[str]) -> list[dict[str, Any]]:
    """Match newly stored matches to the want-lists (by team names inside the demo) and tag/tick them off."""
    from stratmax.services.core import scope_add
    from stratmax.services.myteam import MyTeamView

    if not match_ids:
        return []
    targets = get_targets(app)
    items = [i for i in _items(app) if i["status"] == "wanted"]
    if not targets and not items:
        return []
    ms = select_matches(app.layout, MatchFilter(scope="all", match_ids=tuple(match_ids)), app.timeout)
    try:
        ours = set(MyTeamView(app).pairs(ms)["match_id"].to_list())
    except Exception:
        ours = set()
    results = []
    for m in ms.to_dicts():
        mid, a, b, mp = m["match_id"], m["team_a_name"], m["team_b_name"], m["map_name"]
        if mid in ours:
            continue  # the owner's own matches are never benchmarks
        hits: list[str] = []
        for it in items:
            if W.item_matches(it["url"].rsplit("/", 1)[-1], a, b) and (not it["map"] or it["map"] == mp):
                with catalog.write(app.layout, app.timeout) as con:
                    con.execute(
                        "UPDATE want_list_items SET status = 'got', "
                        "match_ids = list_distinct(list_append(match_ids, ?)), updated_at = ? WHERE item_id = ?",
                        [mid, _now(), it["item_id"]],
                    )
                scope_add(app, mid, "benchmark", it["preset"])
                hits.append(f"ticked off want-list item {it['item_id']} ({it['url']}) for {it['preset']}")
        for pid, t in targets.items():
            if mp in (t.get("maps") or []) and any(
                W.same_team(a, x) or W.same_team(b, x) for x in t.get("teams") or []
            ):
                scope_add(app, mid, "benchmark", pid)
                hits.append(f"counted for {pid}: {a} vs {b} on {mp} is a target")
        results.append(
            {
                "match_id": mid,
                "teams": f"{a} vs {b}",
                "map": mp,
                "want_list": sorted(set(hits))
                or [
                    "not on any want-list. If it is a benchmark demo, tag it: "
                    f"stratmax scope add {mid} benchmark --preset tier1"
                ],
            }
        )
    return results


# --- refresh --------------------------------------------------------------------------------------------------------


def refresh(app: App, preset: str | None = None) -> dict[str, Any]:
    """New, stale and missing benchmark data per preset; matches outside the rules stay stored (archived)."""
    from stratmax.ingest.pipeline import outdated_matches

    ps = load_presets(app.settings.config_dir)
    chosen = [ps[preset]] if preset else list(ps.values())
    if preset and preset not in ps:
        raise ValueError(f"no preset {preset!r}")
    targets = get_targets(app)  # also brings the catalog up to date
    today = date.today()
    report = []
    with catalog.read(app.layout, app.timeout) as con:
        last = dict(con.execute("SELECT key, value FROM schema_meta WHERE key LIKE 'refresh:%'").fetchall())
        added = con.execute(
            "SELECT preset_id, match_id, added_at FROM match_scopes WHERE scope = 'benchmark'"
        ).fetchall()
    for p in chosen:
        kept, left = _kept(app, p)
        since = last.get(f"refresh:{p.id}")
        new = [m for pid, m, at in added if pid == p.id and (since is None or str(at) > since)]
        stale = []
        if p.max_age_days and kept.height:
            soon = today - timedelta(days=int(p.max_age_days * 0.75))
            for r in kept.to_dicts():
                d = r["played_at"].date() if r.get("played_at") else None
                if d and d < soon:
                    stale.append({"match_id": r["match_id"], "map": r["map_name"], "played": d.isoformat()})
        t = targets.get(p.id)
        need = W.needs(t, kept.to_dicts()) if t else []
        report.append(
            {
                "preset": p.id,
                "name": p.name,
                "counted": kept.height,
                "new_since_last_refresh": new,
                "ageing_out_soon": stale,
                "archived": [
                    {"match_id": r["match_id"], "map": r["map_name"], "why": r["reason"]} for r in left.to_dicts()
                ],
                "missing_maps": sum(r["missing"] for r in need),
                "last_refresh": since,
            }
        )
    outdated = outdated_matches(app.layout, app.timeout)
    stamp = _now().isoformat(timespec="seconds")
    with catalog.write(app.layout, app.timeout) as con:
        for p in chosen:
            con.execute("INSERT OR REPLACE INTO schema_meta VALUES (?, ?)", [f"refresh:{p.id}", stamp])
    return {
        "presets": report,
        "needs_reingest": outdated,
        "notes": [
            "archived = stored but not counted under the preset's rules (too old, before a patch, over the per-team "
            "limit); nothing is deleted",
            "ageing out soon = older than three quarters of the preset's max age",
            'weekly: Windows Task Scheduler can run `uv run --project "<StratMax folder>" stratmax refresh`',
        ],
    }


__all__ = ["add_item", "after_ingest", "get_targets", "refresh", "set_item_status", "set_targets", "want_list"]
