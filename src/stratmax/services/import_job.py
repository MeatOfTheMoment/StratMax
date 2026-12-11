"""Adding demos from the Demos page in the background (D-127).

One import runs at a time: files or a folder picked in Explorer, or what waits in the inbox. The page asks for its
progress (`status()`), so it can be left and picked up again from any StratMax page; while it runs StratMax counts as
busy and does not stop when the last tab closes (D-108). Each file goes through the same ingest as everywhere else
(safe unpacking, nothing run).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stratmax.services.core import App

log = logging.getLogger("stratmax.import")

DEMO_TYPES = (
    ("Demos and archives", "*.dem *.zst *.gz *.bz2 *.xz *.zip *.rar *.7z"),
    ("All files", "*.*"),
)
STATUS_WORDS = {
    "ingested": "added",
    "reingested": "added again (updated)",
    "duplicate_file": "already stored",
    "duplicate_match": "already stored",
    "failed": "failed",
}


def outcome_rows(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pure: the report dicts of an import as one row per demo (a file, or a demo inside an archive)."""
    rows = []
    for r in reports:
        files = r.get("files") or []
        orig = next((x for x in r.get("notes") or [] if str(x).startswith("original ")), None)
        if r.get("error") and not files:
            rows.append(
                {"file": r.get("source"), "result": "failed", "match_id": None, "why": r.get("error"), "original": orig}
            )
        for f in files:
            st = str(f.get("status") or "")
            rows.append(
                {
                    "file": f.get("name") or r.get("source"),
                    "result": STATUS_WORDS.get(st, st.replace("_", " ")),
                    "match_id": f.get("match_id"),
                    "why": f.get("message") if st == "failed" else None,
                    "original": orig,
                }
            )
        for s in r.get("skipped") or []:
            rows.append({"file": s, "result": "skipped (not a demo)", "match_id": None, "why": None})
    return rows


def next_steps(rows: list[dict[str, Any]], match_type: str | None, faceit: dict[str, Any] | None = None) -> list[str]:
    """Pure: what to do after an import, in plain words. `faceit` is the FACEIT sync run after it (None: no key)."""
    added = [r for r in rows if r["result"].startswith("added")]
    failed = [r for r in rows if r["result"] == "failed"]
    out = []
    if added:
        out.append(
            f"{len(added)} match{'es' if len(added) != 1 else ''} added: they are at the top of Stored matches"
            " on the Demos page, marked new (no need to refresh)."
        )
        if not match_type or match_type == "unknown":
            out.append("Set each one's match type there (official, scrim, pug, ...), so reports can tell them apart.")
        if faceit is None:
            out.append(
                "Official FACEIT matches: add your FACEIT key (Settings > Connections) and run"
                " Settings > Connections > FACEIT sync to get their real dates and leagues."
            )
        elif faceit.get("problem"):
            out.append(
                f"FACEIT could not be asked ({faceit['problem']}): run Settings > Connections > FACEIT sync later."
            )
        else:
            n = faceit.get("linked", 0)
            out.append(
                f"Linked to FACEIT: {n} match{'es' if n != 1 else ''} got their real date and league"
                + (" (and drop off Missing demos)." if n else "; the others are not FACEIT league matches.")
            )
    elif rows and all(r["result"] == "already stored" for r in rows):
        out.append("Nothing new: these demos were already stored.")
    elif not rows:
        out.append("No demo files were found.")
    if failed:
        out.append(f"{len(failed)} could not be read: the reason is next to each. The original file was not changed.")
    return out


