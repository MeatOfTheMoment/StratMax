"""The Benchmarks page (D-131): the whole benchmark job for one preset, as the page's numbered cards.

1. the preset and its demos per map, 2. its teams, 3. its maps and how many maps per team, 4. what is still to
download, 5. its inbox folder, 6. refresh. The teams of a FACEIT division come from `faceit_div` (D-130); everything
here only reads or sets what the want-list and presets already keep (Phase 4c).
"""

from __future__ import annotations

from typing import Any

from stratmax.queries.load import norm_map
from stratmax.services.core import App
from stratmax.storage import catalog

ORDER = {"target division": 0, "current division": 1, "tier 1": 2}


def _level(raw: dict[str, Any]) -> float:
    """A preset's `level` (config/presets/*.yaml: lowest skill first); a preset without one goes after the others."""
    try:
        return float(raw.get("level"))
    except TypeError, ValueError:
        return 50.0


def _map_pool(app: App) -> list[str]:
    from stratmax.ingest.inbox import Inbox

    return Inbox(app.ingestor).map_pool()


def page(app: App, preset: str | None = None) -> dict[str, Any]:
    """Everything the page's cards show for one preset (by default the team's target division)."""
    from stratmax.benchmarks.presets import load_presets
    from stratmax.services import faceit_div as FD
    from stratmax.services.benchmarks import list_presets, preset_status
    from stratmax.services.core import inbox_folders
    from stratmax.services.wantlist import get_targets, want_list

    loaded = load_presets(app.settings.config_dir)
    presets = sorted(list_presets(app)["presets"], key=lambda p: (_level(loaded[p["id"]].raw), p["name"].lower()))
    if not presets:
        raise ValueError("no benchmark presets: add one under Benchmarks > presets")
    ids = [p["id"] for p in presets]
    if preset and preset not in ids:
        raise ValueError(f"no preset {preset!r}")
    default = min(presets, key=lambda x: ORDER.get(x["your_reference"] or "", 9))["id"]  # the target division
    chosen = preset or default
    p = next(x for x in presets if x["id"] == chosen)
    full = loaded[chosen]
    targets = get_targets(app).get(chosen) or {"teams": [], "maps": [], "per_team_per_map": 5}
    wl = (want_list(app, chosen)["want_lists"] or [{}])[0]
    folders = inbox_folders(app)
    bench = [
        {**b, "inbox": f["path"]} for f in folders["folders"] for b in f["benchmark_folders"] if b["preset"] == chosen
    ]
    pool = _map_pool(app)
    maps = list(dict.fromkeys([*pool, *targets["maps"], *[m for m in (p["by_map"] or {})]]))
    return {
        "presets": [
            {"id": x["id"], "name": x["name"], "reference": x["your_reference"], "counted": x["matches_counted"]}
            for x in presets
        ],
        "preset": {**p, "faceit_division": bool(FD.division_key(full))},
        "scouting": {"all": full.scout_all, "teams": list(full.scouting)},
        "status": preset_status(app, chosen),
        "targets": targets,
        "maps": [{"map": m, "in_pool": m in pool} for m in maps],
        "want": {
            "by_team_and_map": wl.get("by_team_and_map", []),
            "missing_maps": wl.get("missing_maps", 0),
            "checklist": wl.get("checklist", []),
        },
        "inbox": {
            "folders": bench,
            "map_folders": folders["map_folders"],
            "waiting": sum(b["demo_files"] for b in bench),
        },
    }


def save_maps(app: App, preset: str, maps: list[str], per_team_per_map: int) -> dict[str, Any]:
    """Set a preset's target maps (an empty list clears them) and maps per team per map; its teams stay."""
    from stratmax.services.wantlist import _now, _preset, get_targets

    _preset(app, preset)
    n = int(per_team_per_map)
    if not 1 <= n <= 50:
        raise ValueError("maps per team per map must be between 1 and 50")
    clean = sorted({norm_map(m) for m in maps if m and str(m).strip()})
    cur = get_targets(app).get(preset) or {"teams": [], "maps": [], "per_team_per_map": 5}
    with catalog.write(app.layout, app.timeout) as con:
        con.execute(
            "INSERT OR REPLACE INTO preset_targets VALUES (?, ?, ?, ?, ?)", [preset, cur["teams"], clean, n, _now()]
        )
    return {"preset": preset, "teams": cur["teams"], "maps": clean, "per_team_per_map": n}


def save_teams(app: App, preset: str, teams: list[str]) -> dict[str, Any]:
    """Set a preset's target teams by name (for presets that are not a FACEIT division, such as tier 1)."""
    from stratmax.services.wantlist import _now, _preset, get_targets

    _preset(app, preset)
    clean = sorted({t.strip() for t in teams if t and t.strip()}, key=str.lower)
    if len(clean) > 100:
        raise ValueError("give up to 100 teams")
    cur = get_targets(app).get(preset) or {"teams": [], "maps": [], "per_team_per_map": 5}
    with catalog.write(app.layout, app.timeout) as con:
        con.execute(
            "INSERT OR REPLACE INTO preset_targets VALUES (?, ?, ?, ?, ?)",
            [preset, clean, cur["maps"], int(cur["per_team_per_map"] or 5), _now()],
        )
    return {"preset": preset, "teams": clean, "maps": cur["maps"], "per_team_per_map": cur["per_team_per_map"]}


def save_scouting(app: App, preset: str, every_team: bool) -> dict[str, Any]:
    """The switch "scout every team in these demos" (D-132): `scouting: all` in the preset's yaml, or no teams."""
    from stratmax.services.app_actions import preset_save
    from stratmax.services.wantlist import _preset

    _preset(app, preset)
    preset_save(app, {"id": preset, "scouting": ["all"] if every_team else []})
    return {"preset": preset, "all": every_team}


__all__ = ["page", "save_maps", "save_scouting", "save_teams"]
