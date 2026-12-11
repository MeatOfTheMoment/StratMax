"""Inbox polling (D-018: polling kept on Windows for simplicity and robustness).

A file is taken only when it has an ingestible type, no browser partial-download suffix, and its size and
modification time did not change across a wait of `stable_seconds` (one-shot) or across two polls (watch).
It is copied into data/incoming before parsing; failures move the copy to data/quarantine. Once every demo in it
is stored, the original is removed (D-128).
"""

from __future__ import annotations

import logging
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from stratmax.ingest.files import sha256_file
from stratmax.ingest.paths import PARTIAL_SUFFIXES, is_candidate
from stratmax.ingest.pipeline import Ingestor, IngestReport, ScopeTag
from stratmax.storage import catalog

log = logging.getLogger("stratmax.inbox")
__all__ = ["PARTIAL_SUFFIXES", "is_candidate"]  # kept importable from here


@dataclass
class Candidate:
    path: Path
    size: int
    mtime: float
    preset: str = ""  # set for files in a benchmark folder (<inbox>/<benchmark_folder>/<preset id>/)
    folder_map: str = ""  # de_<x> when the file sits in a map folder (<preset id>/<x>/); checked after ingest


@dataclass
class InboxReport:
    scanned_folders: list[str] = field(default_factory=list)
    missing_folders: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    reports: list[IngestReport] = field(default_factory=list)
    unknown_folders: list[str] = field(default_factory=list)  # folders in the benchmark folder that are no preset


def _files(folder: Path, preset: str = "", folder_map: str = "") -> list[Candidate]:
    out = []
    for p in sorted(folder.iterdir()):
        if p.is_file() and not p.is_symlink() and is_candidate(p):
            st = p.stat()
            out.append(Candidate(p, st.st_size, st.st_mtime, preset, folder_map))
    return out


def map_folder_name(map_name: str) -> str:
    """de_nuke -> nuke (the folder name used for a map)."""
    return map_name.removeprefix("de_")


def benchmark_folders(
    inbox: Path, bench_name: str, preset_ids: list[str], create: bool = False, maps: list[str] | None = None
) -> dict[str, Path]:
    """preset id -> its benchmark folder inside one inbox folder. With `create` (and an existing inbox) the folders
    are made, each with one subfolder per map in `maps` (e.g. benchmarks/esea-advanced-na/nuke)."""
    root = inbox / bench_name
    out = {pid: root / pid for pid in preset_ids}
    if create and inbox.is_dir():
        for p in out.values():
            p.mkdir(parents=True, exist_ok=True)
            for m in maps or []:
                (p / map_folder_name(m)).mkdir(exist_ok=True)
    return out


def scan(
    folders: list[Path], bench_name: str = "", preset_ids: list[str] | None = None
) -> tuple[list[Candidate], list[str], list[str], list[str]]:
    """Demo files in the inbox folders and, when `bench_name` is given, in their benchmark folders (one per preset).
    Returns (files, scanned folders, missing folders, folders in a benchmark folder that are no preset)."""
    found, scanned, missing, unknown = [], [], [], []
    for folder in folders:
        if not folder.is_dir():
            missing.append(str(folder))
            continue
        scanned.append(str(folder))
        found += _files(folder)
        root = folder / bench_name if bench_name else None
        if root is None or not root.is_dir():
            continue
        known = set(preset_ids or [])
        for sub in sorted(root.iterdir()):
            if not sub.is_dir() or sub.is_symlink():
                continue
            if sub.name in known:
                found += _files(sub, sub.name)
                # One level of subfolders: map folders (nuke, mirage...) or any folder the owner makes to sort demos.
                for inner in sorted(sub.iterdir()):
                    if inner.is_dir() and not inner.is_symlink():
                        found += _files(inner, sub.name, f"de_{map_folder_name(inner.name.lower())}")
            elif any(p.is_file() and is_candidate(p) for p in sub.iterdir()):
                unknown.append(str(sub))
    return found, scanned, missing, unknown