class ImportJob:
    """The one background import of this StratMax server."""

    def __init__(self, app: App, busy: Callable[[int], None] | None = None):
        self.app, self.busy = app, busy or (lambda _d: None)
        self._lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.state: dict[str, Any] = {"running": False}

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.state, running=self.running)

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self.state.update(kw)

    def start(self, kind: str, paths: list[str] | None = None, match_type: str | None = None) -> dict[str, Any]:
        from stratmax.settings.models import MATCH_TYPES

        if self.running:
            raise ValueError("an import is still running; wait for it to finish")
        if kind not in ("paths", "inbox"):
            raise ValueError("kind is paths or inbox")
        if match_type in ("", "unknown"):
            match_type = None
        if match_type and match_type not in MATCH_TYPES:
            raise ValueError(f"unknown match type {match_type!r} (allowed: {', '.join(MATCH_TYPES)})")
        given = [Path(p.strip().strip('"')) for p in paths or [] if p and p.strip()]
        if kind == "paths" and not given:
            raise ValueError("pick files or a folder first")
        self.state = {
            "running": True,
            "kind": kind,
            "match_type": match_type,
            "total": None,
            "done": 0,
            "current": None,
            "rows": [],
            "started": _clock(),
            "finished": None,
            "problem": None,
        }
        self.busy(1)
        target = self._run_inbox if kind == "inbox" else self._run_paths
        self.thread = threading.Thread(target=self._guarded, args=(target, given), name="stratmax-import", daemon=True)
        self.thread.start()
        return self.status()

    def _guarded(self, target: Callable[[list[Path]], list[dict[str, Any]]], given: list[Path]) -> None:
        reports: list[dict[str, Any]] = []
        linked: dict[str, Any] | None = None
        try:
            reports = target(given)
            if any(r["result"].startswith("added") for r in outcome_rows(reports)):
                self._set(rows=outcome_rows(reports), current="linking the new demos to their FACEIT matches")
                linked = self._link_faceit()
        except Exception as exc:  # the page shows the problem; the files themselves are untouched
            log.exception("import failed")
            self._set(problem=f"{type(exc).__name__}: {exc}")
        finally:
            rows = outcome_rows(reports)
            self._set(
                rows=rows,
                faceit=linked,
                next=next_steps(rows, self.state.get("match_type"), linked),
                current=None,
                finished=_clock(),
            )
            self.busy(-1)

    def _link_faceit(self) -> dict[str, Any] | None:
        """After adding demos: FACEIT sync (D-121), so new league demos get their real date and league and drop off
        Missing demos at once. None without a FACEIT key; a FACEIT problem is reported, never fatal."""
        from stratmax.faceit.client import FaceitError
        from stratmax.services import faceit

        if not faceit.api_key():
            return None
        try:
            res = faceit.sync(self.app)
        except FaceitError as exc:
            return {"linked": 0, "problem": str(exc)}
        return {"linked": len(res.get("linked") or []), "problem": res.get("problem")}

    def _run_paths(self, given: list[Path]) -> list[dict[str, Any]]:
        from stratmax.ingest.paths import expand_input
        from stratmax.ingest.pipeline import IngestReport
        from stratmax.services.core import _report_dict, ingest_paths

        items, reports = [], []
        for p in given:
            inputs, error = expand_input(p)
            if error:
                reports.append(_report_dict(IngestReport(source=p.name, error=error)))
            items += inputs
        self._set(total=len(items))
        for i, item in enumerate(items):
            self._set(current=item.path.name, done=i)
            for rep in ingest_paths(
                self.app, [item.path], None, self.state.get("match_type"), "manual", remove_originals=True
            ):
                if item.note:
                    rep["notes"] = [*rep.get("notes", []), item.note]
                reports.append(rep)
            self._set(rows=outcome_rows(reports), done=i + 1)
        return reports

    def _run_inbox(self, _given: list[Path]) -> list[dict[str, Any]]:
        from stratmax.ingest.inbox import Inbox, stable
        from stratmax.services.core import inbox_result

        inbox = Inbox(self.app.ingestor)
        todo, rep = inbox.pending()
        self._set(total=len(todo), folders=rep.scanned_folders)
        wait = self.app.settings.inbox.stable_seconds
        if todo and wait > 0:  # a file still downloading changes size in this time
            self._set(current="checking the files are fully downloaded")
            time.sleep(wait)
        for i, c in enumerate(todo):
            self._set(current=c.path.name, done=i)
            if stable(c):
                rep.reports.append(inbox._ingest(c))
            else:
                rep.waiting.append(c.path.name)
            self._set(done=i + 1)
        res = inbox_result(self.app, rep)
        self._set(waiting=list(rep.waiting))
        return list(res.get("ingested") or [])


ADDABLE_TAGS = ("opponent", "prospect", "trial")
TAG_WORDS = {
    "my_team": "my team",
    "opponent": "opponent",
    "prospect": "prospect",
    "trial": "trial",
    "benchmark": "benchmark",
}


