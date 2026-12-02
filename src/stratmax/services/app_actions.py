"""The app's own screens that are not MCP tools (Phase 12b, D-116): team settings, the setup check, connecting
Claude, the money recheck, FACEIT status, export to CS2, watching the inbox while the app is open, and the team
notes with private ones (shown only on this computer's page, never sent anywhere).

Each action is `fn(app, args) -> dict`. The menu (`review/menu.py`) lists them with a small argument schema so the
category pages build their forms the same way as for MCP tools.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App

log = logging.getLogger("stratmax.app")
TEAM_KEYS = ("name", "region", "current_division", "target_division")
MAP_RE = re.compile(r"^de_[a-z0-9_]{2,30}$")
CRLF, LF = "\r\n", "\n"


# --- team settings (config/my_team.yaml, comments kept)
def _yaml_scalar(v: str) -> str:
    v = v.strip()
    if not v or re.search(r"[:#\[\]{},&*!|>'\"%@`]", v) or v.lower() in ("null", "true", "false", "yes", "no"):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return v


def _set_line(text: str, key: str, value: str, indent: str = "  ") -> str:
    """Replace one `key: value` line's value, keeping its comment (LF text)."""
    pat = re.compile(rf"^({indent}{key}:[ \t]*)([^#\n]*?)([ \t]*(#.*)?)$", re.M)
    if not pat.search(text):
        raise AnalysisError(f"the file has no {key!r} line to change")
    return pat.sub(lambda m: m.group(1) + value + (m.group(3) or ""), text, count=1)