def stable(c: Candidate) -> bool:
    try:
        st = c.path.stat()
    except FileNotFoundError:
        return False
    return st.st_size == c.size and st.st_mtime == c.mtime and st.st_size > 0


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Inbox:
    def __init__(self, ingestor: Ingestor):
        self.ing = ingestor
        self.settings = ingestor.settings
        self.layout = ingestor.layout

    def _seen(self, c: Candidate) -> tuple[str, int, float] | None:
        with catalog.read(self.layout, self.ing.timeout) as con:
            return con.execute("SELECT status, size, mtime FROM inbox_seen WHERE path = ?", [str(c.path)]).fetchone()

    def _mark(self, c: Candidate, status: str, sha: str | None, note: str) -> None:
        with catalog.write(self.layout, self.ing.timeout) as con:
            old = con.execute("SELECT first_seen_at FROM inbox_seen WHERE path = ?", [str(c.path)]).fetchone()
            con.execute("DELETE FROM inbox_seen WHERE path = ?", [str(c.path)])
            con.execute(
                "INSERT INTO inbox_seen VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [str(c.path), c.size, c.mtime, old[0] if old else _now(), _now(), status, sha, note[:2000]],
            )

    def preset_ids(self) -> list[str]:
        from stratmax.benchmarks.presets import load_presets

        try:
            return list(load_presets(self.settings.config_dir))
        except Exception:  # a broken preset file must not stop the inbox; doctor reports it
            log.exception("could not load presets for the benchmark folders")
            return []

    def map_pool(self) -> list[str]:
        from stratmax.settings.team import load_my_team

        try:
            mt = load_my_team(self.settings.config_dir)
        except Exception:  # a broken my_team.yaml must not stop the inbox; doctor reports it
            log.exception("could not load the map pool for the benchmark map folders")
            return []
        return list(mt.team.map_pool) if mt else []

    def pending(self) -> tuple[list[Candidate], InboxReport]:
        rep = InboxReport()
        ids, bench = self.preset_ids(), self.settings.inbox.benchmark_folder
        for folder in self.settings.inbox.paths:
            try:
                benchmark_folders(folder, bench, ids, create=True, maps=self.map_pool())
            except OSError as exc:
                log.warning("could not create benchmark folders in %s: %s", folder, exc)
        found, rep.scanned_folders, rep.missing_folders, rep.unknown_folders = scan(
            self.settings.inbox.paths, bench, ids
        )
        todo = []
        for c in found:
            seen = self._seen(c)
            if seen and seen[0] in ("ingested", "failed") and seen[1] == c.size and seen[2] == c.mtime:
                continue  # unchanged since it was handled
            todo.append(c)
        return todo, rep

    def run_once(self, wait_for_stable: bool = True) -> InboxReport:
        todo, rep = self.pending()
        if todo and wait_for_stable and self.settings.inbox.stable_seconds > 0:
            time.sleep(self.settings.inbox.stable_seconds)
        for c in todo:
            if not stable(c):
                rep.waiting.append(c.path.name)
                continue
            rep.reports.append(self._ingest(c))
        return rep

    def _ingest(self, c: Candidate) -> IngestReport:
        copy = self.layout.incoming / f"{uuid.uuid4().hex[:12]}-{c.path.name}"
        shutil.copy2(c.path, copy)
        sha = sha256_file(copy)
        # A benchmark folder's demos are tagged for that preset only (never the inbox's default scopes, e.g. my_team).
        scopes = (
            [ScopeTag("benchmark", c.preset)] if c.preset else [ScopeTag(s) for s in self.settings.inbox.default_scopes]
        )
        mt = self.settings.inbox.default_match_type
        try:
            report = self.ing.ingest_path(
                copy,
                scopes=scopes,
                match_type=None if mt == "unknown" else mt,
                source="inbox",
                source_ref=str(c.path),
                added_by="inbox",
            )
        except Exception as exc:
            log.exception("inbox ingest crashed for %s", c.path.name)
            report = IngestReport(source=c.path.name, error=f"unexpected error: {exc}")
        report.source = c.path.name
        if c.preset:
            report.notes.append(f"from the benchmark folder for {c.preset}: tagged benchmark:{c.preset}")
        if c.folder_map:
            self._check_map(c, report)
        if report.ok:
            copy.unlink(missing_ok=True)
            self._mark(c, "ingested", sha, "; ".join(o.status for o in report.outcomes))
            # D-128: the original goes once every demo in it is stored (StratMax keeps its own compressed copy)
            from dataclasses import asdict

            from stratmax.ingest.originals import remove_if_stored

            done = {"error": report.error, "skipped": report.skipped, "files": [asdict(o) for o in report.outcomes]}
            report.notes.append(remove_if_stored(self.layout, self.ing.timeout, c.path, done))
        else:
            q = self.layout.quarantine / copy.name
            shutil.move(copy, q)
            msg = report.error or "; ".join(o.message for o in report.outcomes if o.status == "failed")
            self._mark(c, "failed", sha, msg)
            log.warning("quarantined %s: %s", c.path.name, msg)
        return report

    def _check_map(self, c: Candidate, report: IngestReport) -> None:
        """Warn when a demo in a map folder is of another map. The demo's own map is what counts; the folder is only
        for sorting, so other folder names (e.g. "top") are fine and a wrong folder changes nothing stored."""
        ids = [o.match_id for o in report.outcomes if o.match_id]
        if not ids:
            return
        marks = ", ".join("?" for _ in ids)
        sql = f"SELECT map_name FROM matches WHERE match_id IN ({marks})"  # noqa: S608
        with catalog.read(self.layout, self.ing.timeout) as con:
            maps = [r[0] for r in con.execute(sql, ids).fetchall()]
        folder = c.path.parent.name
        known = {f"de_{map_folder_name(m)}" for m in self.map_pool()}
        for m in maps:
            if m and m != c.folder_map and (c.folder_map in known or m in known):
                report.notes.append(
                    f"stored as {m} (the map inside the demo), although it was in the folder {folder!r}"
                )

    def watch(self, on_report=None, stop_after: int | None = None) -> None:
        """Poll forever (or `stop_after` polls). A file is taken once it is unchanged between two polls."""
        last: dict[Path, tuple[int, float]] = {}
        polls = 0
        while stop_after is None or polls < stop_after:
            polls += 1
            todo, rep = self.pending()
            ready = []
            for c in todo:
                if last.get(c.path) == (c.size, c.mtime) and stable(c):
                    ready.append(c)
                else:
                    rep.waiting.append(c.path.name)
                last[c.path] = (c.size, c.mtime)
            for c in ready:
                rep.reports.append(self._ingest(c))
                last.pop(c.path, None)
            if on_report:
                on_report(rep)
            if stop_after is None or polls < stop_after:
                time.sleep(self.settings.inbox.poll_seconds)
