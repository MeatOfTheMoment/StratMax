"""Team notes in `data/private/team_notes.yaml` (D-012, D-057).

Privacy rules (CLAUDE.md):
- notes are sensitive personal information: this module never logs note text, field values or player names, and its
  error messages never repeat them;
- `vision` and `mental` notes only for players on the owner's roster (active, stand-in, benched, trial); prospects and
  former players get gameplay notes only; players who are not on the roster at all (opponents) get no notes;
- `private: true` or `share_with_ai: false` notes never leave StratMax through MCP (see `privacy.redact`), and personal
  notes of someone who has left the roster are treated as not shareable;
- notes are coaching observations, never medical or psychological diagnoses.

The file is written atomically (temp file + replace) under its own lock, so a crash never leaves half a file.
These functions are pure apart from `NoteFile`, which reads and writes the file.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

from stratmax.storage.lock import write_lock

CATEGORIES = ("vision", "mental", "role", "comms", "hardware", "other")
PERSONAL = ("vision", "mental")
ROSTER_STATUSES = ("active", "stand-in", "benched", "trial")  # "on my roster" for personal notes
GAMEPLAY_ONLY_STATUSES = ("prospect", "former")
PROSPECT_CATEGORIES = ("role", "comms", "other")  # the brief: prospects get gameplay notes only
COLORBLIND_TYPES = (
    "protanopia",
    "protanomaly",
    "deuteranopia",
    "deuteranomaly",
    "tritanopia",
    "tritanomaly",
    "achromatopsia",
    "other",
)
MAX_TEXT = 4000
MAX_FIELDS = 12
FILE_HEADER = (
    "# StratMax team notes. PRIVATE: personal coaching observations about the owner's players.\n"
    "# Never commit, share or sync this file. Edit it with `stratmax notes` or Team notes; hand edits must keep the\n"
    "# structure. Notes marked private: true or share_with_ai: false are never sent to an AI client.\n"
)


class NoteError(ValueError):
    """A note request that breaks a rule. Messages never contain note text."""


def _now() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")


def new_id() -> str:
    return "n_" + secrets.token_hex(4)


def allowed_categories(status: str | None) -> tuple[str, ...]:
    """Which note categories a player with this roster status (today) may get."""
    if status in ROSTER_STATUSES:
        return CATEGORIES
    if status == "prospect":
        return PROSPECT_CATEGORIES
    if status in GAMEPLAY_ONLY_STATUSES:
        return tuple(c for c in CATEGORIES if c not in PERSONAL)
    return ()


def check_note(category: str, text: str, fields: dict[str, Any] | None, status: str | None) -> dict[str, str]:
    """Validate a note against the rules; returns the cleaned fields."""
    if category not in CATEGORIES:
        raise NoteError(f"category must be one of {', '.join(CATEGORIES)}")
    allowed = allowed_categories(status)
    if not allowed:
        raise NoteError(
            "notes are only kept for players on your roster (and gameplay notes for prospects); "
            "add the player with set_roster_entry / `stratmax roster set` first. No notes about opponents."
        )
    if category not in allowed:
        raise NoteError(
            f"'{category}' notes are only for players on your roster (active, stand-in, benched or trial); "
            f"this player is '{status}', so only {', '.join(allowed)} notes are allowed"
        )
    if not isinstance(text, str) or not text.strip():
        raise NoteError("a note needs some text")
    if len(text) > MAX_TEXT:
        raise NoteError(f"a note can be at most {MAX_TEXT} characters")
    clean: dict[str, str] = {}
    for k, v in (fields or {}).items():
        key = str(k).strip().lower().replace(" ", "_")
        if not key or len(key) > 40 or not key.replace("_", "").isalnum():
            raise NoteError("field names are short words (letters, digits, underscores)")
        val = "" if v is None else str(v).strip()
        if len(val) > 200:
            raise NoteError("a field value can be at most 200 characters")
        clean[key] = val
    if len(clean) > MAX_FIELDS:
        raise NoteError(f"at most {MAX_FIELDS} fields per note")
    cb = clean.get("colorblind_type")
    if cb is not None:
        if category != "vision":
            raise NoteError("colorblind_type belongs on a vision note")
        if cb.lower() not in COLORBLIND_TYPES:
            raise NoteError(f"colorblind_type must be one of {', '.join(COLORBLIND_TYPES)}")
        clean["colorblind_type"] = cb.lower()
    return clean


def is_shareable(note: dict[str, Any], status_now: str | None) -> bool:
    """May this note go to an AI client? Private or unshared notes never; personal notes only while the player is
    on the roster."""
    if note.get("private") is True or note.get("share_with_ai") is False:
        return False
    return not (note.get("category") in PERSONAL and status_now not in ROSTER_STATUSES)


@dataclass
class NoteFile:
    path: Path
    lock_path: Path
    timeout: float = 10.0

    def load(self) -> dict[str, list[dict[str, Any]]]:
        """{steamid (str): [note, ...]}. A missing file is an empty store."""
        if not self.path.exists():
            return {}
        with self.path.open(encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        if not isinstance(raw, dict) or not isinstance(raw.get("notes", {}), dict):
            raise NoteError(f"{self.path.name} does not have the expected structure (version, notes)")
        out: dict[str, list[dict[str, Any]]] = {}
        for sid, notes in (raw.get("notes") or {}).items():
            if isinstance(notes, list):
                out[str(sid)] = [n for n in notes if isinstance(n, dict)]
        return out

    @contextmanager
    def edit(self) -> Iterator[dict[str, list[dict[str, Any]]]]:
        """Load, let the caller change, then write atomically, all under the notes lock."""
        with write_lock(self.lock_path, self.timeout):
            data = self.load()
            yield data
            self._write(data)

    def _write(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = {"version": 1, "notes": {sid: notes for sid, notes in sorted(data.items()) if notes}}
        text = FILE_HEADER + yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=110)
        fd, tmp = tempfile.mkstemp(prefix=".team_notes-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            with contextlib.suppress(OSError):  # owner-only where the OS supports it (Windows: only read-only matters)
                Path(tmp).chmod(0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def make_note(
    steamid: int,
    category: str,
    text: str,
    fields: dict[str, str],
    when: date | None,
    author: str | None,
    share_with_ai: bool,
    private: bool,
) -> dict[str, Any]:
    now = _now()
    return {
        "id": new_id(),
        "steamid": str(steamid),
        "category": category,
        "text": text.strip(),
        "fields": fields,
        "date": (when or date.today()).isoformat(),
        "author": (author or "owner").strip()[:60] or "owner",
        "share_with_ai": bool(share_with_ai),
        "private": bool(private),
        "created_at": now,
        "updated_at": now,
    }


def find(data: dict[str, list[dict[str, Any]]], note_id: str) -> tuple[str, int]:
    for sid, notes in data.items():
        for i, n in enumerate(notes):
            if n.get("id") == note_id:
                return sid, i
    raise NoteError(f"no note with id {note_id!r}")


__all__ = [
    "CATEGORIES",
    "COLORBLIND_TYPES",
    "PERSONAL",
    "NoteError",
    "NoteFile",
    "allowed_categories",
    "check_note",
    "find",
    "is_shareable",
    "make_note",
]
