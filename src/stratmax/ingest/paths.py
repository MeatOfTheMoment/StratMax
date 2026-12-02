"""Turning a path the user gave into the files to ingest (D-056).

Two things on Windows made a correct-looking path fail:
- Explorer hides known file endings, so a FACEIT download `xyz.dem.zst` shows as `xyz.dem`; a typed path without the
  hidden ending is tried again with each compressed/archive ending.
- 7-Zip's "Extract to folder" makes a folder called `xyz.dem` with the demo inside; a folder path ingests every demo,
  compressed demo or archive inside it, and in its subfolders up to MAX_DEPTH levels down (e.g. one folder per map
  with zipped matches inside; D-091). Links to other folders are not followed.
Nothing is opened or run here; the files still go through the safe unpacker.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from stratmax.ingest.unpack import INGESTIBLE_SUFFIXES

PARTIAL_SUFFIXES = (".crdownload", ".part", ".tmp", ".download", ".partial", ".opdownload")
HIDDEN_ENDINGS = (".zst", ".gz", ".bz2", ".xz", ".zip", ".rar", ".7z")
MAX_DEPTH = 3  # subfolder levels read below a given folder


def is_candidate(path: Path) -> bool:
    """An ingestible file name that is not a browser's partial download."""
    name = path.name.lower()
    if name.startswith(".") or name.endswith(PARTIAL_SUFFIXES):
        return False
    return any(name.endswith(s) for s in INGESTIBLE_SUFFIXES)


@dataclass(frozen=True)
class Input:
    path: Path
    note: str | None = None


def _walk(folder: Path, depth: int) -> list[Path]:
    """Demo files in `folder`, then its subfolders (sorted, `depth` levels down; links and hidden folders skipped)."""
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return []
    files = [c for c in entries if c.is_file() and not c.is_symlink() and is_candidate(c)]
    if depth > 0:
        for d in entries:
            if d.is_dir() and not d.is_symlink() and not d.name.startswith("."):
                files += _walk(d, depth - 1)
    return files


def expand_input(path: Path) -> tuple[list[Input], str | None]:
    """The files to ingest for one given path, or an error message when there are none."""
    p = Path(path)
    if p.is_dir():
        files = _walk(p, MAX_DEPTH)
        if not files:
            kinds = ", ".join(sorted(INGESTIBLE_SUFFIXES))
            return [], f"the folder {p} has no demo files in it or its subfolders ({kinds})"
        return [Input(c, f"found in the folder {c.parent.relative_to(p.parent)}") for c in files], None
    if not p.exists():
        found = [p.with_name(p.name + e) for e in HIDDEN_ENDINGS if p.with_name(p.name + e).is_file()]
        if len(found) == 1:
            q = found[0]
            return [Input(q, f"{p.name} was not found; used {q.name} (Windows hides the {q.suffix} ending)")], None
        if len(found) > 1:
            names = ", ".join(q.name for q in found)
            return [], f"{p} was not found; several files could be meant ({names}), give the full name"
    return [Input(p)], None