def tag_label(tag: str) -> str:
    """Pure: a stored scope tag ("benchmark:na_main") in words ("benchmark: na_main")."""
    scope, _, preset = tag.partition(":")
    word = TAG_WORDS.get(scope, scope.replace("_", " "))
    return f"{word}: {preset}" if preset else word


SORTS = ("played", "map", "teams", "score", "type", "tags")
MAX_LISTED = 5000


def _sort_key(m: dict[str, Any], key: str) -> Any:
    if key == "map":
        return (m.get("map") or "").lower()
    if key == "teams":
        return f"{m.get('team_a') or ''} {m.get('team_b') or ''}".lower()
    if key == "score":
        return ((m.get("score_a") or 0) - (m.get("score_b") or 0), m.get("score_a") or 0)
    if key == "type":
        return m.get("match_type") or "unknown"
    if key == "tags":
        return ", ".join(m.get("scopes") or [])
    return m.get("played_at") or ""


def sort_matches(items: list[dict[str, Any]], key: str = "played", desc: bool = True) -> list[dict[str, Any]]:
    """Pure: stored matches sorted by one column; matches with no date always last, ties newest first."""
    if key not in SORTS:
        key = "played"
    by_date = sorted(items, key=lambda m: m.get("played_at") or "", reverse=True)
    dated = [m for m in by_date if key != "played" or m.get("played_at")]
    undated = [m for m in by_date if key == "played" and not m.get("played_at")]
    return sorted(dated, key=lambda m: _sort_key(m, key), reverse=desc) + undated


def filter_matches(items: list[dict[str, Any]], match_type: str = "", tag: str = "") -> list[dict[str, Any]]:
    """Pure: only matches of one type ("" = every type; "unknown" = not set) and with one tag ("" = any;
    "none" = no tags; "benchmark" = any benchmark preset)."""
    out = []
    for m in items:
        if match_type and (m.get("match_type") or "unknown") != match_type:
            continue
        tags = m.get("scopes") or []
        if tag == "none" and tags:
            continue
        if tag == "benchmark" and not any(t.startswith("benchmark") for t in tags):
            continue
        if tag and tag not in ("none", "benchmark") and tag not in tags:
            continue
        out.append(m)
    return out


def stored_matches(
    app: App,
    limit: int = 25,
    offset: int = 0,
    sort: str = "played",
    desc: bool = True,
    match_type: str = "",
    tag: str = "",
) -> dict[str, Any]:
    """The Stored matches card: matches filtered by type and tag, sorted by one column (newest first by default),
    with their type and tags, and the choices for the dropdowns and filters."""
    from stratmax.benchmarks.presets import load_presets
    from stratmax.services.core import demos_list
    from stratmax.settings.models import MATCH_TYPES

    limit = max(1, min(int(limit or 25), 500))
    offset = max(0, int(offset or 0))
    every = demos_list(app, limit=MAX_LISTED)
    shown = filter_matches(every["items"], match_type, tag)
    ordered = sort_matches(shown, sort, desc)
    items = ordered[offset : offset + limit]
    for m in items:
        m["tags"] = [{"tag": t, "label": tag_label(t)} for t in m["scopes"]]
    presets = list(load_presets(app.settings.config_dir))
    present = sorted({t for m in every["items"] for t in m["scopes"]})
    return {
        "total": len(shown),
        "all_total": every["total"],
        "filter": {"match_type": match_type, "tag": tag},
        "tag_filters": [{"tag": "none", "label": "no tags"}]
        + ([{"tag": "benchmark", "label": "any benchmark"}] if any(t.startswith("benchmark") for t in present) else [])
        + [{"tag": t, "label": tag_label(t)} for t in present],
        "offset": offset,
        "limit": limit,
        "sort": sort if sort in SORTS else "played",
        "desc": desc,
        "items": items,
        "match_types": list(MATCH_TYPES),
        "add_tags": [{"tag": t, "label": tag_label(t)} for t in ADDABLE_TAGS]
        + [{"tag": f"benchmark:{p}", "label": tag_label(f"benchmark:{p}")} for p in presets],
    }


def _one_match(app: App, match: str) -> str:
    """One stored match's full id from the page (never "unknown", which names every untyped match elsewhere)."""
    from stratmax.services.core import UNTYPED, resolve_match_id

    ref = (match or "").strip()
    if not ref or ref.lower() in UNTYPED:
        raise ValueError("pick a match")
    return resolve_match_id(app, ref)