def team_settings(app: App, _args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services.myteam import MyTeamView

    v = MyTeamView(app)
    t = v.config.team
    return {
        "name": t.name,
        "aliases": t.aliases,
        "region": t.region,
        "current_division": t.current_division,
        "target_division": t.target_division,
        "map_pool": t.map_pool,
        "min_roster_players": v.config.recognition.min_roster_players,
        "file": str(app.settings.config_dir / "my_team.yaml"),
        "division_choices": division_choices(app, t.region),
        "notes": [
            "divisions come from the benchmark presets of your region (Setup > Benchmark presets: make your own)",
            "the map pool order is yours: it decides the order maps are shown in and which maps the alerts check",
            "the roster changes on Teams, Roster",
        ],
    }


def division_choices(app: App, region: str | None = None) -> list[str]:
    """Divisions a team can pick: those of the division presets (of `region`, when given)."""
    from stratmax.benchmarks.presets import load_presets

    ps = load_presets(app.settings.config_dir).values()
    return sorted({p.division for p in ps if p.division and (not region or p.region.lower() == region.lower())})


def save_team_settings(app: App, args: dict[str, Any]) -> dict[str, Any]:
    """Change the team's name, aliases, region, divisions, map pool (in order) and recognition rule in
    config/my_team.yaml. Only those lines change; comments stay."""
    from stratmax.settings.team import load_my_team

    path = app.settings.config_dir / "my_team.yaml"
    raw = path.read_bytes().decode("utf-8")
    crlf = CRLF in raw
    text = raw.replace(CRLF, LF)
    new = text

    def set_line(key: str, value: str, indent: str = "  ") -> None:
        nonlocal new
        new = _set_line(new, key, value, indent)

    region = str(args.get("region") or "").strip() or team_settings(app, {})["region"]
    for k in ("current_division", "target_division"):
        d = str(args.get(k) or "").strip()
        if d:
            choices = division_choices(app, region)
            hit = next((c for c in choices if c.lower() == d.lower()), None)
            if hit is None:
                raise AnalysisError(
                    f"no benchmark preset for division {d!r} in region {region}: pick one of "
                    f"{', '.join(choices) or '(none yet)'}, or make the preset first (Setup > Benchmark presets)"
                )
            args = {**args, k: hit}
    for k in TEAM_KEYS:
        if args.get(k) not in (None, ""):
            val = str(args[k]).strip()
            if len(val) > 60:
                raise AnalysisError(f"{k} is at most 60 characters")
            set_line(k, _yaml_scalar(val))
    if args.get("aliases") is not None:
        al = [str(a).strip() for a in args["aliases"] if str(a).strip()][:10]
        set_line("aliases", "[" + ", ".join(_yaml_scalar(a) for a in al) + "]")
    if args.get("map_pool") is not None:
        pool = []
        for m in args["map_pool"]:
            m = str(m).strip().lower()
            m = m if m.startswith("de_") else f"de_{m}"
            if not MAP_RE.match(m):
                raise AnalysisError(f"{m!r} is not a map name like de_nuke")
            if m not in pool:
                pool.append(m)
        if not pool or len(pool) > 12:
            raise AnalysisError("the map pool needs 1 to 12 maps")
        set_line("map_pool", "[" + ", ".join(pool) + "]")
    if args.get("min_roster_players") not in (None, ""):
        n = int(args["min_roster_players"])
        if not 1 <= n <= 5:
            raise AnalysisError("min roster players is 1 to 5")
        set_line("min_roster_players", str(n))
    if new == text:
        return {"changed": False, **team_settings(app, {})}
    import tempfile

    with tempfile.TemporaryDirectory() as probe:  # the changed file must still load before it replaces the old one
        (Path(probe) / "my_team.yaml").write_text(new, encoding="utf-8")
        try:
            load_my_team(Path(probe))
        except Exception as exc:
            raise AnalysisError(f"the change would break my_team.yaml: {exc}") from exc
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes((new.replace(LF, CRLF) if crlf else new).encode("utf-8"))
    tmp.replace(path)
    log.info("my_team.yaml changed from the app")
    return {"changed": True, **team_settings(app, {})}


def change_inbox(app: App, args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services.core import change_inbox as ch

    path = str(args.get("path") or "").strip()
    if not path:
        raise AnalysisError("give a folder")
    mode = str(args.get("mode") or "add")
    if mode not in ("set", "add", "remove"):
        raise AnalysisError("mode is set, add or remove")
    return ch(app, path, mode, bool(args.get("create")))


# --- setup and connections
def setup_check(app: App, _args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.ingest.unpack import default_rar_tool
    from stratmax.storage import catalog
    from stratmax.storage.lock import DatabaseBusy
    from stratmax.version import INGEST_SCHEMA_VERSION

    s = app.settings
    checks = [{"check": "config", "ok": True, "detail": str(s.config_dir)}]
    try:
        version = catalog.migrate(app.layout, app.timeout)
        with catalog.read(app.layout, app.timeout) as con:
            n = con.execute("SELECT count(*) FROM matches").fetchone()[0]
            old = con.execute(
                "SELECT count(*) FROM matches WHERE coalesce(ingest_schema_version, 0) < ?", [INGEST_SCHEMA_VERSION]
            ).fetchone()[0]
        checks.append(
            {"check": "database", "ok": True, "detail": f"{app.layout.catalog} (schema {version}, {n} matches)"}
        )
        checks.append(
            {
                "check": "matches up to date",
                "ok": old == 0,
                "detail": "all read by this StratMax" if not old else f"{old} to rebuild: stratmax reingest --outdated",
            }
        )
    except DatabaseBusy as exc:
        checks.append({"check": "database", "ok": False, "detail": str(exc)})
    tool = s.extraction.rar_tool if s.extraction.rar_tool != "auto" else default_rar_tool()
    checks.append({"check": "rar tool", "ok": bool(tool) and Path(tool).exists(), "detail": tool or "not found"})
    for p in s.inbox.paths:
        checks.append(
            {"check": "inbox", "ok": p.is_dir(), "detail": str(p) + ("" if p.is_dir() else " (does not exist)")}
        )
    synced = any(k in str(s.data_dir).lower() for k in ("onedrive", "dropbox", "google drive"))
    checks.append({"check": "data folder not cloud-synced", "ok": not synced, "detail": str(s.data_dir)})
    awpy = Path.home() / ".awpy"
    checks.append({"check": "map files (awpy)", "ok": awpy.is_dir(), "detail": str(awpy)})
    return {"checks": checks, "all_ok": all(c["ok"] for c in checks)}


def claude_connection(app: App, _args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.mcp_server import setup

    root = app.settings.project_root
    cmd = setup.launch_command(root)
    return {
        "launch_command": " ".join(f'"{c}"' if " " in c else c for c in cmd),
        "claude_desktop_config": setup.desktop_config_text(root),
        "claude_desktop_file": r"%APPDATA%\Claude\claude_desktop_config.json",
        "notes": ["'Connect Claude Code' below adds StratMax to Claude Code for your Windows user"],
    }


def connect_claude_code(app: App, _args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.mcp_server import setup

    ok, msg = setup.connect_claude_code(app.settings.project_root)
    if not ok:
        raise AnalysisError(msg)
    return {"connected": True, "message": msg, "next": "restart Claude Code; /mcp inside it shows StratMax"}


def money_recheck(app: App, args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services import economy

    rows = economy.recheck(app, [str(m) for m in args.get("matches") or []] or None)
    return {
        "matches": [
            {
                "match_id": r["match_id"],
                "checks": r["checks"],
                "passed": r["passed"],
                "rounds": r["rounds"],
                "rounds_fully_explained": r["rounds"] - len(r["rounds_not_explained"]),
                "failures": r["failures"][:20],
            }
            for r in rows
        ],
        "total_checks": sum(r["checks"] for r in rows),
        "failed": sum(r["checks"] - r["passed"] for r in rows),
    }


def faceit_status(app: App, _args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services import faceit

    return faceit.status(app)


def export_cs2(app: App, args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services.mistakes import export_demo

    match = str(args.get("match") or "").strip()
    if not match:
        raise AnalysisError("pick a match")
    return export_demo(app, match)


# --- watching the inbox while the app is open
class InboxWatcher:
    """Polls the inbox in a background thread while StratMax runs; one per server."""

    def __init__(self, app: App):
        self.app, self.stop_event, self.thread = app, threading.Event(), None
        self.imported: list[dict[str, Any]] = []
        self.last_poll: str | None = None
        self.waiting: list[str] = []
        self.error: str | None = None

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def _run(self) -> None:
        from stratmax.ingest.inbox import Inbox, stable
        from stratmax.services.core import inbox_result

        inbox, last = Inbox(self.app.ingestor), {}
        while not self.stop_event.is_set():
            try:
                todo, rep = inbox.pending()
                ready = []
                for c in todo:
                    if last.get(c.path) == (c.size, c.mtime) and stable(c):
                        ready.append(c)
                    else:
                        rep.waiting.append(c.path.name)
                    last[c.path] = (c.size, c.mtime)
                for c in ready:
                    rep.reports.append(inbox._ingest(c))
                    last.pop(c.path, None)
                res = inbox_result(self.app, rep)
                self.imported = (self.imported + list(res.get("ingested") or []))[-50:]
                self.waiting = list(rep.waiting)
                self.error = None
            except Exception as exc:  # keep watching; the page shows the problem
                log.exception("inbox watch failed")
                self.error = str(exc)
            self.last_poll = datetime.now(UTC).astimezone().strftime("%H:%M:%S")
            self.stop_event.wait(self.app.settings.inbox.poll_seconds)

    def status(self) -> dict[str, Any]:
        return {
            "watching": self.running,
            "folders": [str(p) for p in self.app.settings.inbox.paths],
            "every_s": self.app.settings.inbox.poll_seconds,
            "last_check": self.last_poll,
            "waiting_to_finish_downloading": self.waiting,
            "imported_since_start": self.imported,
            "problem": self.error,
            "notes": ["watching stops when StratMax stops (the last StratMax tab is closed)"],
        }

    def start(self) -> dict[str, Any]:
        if not self.running:
            self.stop_event.clear()
            self.thread = threading.Thread(target=self._run, name="stratmax-inbox-watch", daemon=True)
            self.thread.start()
            time.sleep(0.2)
        return self.status()

    def stop(self) -> dict[str, Any]:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)
        return self.status()


# --- team notes on the page (private ones too: this computer only)
def notes_list(app: App, args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services.notes import Notes

    res = Notes(app).list(args.get("player") or None, args.get("category") or None, via_ai=False)
    if not args.get("show_private"):
        hidden = [n for n in res["notes"] if n["private"] or not n["share_with_ai"]]
        res["notes"] = [n for n in res["notes"] if not (n["private"] or not n["share_with_ai"])]
        res["not_shown"] = f"{len(hidden)} private or not-shared notes (tick 'show private' to see them here)"
    res["about"] = (
        "coaching observations, never medical or psychological diagnoses; private notes stay on this computer"
    )
    return res


def notes_add(app: App, args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services.notes import Notes

    when = date.fromisoformat(args["date"]) if args.get("date") else None
    return Notes(app).add(
        str(args.get("player") or ""),
        str(args.get("category") or ""),
        str(args.get("text") or ""),
        None,
        when,
        "owner (app)",
        not args.get("keep_from_ai"),
        bool(args.get("private")),
    )


def notes_update(app: App, args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services.notes import Notes

    return Notes(app).update(
        str(args.get("note_id") or ""),
        args.get("text") or None,
        args.get("category") or None,
        None,
        None,
        None if args.get("keep_from_ai") is None else not args["keep_from_ai"],
        None if args.get("private") is None else bool(args["private"]),
    )


def notes_delete(app: App, args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services.notes import Notes

    return Notes(app).delete(str(args.get("note_id") or ""))


__all__ = [
    "InboxWatcher",
    "change_inbox",
    "claude_connection",
    "connect_claude_code",
    "export_cs2",
    "faceit_status",
    "money_recheck",
    "notes_add",
    "notes_delete",
    "notes_list",
    "notes_update",
    "save_team_settings",
    "setup_check",
    "team_settings",
]


# --- ready for any team (before the first public release, D-119)


def roster_add_many(app: App, args: dict[str, Any]) -> dict[str, Any]:
    """Add or change several roster players at once: one per line, "steamid or name, status, role" (status and role
    optional; a Steam id may be followed by the name to show until StratMax sees the player in a demo)."""
    from stratmax.services.myteam import get_roster, set_roster_entry
    from stratmax.settings.team import ROLES, STATUSES

    lines = [ln.strip() for ln in str(args.get("players") or "").splitlines() if ln.strip()]
    if not lines:
        raise AnalysisError("one player per line: a Steam id (765...) or a name seen in a demo")
    if len(lines) > 20:
        raise AnalysisError("at most 20 players at once")
    status_default = str(args.get("status") or "active")
    done, problems = [], []
    for ln in lines:
        parts = [p.strip() for p in re.split(r"[,;\t]", ln) if p.strip()]
        who, rest = parts[0], parts[1:]
        status = next((p for p in rest if p in STATUSES), status_default)
        role = next((p for p in rest if p not in STATUSES and p in ROLES), None)
        name = next((p for p in rest if p not in STATUSES and p not in ROLES), None)
        try:
            res = set_roster_entry(app, who, status, role, source="app", display_name=name)
            done.append({"player": res["player"], "status": status, "role": role})
        except (AnalysisError, ValueError) as exc:
            problems.append({"line": ln, "problem": str(exc)})
    return {"added": done, "problems": problems, "roster_now": get_roster(app)["roster"]}


PRESET_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")


def presets_overview(app: App, _args: dict[str, Any]) -> dict[str, Any]:
    from stratmax.benchmarks.presets import load_presets

    return {
        "presets": [
            {
                "id": p.id,
                "name": p.name,
                "tier": p.tier,
                "division": p.division,
                "region": p.region,
                "teams": list(p.teams) or "all",
                "scouting": list(p.scouting),
            }
            for p in load_presets(app.settings.config_dir).values()
        ],
        "divisions": sorted({p.division for p in load_presets(app.settings.config_dir).values() if p.division}),
        "notes": ["your current and target division (Setup > Your team) pick the presets you are graded against"],
    }


def preset_save(app: App, args: dict[str, Any]) -> dict[str, Any]:
    """Make a new benchmark preset, or change the name, region, teams and scouting teams of one."""
    from stratmax.benchmarks.presets import load_presets

    pid = str(args.get("id") or "").strip().lower()
    if not PRESET_ID.match(pid):
        raise AnalysisError("the preset id is 2-40 lower-case letters, digits and dashes, e.g. esea-main-eu")
    folder = app.settings.config_dir / "presets"
    path = folder / f"{pid}.yaml"
    old = load_presets(app.settings.config_dir).get(pid)
    tier = str(args.get("tier") or (old.tier if old else "division"))
    if tier not in ("division", "tier1"):
        raise AnalysisError("tier is division or tier1")
    division = (args.get("division") or (old.division if old else None)) or None
    if tier == "division" and not division:
        raise AnalysisError("a division preset needs its division, e.g. ESEA Main")

    def names(v: Any) -> list[str]:
        return [str(x).strip() for x in (v or []) if str(x).strip()][:40]

    teams = names(args.get("teams")) if args.get("teams") is not None else (list(old.teams) if old else [])
    scouting = names(args.get("scouting")) if args.get("scouting") is not None else (list(old.scouting) if old else [])
    name = str(args.get("name") or (old.name if old else pid)).strip()[:60]
    region = str(args.get("region") or (old.region if old else "NA")).strip()[:20]

    def q(v: Any) -> str:
        return "null" if v in (None, "") else _yaml_scalar(str(v))

    team_list = "all" if not teams else "[" + ", ".join(_yaml_scalar(t) for t in teams) + "]"
    scout_list = "[" + ", ".join(_yaml_scalar(t) for t in scouting) + "]"
    if old and path.is_file():  # change only those lines: the file's comments stay
        raw = path.read_bytes().decode("utf-8")
        crlf = CRLF in raw
        text = raw.replace(CRLF, LF)
        for key, val in (
            ("name", q(name)),
            ("tier", tier),
            ("division", q(division)),
            ("region", q(region)),
            ("teams", team_list),
            ("scouting", scout_list),
        ):
            text = _set_line(text, key, val, indent="")
        if crlf:
            text = text.replace(LF, CRLF)
    else:
        text = (
            f"# Benchmark preset {name} (made in the app). Its matches are the ones tagged benchmark:{pid}.\n\n"
            f"id: {pid}\nname: {q(name)}\ntier: {tier}                # tier1 or division\ndivision: {q(division)}\n"
            f"region: {q(region)}\nsource: manual             # manual, hltv-manual or faceit\nrules:\n"
            "  max_age_days: 120          # matches older than this are left out\n"
            "  max_maps_per_team_per_map: 4  # newest N maps per team and map\n"
            "  patch_cutoff: null         # YYYY-MM-DD: leave out matches before a patch\n"
            f"teams: {team_list}                     # all, or a list of team names to include\n"
            f"scouting: {scout_list}        # teams whose full habit and scouting views may be built from these demos\n"
            "min_player_rounds: 20      # rounds a player needs on a map to count\n"
        )
    import tempfile

    with tempfile.TemporaryDirectory() as probe:  # the file must load before it is saved
        (Path(probe) / "presets").mkdir()
        (Path(probe) / "presets" / f"{pid}.yaml").write_bytes(text.encode("utf-8"))
        try:
            got = load_presets(Path(probe)).get(pid)
        except Exception as exc:
            raise AnalysisError(f"the preset would not load: {exc}") from exc
    if got is None:
        raise AnalysisError("the preset's id line does not match its file name")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    tmp.replace(path)
    log.info("preset %s saved from the app", pid)
    return {"saved": pid, "created": old is None, **presets_overview(app, {})}


def faceit_key(app: App, args: dict[str, Any]) -> dict[str, Any]:
    """Store the FACEIT API key in the StratMax folder's .env (never shown again, never logged, never sent to an AI)."""
    key = str(args.get("key") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{20,80}", key):
        raise AnalysisError("that does not look like a FACEIT API key (letters, digits and dashes)")
    env = app.settings.home / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.is_file() else []
    lines = [ln for ln in lines if not ln.startswith("FACEIT_API_KEY=")] + [f"FACEIT_API_KEY={key}"]
    tmp = env.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(env)
    import os

    os.environ["FACEIT_API_KEY"] = key
    return {"saved": True, "file": str(env), "note": "the key is in .env only; restart StratMax if FACEIT says no key"}
