"""The Overview's Next step card (D-131): setting StratMax up, one step at a time.

The owner: "a banner or card on the top of the Overview page. Once a step is complete, the banner/card changes to
the next needed step." Each step is checked from what is stored and set, never from clicks, so a step done some
other way (the CLI, Claude) counts too. A step can be skipped (kept in `data/setup_steps.json`); the card goes away
once every step is done or skipped. It replaces the first-run alerts (D-117).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from stratmax.services.core import App
from stratmax.storage import catalog

log = logging.getLogger("stratmax.setup")
STEPS = ("team", "faceit_key", "inbox", "demos", "faceit_sync", "benchmarks", "claude")


def _store(app: App) -> Path:
    return app.layout.root / "setup_steps.json"


def skipped(app: App) -> set[str]:
    try:
        d = json.loads(_store(app).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return set()
    return {s for s in (d.get("skipped") or []) if s in STEPS} if isinstance(d, dict) else set()


def skip(app: App, step: str, undo: bool = False) -> dict[str, Any]:
    if step not in STEPS:
        raise ValueError(f"no setup step {step!r}")
    s = skipped(app)
    s = s - {step} if undo else s | {step}
    path = _store(app)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"skipped": sorted(s)}, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return next_step(app)


def _has_server(path: Path, name: str = "stratmax") -> bool:
    """Whether a Claude config file lists StratMax as a server. Only that key is looked at; nothing is logged."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return False
    servers = d.get("mcpServers") if isinstance(d, dict) else None
    return isinstance(servers, dict) and name in servers


def claude_connected() -> bool:
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    return _has_server(home / ".claude.json") or _has_server(appdata / "Claude" / "claude_desktop_config.json")


def _team_step(app: App) -> dict[str, Any] | None:
    """None when done, else what to do."""
    from stratmax.services.analysis import AnalysisError
    from stratmax.services.myteam import MyTeamView

    s = app.settings
    shipped = s.project_root / "config" / "my_team.yaml"
    mine = s.config_dir / "my_team.yaml"
    if s.installed and shipped.is_file() and mine.is_file() and mine.read_bytes() == shipped.read_bytes():
        return {
            "text": "Tell StratMax about your team: its name, region, divisions and map pool.",
            "link": "/setup?o=team",
            "action": "Set up your team",
        }
    try:
        active = MyTeamView(app).current_actives()
    except AnalysisError:
        active = []
    if not active:
        return {
            "text": "Add your players (by Steam id or name), so StratMax finds your team in every demo.",
            "link": "/teams?o=roster",
            "action": "Add your players",
        }
    return None


def _own_matches(app: App) -> int:
    from stratmax.services.myteam import MyTeamView

    try:
        roster = [int(x) for x in MyTeamView(app).current_actives()]
    except Exception:
        return 0
    if not roster:
        return 0
    with catalog.read(app.layout, app.timeout) as con:
        return con.execute(
            "SELECT count(*) FROM (SELECT match_id FROM match_players WHERE list_contains(?, steamid) "
            "GROUP BY match_id, team_key HAVING count(*) >= 3)",
            [roster],
        ).fetchone()[0]


def _check(app: App, step: str) -> dict[str, Any] | None:
    """None when the step is done, else {text, link, action}."""
    from stratmax.services import faceit as F

    if step == "team":
        return _team_step(app)
    if step == "faceit_key":
        if F.api_key():
            return None
        return {
            "text": "Add your FACEIT API key. StratMax then gets each demo's real date and league, your next match, "
            "the demos you are missing and each division's teams.",
            "link": "/connections",
            "action": "Add the FACEIT key",
        }
    if step == "inbox":
        if any(p.is_dir() for p in app.settings.inbox.paths):
            return None
        return {
            "text": "Pick an inbox folder (for example a folder in Downloads): demos you put there are imported "
            "with one click.",
            "link": "/setup?o=inbox",
            "action": "Pick an inbox folder",
        }
    if step == "demos":
        if _own_matches(app):
            return None
        return {
            "text": "Import your team's demos (official matches, scrims, pugs): pick files or a folder, or use the "
            "inbox.",
            "link": "/demos",
            "action": "Import demos",
        }
    if step == "faceit_sync":
        if not F.api_key() or not _own_matches(app):
            return None  # needs the key and demos first (or the key step was skipped)
        F.ensure_schema(app)
        with catalog.read(app.layout, app.timeout) as con:
            if con.execute("SELECT count(*) FROM faceit_matches").fetchone()[0]:
                return None
        return {
            "text": "Link your demos to FACEIT: real dates, leagues and match types for your stored matches.",
            "link": "/setup?o=faceit",
            "action": "Run FACEIT sync",
        }
    if step == "benchmarks":
        from stratmax.services.benchmarks import list_presets

        refs = [p for p in list_presets(app)["presets"] if p["your_reference"]]
        empty = [p for p in refs if not p["matches_counted"]]
        if not empty:
            return None
        p = empty[0]
        return {
            "text": f"Collect benchmark demos for {p['name']} (your {p['your_reference']}): StratMax grades your "
            "players and team against them. The Benchmarks page walks through it.",
            "link": f"/benchmarks?preset={p['id']}",
            "action": "Set up benchmarks",
        }
    if step == "claude":
        if claude_connected():
            return None
        return {
            "text": "Connect StratMax to Claude, so you can ask it about your demos in Claude Code or Claude Desktop.",
            "link": "/setup?o=connect",
            "action": "Connect Claude",
        }
    raise ValueError(step)


TITLES = {
    "team": "Your team",
    "faceit_key": "FACEIT key",
    "inbox": "Inbox folder",
    "demos": "Import your demos",
    "faceit_sync": "Link them to FACEIT",
    "benchmarks": "Benchmarks",
    "claude": "Connect Claude",
}


def next_step(app: App) -> dict[str, Any]:
    """The first step not done and not skipped, with how far along the setup is; `step` is None when all is set."""
    skip_set = skipped(app)
    states = []
    for s in STEPS:
        try:
            todo = _check(app, s)
        except Exception:
            log.exception("setup step %s could not be checked", s)
            todo = None  # a broken check must not block the Overview
        states.append({"id": s, "title": TITLES[s], "done": todo is None, "skipped": s in skip_set, "todo": todo})
    nxt = next((x for x in states if not x["done"] and not x["skipped"]), None)
    return {
        "step": (
            {
                "id": nxt["id"],
                "number": STEPS.index(nxt["id"]) + 1,
                "title": nxt["title"],
                **nxt["todo"],
                "can_skip": nxt["id"] != "team",
            }
            if nxt
            else None
        ),
        "total": len(STEPS),
        "steps": [{k: x[k] for k in ("id", "title", "done", "skipped")} for x in states],
    }


__all__ = ["claude_connected", "next_step", "skip", "skipped"]