def set_type(app: App, match: str, match_type: str) -> dict[str, Any]:
    """Set one stored match's type from its row on the Demos page."""
    from stratmax.services.core import set_match_types

    return set_match_types(app, [_one_match(app, match)], match_type)


def change_tag(app: App, match: str, tag: str, remove: bool = False) -> dict[str, Any]:
    """Add or remove one tag on a stored match. Adding goes through the same checks as Tag matches (a benchmark
    preset must exist; my team's own matches are never benchmarks)."""
    from stratmax.services.core import scope_remove, tag_matches
    from stratmax.settings.models import SCOPES

    scope, _, preset = (tag or "").partition(":")
    if scope not in SCOPES:
        raise ValueError(f"unknown tag {tag!r}")
    mid = _one_match(app, match)
    if remove:
        return scope_remove(app, mid, scope, preset)
    res = tag_matches(app, [mid], scope, preset)
    if res["refused_own_team"]:
        raise ValueError("this is one of my team's matches, so it cannot be a benchmark demo")
    return res


def inbox_waiting(app: App) -> dict[str, Any]:
    """The Inbox card: the inbox folders and the demo files in them not imported yet (new or changed)."""
    from stratmax.ingest.inbox import Inbox

    todo, rep = Inbox(app.ingestor).pending()
    return {
        "folders": [str(p) for p in app.settings.inbox.paths],
        "missing_folders": rep.missing_folders,
        "waiting": [c.path.name for c in todo][:50],
        "count": len(todo),
        "match_type": app.settings.inbox.default_match_type,
        "benchmark_files": sum(1 for c in todo if c.preset),
    }


def _clock() -> str:
    return datetime.now(UTC).astimezone().strftime("%H:%M:%S")


_pick_lock = threading.Lock()


def _to_front(title: str) -> None:
    """Keep the picker above the browser: Windows does not let a background program take the focus, so the dialog
    opens behind the browser unless it is made topmost (and flashed in the taskbar). Windows only; best effort."""
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    except ImportError, AttributeError:
        return
    for _ in range(100):  # up to 10 s for the dialog to appear
        h = user32.FindWindowW(None, title)
        if h and user32.IsWindowVisible(h):
            topmost, flags = -1, 0x0001 | 0x0002 | 0x0040  # HWND_TOPMOST; SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
            user32.SetWindowPos(h, topmost, 0, 0, 0, 0, flags)
            user32.SetForegroundWindow(h)
            user32.FlashWindow(h, True)
            return
        time.sleep(0.1)


def pick(kind: str, start: Path | None = None) -> list[str]:
    """Open the Windows file picker on this computer and return what was chosen ([] when cancelled). `kind` is
    "files" (several demos or archives) or "folder". One dialog at a time."""
    if kind not in ("files", "folder"):
        raise ValueError("kind is files or folder")
    try:
        import tkinter
        from tkinter import filedialog
    except ImportError as exc:
        raise ValueError("this Python has no file picker (tkinter); type the path instead") from exc
    if not _pick_lock.acquire(blocking=False):
        raise ValueError("a file picker is already open (it may be behind the browser window)")
    try:
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)  # in front of the browser
        root.update()
        initial = str(start) if start and start.is_dir() else None
        title = "StratMax: import a folder of demos" if kind == "folder" else "StratMax: import demos"
        threading.Thread(target=_to_front, args=(title,), daemon=True).start()
        if kind == "folder":
            got = filedialog.askdirectory(parent=root, title=title, initialdir=initial)
            chosen = [got] if got else []
        else:
            got = filedialog.askopenfilenames(parent=root, title=title, initialdir=initial, filetypes=DEMO_TYPES)
            chosen = list(got or [])
        root.destroy()
        return [str(Path(p)) for p in chosen]
    finally:
        _pick_lock.release()


def unlinked_own_matches(app: App) -> int:
    """How many of my team's stored matches are not linked to a FACEIT match yet."""
    from stratmax.services.faceit import ensure_schema
    from stratmax.storage import catalog

    ensure_schema(app)
    with catalog.read(app.layout, app.timeout) as con:
        return con.execute(
            "SELECT count(DISTINCT s.match_id) FROM match_scopes s WHERE s.scope = 'my_team' "
            "AND s.match_id NOT IN (SELECT match_id FROM faceit_matches)"
        ).fetchone()[0]


