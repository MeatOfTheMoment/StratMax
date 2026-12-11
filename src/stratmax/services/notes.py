"""Team notes service (Phase 3b): add, list, edit, delete, and the shareable notes shown with profiles.

`via_ai=True` marks requests from an MCP client: they can only see, change or delete notes that may be shared with
AI, so a private note can't be read back or removed by a model. Nothing here logs note contents.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stratmax.roster import recognition as R
from stratmax.services.analysis import Analysis, AnalysisError
from stratmax.services.core import App
from stratmax.services.myteam import MyTeamView
from stratmax.team_notes import store as S
from stratmax.team_notes.store import NoteError

HIDDEN_NOTE = (
    "notes marked private or not shared with AI (and personal notes of players who left the roster) are never "
    "sent to an AI client; they are only shown in StratMax on this PC"
)
WORDING = "notes are the owner's coaching observations, not medical or psychological diagnoses"


class Notes:
    def __init__(self, app: App):
        self.app = app
        self.team = MyTeamView(app)
        private = app.layout.private
        self.file = S.NoteFile(private / "team_notes.yaml", private / "team_notes.lock", app.timeout)

    # --- players --------------------------------------------------------------------------------------------
    def _status_now(self) -> dict[int, tuple[str, str | None]]:
        st = R.status_at(self.team.entries(), date.today())
        from stratmax.services.prospects import watched

        out = {int(r["steamid"]): (r["status"], r["name"]) for r in st.to_dicts()}
        for sid, e in watched(self.app).items():  # watched players without a roster entry: gameplay notes only
            out.setdefault(sid, ("prospect", e["name"]))
        return out

    def _names(self) -> dict[int, str]:
        ent = self.team.entries().sort("start_date", nulls_last=False)
        return {int(s): n for s, n in ent.select("steamid", "name").iter_rows() if n}

    def resolve(self, ref: str) -> tuple[int, str | None]:
        """A roster player by name or steamid first (prospects may not be in any demo yet), then any demo player."""
        r = ref.strip()
        names = self._names()
        if r.isdigit() and int(r) in names:
            return int(r), names[int(r)]
        hits = [s for s, n in names.items() if n.lower() == r.lower()]
        if len(hits) == 1:
            return hits[0], names[hits[0]]
        try:
            return Analysis(self.app).resolve_player(r)
        except AnalysisError:
            if r.isdigit():
                return int(r), None
            raise

    def _status_of(self, sid: int) -> str | None:
        return self._status_now().get(sid, (None, None))[0]

    def _out(self, note: dict[str, Any], status: dict, names: dict) -> dict[str, Any]:
        sid = int(note["steamid"])
        st = status.get(sid, (None, None))[0]
        shareable = S.is_shareable(note, st)
        out = {
            "id": note.get("id"),
            "player": {"steamid": str(sid), "name": names.get(sid) or status.get(sid, (None, None))[1]},
            "category": note.get("category"),
            "text": note.get("text"),
            "fields": note.get("fields") or {},
            "date": note.get("date"),
            "author": note.get("author"),
            # effective flags: privacy.redact removes every dict with private true or share_with_ai false
            "share_with_ai": shareable,
            "private": bool(note.get("private")),
            "updated_at": note.get("updated_at"),
        }
        if not shareable and not out["private"] and note.get("share_with_ai") is not False:
            out["hidden_because"] = f"personal note, and the player is no longer on the roster ({st or 'unknown'})"
        return out

    # --- operations -----------------------------------------------------------------------------------------
    def add(
        self,
        player: str,
        category: str,
        text: str,
        fields: dict[str, Any] | None = None,
        when: date | None = None,
        author: str | None = None,
        share_with_ai: bool = True,
        private: bool = False,
    ) -> dict[str, Any]:
        sid, _name = self.resolve(player)
        status = self._status_now()
        clean = S.check_note(category, text, fields, status.get(sid, (None, None))[0])
        note = S.make_note(sid, category, text, clean, when, author, share_with_ai, private)
        with self.file.edit() as data:
            data.setdefault(str(sid), []).append(note)
        return self._out(note, status, self._names())

    def list(self, player: str | None = None, category: str | None = None, via_ai: bool = False) -> dict[str, Any]:
        if category and category not in S.CATEGORIES:
            raise S.NoteError(f"category must be one of {', '.join(S.CATEGORIES)}")
        sid = self.resolve(player)[0] if player else None
        data = self.file.load()
        status, names = self._status_now(), self._names()
        rows = []
        for s, notes in data.items():
            if sid is not None and int(s) != sid:
                continue
            rows.extend(self._out(n, status, names) for n in notes if not category or n.get("category") == category)
        rows.sort(key=lambda r: (r["player"]["name"] or "", r["date"] or "", r["id"] or ""))
        hidden = sum(1 for r in rows if not r["share_with_ai"])
        if via_ai:
            rows = [r for r in rows if r["share_with_ai"]]
        return {
            "notes": rows,
            "hidden_notes": hidden if via_ai else None,
            "notes_about_notes": [WORDING, HIDDEN_NOTE],
        }

    def for_player(self, sid: int, categories: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        """A player's notes for profile outputs (MCP redacts the unshareable ones)."""
        data = self.file.load()
        status, names = self._status_now(), self._names()
        out = [self._out(n, status, names) for n in data.get(str(sid), [])]
        return [n for n in out if not categories or n["category"] in categories]

    def update(
        self,
        note_id: str,
        text: str | None = None,
        category: str | None = None,
        fields: dict[str, Any] | None = None,
        when: date | None = None,
        share_with_ai: bool | None = None,
        private: bool | None = None,
        via_ai: bool = False,
    ) -> dict[str, Any]:
        status = self._status_now()
        with self.file.edit() as data:
            sid, i = S.find(data, note_id)
            note = dict(data[sid][i])
            if via_ai and not S.is_shareable(note, status.get(int(sid), (None, None))[0]):
                raise S.NoteError(
                    "this note is not shared with AI clients; change it in StratMax on this PC (Teams > Team notes)"
                )
            new_cat = category or note["category"]
            new_text = note["text"] if text is None else text
            new_fields = (note.get("fields") or {}) if fields is None else fields
            note["fields"] = S.check_note(new_cat, new_text, new_fields, status.get(int(sid), (None, None))[0])
            note["category"], note["text"] = new_cat, new_text.strip()
            if when is not None:
                note["date"] = when.isoformat()
            if share_with_ai is not None:
                note["share_with_ai"] = bool(share_with_ai)
            if private is not None:
                note["private"] = bool(private)
            note["updated_at"] = S._now()
            data[sid][i] = note
        return self._out(note, status, self._names())

    def delete(self, note_id: str, via_ai: bool = False) -> dict[str, Any]:
        status = self._status_now()
        with self.file.edit() as data:
            sid, i = S.find(data, note_id)
            if via_ai and not S.is_shareable(data[sid][i], status.get(int(sid), (None, None))[0]):
                raise S.NoteError(
                    "this note is not shared with AI clients; delete it in StratMax on this PC (Teams > Team notes)"
                )
            category = data[sid][i].get("category")
            del data[sid][i]
        return {
            "deleted": note_id,
            "category": category,
            "player": {"steamid": sid, "name": self._names().get(int(sid))},
        }


def mental_notes(app: App, sid: int) -> list[dict[str, Any]]:
    try:
        return Notes(app).for_player(sid, ("mental",))
    except S.NoteError:
        return []


__all__ = ["HIDDEN_NOTE", "WORDING", "NoteError", "Notes", "mental_notes"]
