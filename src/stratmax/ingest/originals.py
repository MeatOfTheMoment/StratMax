"""Removing the user's original demo file once StratMax has stored it (D-128, the owner: "just remove them after
StratMax successfully consumes them", to save room on users' computers).

A file is removed only when every demo in it is stored: added, or already stored before (a duplicate), and the
stored compressed copy of each of those matches is on disk. A file that failed (even partly), an archive that also
held other files, and anything inside StratMax's own data folder are never removed.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from stratmax.storage import catalog
from stratmax.storage.layout import DataLayout

log = logging.getLogger("stratmax.ingest")
STORED = ("ingested", "reingested", "duplicate_file", "duplicate_match")


def why_kept(report: dict[str, Any]) -> str | None:
    """Pure: None when the report says every demo of the file is stored, else why the original stays."""
    files = report.get("files") or []
    if report.get("error"):
        return "it could not be read"
    if not files:
        return "no demo was found in it"
    if any(f.get("status") not in STORED or not f.get("match_id") for f in files):
        return "not every demo in it could be stored"
    if report.get("skipped"):
        return "it also holds other files"
    return None


def _inside(path: Path, folder: Path) -> bool:
    try:
        return path.resolve().is_relative_to(folder.resolve())
    except OSError:
        return True  # cannot tell: treat as inside, so it stays


def remove_if_stored(layout: DataLayout, timeout: float, path: Path, report: dict[str, Any]) -> str:
    """Remove `path` when its demos are all stored (see the module docstring); returns a note for the report."""
    path = Path(path)
    why = why_kept(report)
    if why is None and _inside(path, layout.root):
        why = "it is inside StratMax's own data folder"
    if why is None and not path.is_file():
        why = "it is no longer there"
    if why is None:
        ids = sorted({f["match_id"] for f in report["files"]})
        with catalog.read(layout, timeout) as con:
            marks = ", ".join("?" for _ in ids)
            rows = con.execute(
                f"SELECT match_id, stored_path FROM demo_files WHERE match_id IN ({marks}) "  # noqa: S608
                "AND stored_path IS NOT NULL",
                ids,
            ).fetchall()
        have = {mid for mid, sp in rows if (layout.root / sp).is_file() and (layout.root / sp).stat().st_size > 0}
        if set(ids) - have:
            why = "StratMax's stored copy could not be checked"
    if why is not None:
        return f"original kept: {why}"
    try:
        path.unlink()
    except OSError as exc:
        log.warning("could not remove the original %s: %s", path.name, exc)
        return f"original kept: Windows did not allow removing it ({exc.strerror or exc})"
    log.info("removed the original %s (stored in StratMax)", path.name)
    return "original removed: StratMax keeps its own copy"