def link_then_missing(app: App, refresh: bool = False) -> dict[str, Any]:
    """The Missing demos card: first link my team's stored demos that are not linked yet to their FACEIT matches
    (FACEIT sync: 8 shared players and the map, D-121/D-125), so a demo added without a FACEIT id leaves the list;
    then the list itself. A sync problem is shown, never fatal."""
    from stratmax.faceit.client import FaceitError
    from stratmax.services import faceit
    from stratmax.services.app_actions import faceit_missing

    waiting = unlinked_own_matches(app)
    linked: dict[str, Any] = {"unlinked_before": waiting, "linked_now": 0}
    if waiting or refresh:
        try:
            res = faceit.sync(app)
            linked["linked_now"] = len(res.get("linked") or [])
            if res.get("problem"):
                linked["problem"] = res["problem"]
        except FaceitError as exc:
            linked["problem"] = str(exc)
        linked["still_unlinked"] = unlinked_own_matches(app)
    return {**faceit_missing(app, {"refresh": refresh}), "linking": linked}


CS2_COPY = re.compile(r"^m_[0-9a-f]{6,40}\.dem$")


def cs2_copies(app: App) -> dict[str, Any]:
    """The playable copies StratMax wrote into CS2's folder (<csgo>/stratmax/<match>.dem, D-079): count and size."""
    from stratmax.services.mistakes import cs2_folder

    try:
        folder = cs2_folder(app) / "stratmax"
    except Exception as exc:  # CS2 not found: say so on the page
        return {"found": False, "why": str(exc)}
    files = [f for f in folder.iterdir() if f.is_file() and CS2_COPY.match(f.name)] if folder.is_dir() else []
    return {"found": True, "folder": str(folder), "count": len(files), "bytes": sum(f.stat().st_size for f in files)}


def clear_cs2_copies(app: App, match_ids: list[str] | None = None) -> dict[str, Any]:
    """Delete StratMax's own playable copies in CS2's folder (m_<id>.dem only): the ones of `match_ids`, or all.
    StratMax's stored demos stay, so any match can be written there again with Watch in CS2."""
    from stratmax.services.mistakes import cs2_folder

    folder = cs2_folder(app) / "stratmax"
    wanted = None if match_ids is None else {f"{m}.dem" for m in match_ids}
    gone, freed = 0, 0
    if folder.is_dir():
        for f in folder.iterdir():
            if f.is_file() and CS2_COPY.match(f.name) and (wanted is None or f.name in wanted):
                size = f.stat().st_size
                f.unlink()
                gone, freed = gone + 1, freed + size
    return {"deleted": gone, "bytes": freed}


def _folder_size(folder: Path) -> tuple[int, int]:
    n = size = 0
    if folder.is_dir():
        for f in folder.rglob("*"):
            if f.is_file():
                n, size = n + 1, size + f.stat().st_size
    return n, size


def storage_overview(app: App) -> dict[str, Any]:
    """Settings > Storage (D-128): room StratMax uses, and every playable CS2 copy with its match's type and tags, so
    copies can be purged by type or tag or one by one."""
    from stratmax.services.core import demos_list
    from stratmax.settings.models import MATCH_TYPES

    demos_n, demos_b = _folder_size(app.layout.root / "demos")
    _pq_n, pq_b = _folder_size(app.layout.parquet)
    cs2 = cs2_copies(app)
    by_id = {m["match_id"]: m for m in demos_list(app, limit=MAX_LISTED)["items"]}
    copies = []
    if cs2.get("found") and Path(cs2["folder"]).is_dir():
        for f in sorted(Path(cs2["folder"]).iterdir()):
            if f.is_file() and CS2_COPY.match(f.name):
                m = by_id.get(f.stem) or {}
                copies.append(
                    {
                        "match_id": f.stem,
                        "bytes": f.stat().st_size,
                        "known": bool(m),
                        "played_at": m.get("played_at"),
                        "map": m.get("map"),
                        "teams": f"{m.get('team_a')} {m.get('score_a')}-{m.get('score_b')} {m.get('team_b')}"
                        if m
                        else None,
                        "match_type": (m.get("match_type") or "unknown") if m else None,
                        "scopes": m.get("scopes") or [],
                        "tags": [tag_label(t) for t in m.get("scopes") or []],
                    }
                )
    return {
        "stored_demos": {"files": demos_n, "bytes": demos_b, "folder": str(app.layout.root / "demos")},
        "tables_bytes": pq_b,
        "cs2": cs2,
        "copies": copies,
        "match_types": list(MATCH_TYPES),
    }


def watch_in_cs2(app: App, match: str) -> dict[str, Any]:
    """Write the match's playable copy into CS2's folder (same as Watch a match's flagged moments in CS2)."""
    from stratmax.services.mistakes import export_demo

    res = export_demo(app, _one_match(app, match))
    return {
        "match_id": res["match_id"],
        "command": f"playdemo stratmax/{res['match_id']}",
        "moments": len(res.get("moments") or []),
        "file": res["file"],
    }


def delete_match(app: App, match: str) -> dict[str, Any]:
    """Delete one stored match and everything StratMax keeps for it (D-129, for a file added by mistake): its rows in
    the catalog (rounds, players, economy, tags, FACEIT link, drawings, playlist entries), its Parquet tables, its
    stored demo (unless another stored match uses the same file), its caches and its copy for CS2. Cannot be undone:
    importing the file again brings it back."""
    from stratmax.ingest.pipeline import Ingestor
    from stratmax.storage import catalog, parquet

    mid = _one_match(app, match)
    with catalog.write(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT map_name, team_a_name, score_a, score_b, team_b_name FROM matches WHERE match_id = ?", [mid]
        ).fetchone()
        file_rows = con.execute("SELECT file_sha256, stored_path FROM demo_files WHERE match_id = ?", [mid]).fetchall()
        files = [r[1] for r in file_rows]
        seen = [
            r[0] for r in con.execute("SELECT DISTINCT steamid FROM match_players WHERE match_id = ?", [mid]).fetchall()
        ]
        Ingestor._delete_match(con, mid)
        con.execute("DELETE FROM demo_files WHERE match_id = ?", [mid])
        # the inbox may offer the same file again
        con.execute("DELETE FROM inbox_seen WHERE list_contains(?, file_sha256)", [[r[0] for r in file_rows]])
        # a want-list item no longer counts this match as found
        con.execute(
            "UPDATE want_list_items SET match_ids = list_filter(match_ids, lambda x: x <> ?), "
            "status = CASE WHEN status = 'got' AND len(match_ids) = 1 THEN 'wanted' ELSE status END "
            "WHERE list_contains(match_ids, ?)",
            [mid, mid],
        )
        # this match's players seen in no other match (never on the roster or a prospect) leave the player lists
        for t in ("player_names", "players"):
            con.execute(
                f"DELETE FROM {t} WHERE list_contains(?, steamid) "  # noqa: S608
                "AND steamid NOT IN (SELECT steamid FROM match_players) "
                "AND steamid NOT IN (SELECT steamid FROM roster_entries) "
                "AND steamid NOT IN (SELECT steamid FROM prospects)",
                [seen],
            )
        con.execute("UPDATE player_names SET first_match_id = NULL WHERE first_match_id = ?", [mid])
        still = {
            r[0] for r in con.execute("SELECT stored_path FROM demo_files WHERE stored_path IS NOT NULL").fetchall()
        }
    removed = 0
    for sp in {f for f in files if f and f not in still}:
        p = app.layout.root / sp
        if p.is_file() and _inside_folder(p, app.layout.demos):
            p.unlink()
            removed += 1
    parquet.remove_match(app.layout, mid)
    for sub in ("duels", "movement"):
        folder = app.layout.cache / sub
        if folder.is_dir():
            for f in folder.glob(f"{mid}_*"):
                f.unlink(missing_ok=True)
    cs2 = {"deleted": 0}
    try:
        cs2 = clear_cs2_copies(app, [mid])
    except Exception:  # CS2 not found: nothing of this match there
        log.info("no CS2 folder to clean for %s", mid)
    label = f"{(row[0] or '').replace('de_', '')} {row[1]} {row[2]}-{row[3]} {row[4]}" if row else mid
    return {"deleted": mid, "match": label, "stored_demos_removed": removed, "cs2_copy_removed": cs2["deleted"]}


def _inside_folder(path: Path, folder: Path) -> bool:
    try:
        return path.resolve().is_relative_to(folder.resolve())
    except OSError:
        return False
