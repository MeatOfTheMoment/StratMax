"""The AI's memory (D-135): short summaries of earlier chats that the user chose to keep.

Kept in `data/ai/memory.json` on this PC (never in the repository). Every memory that is switched on goes to the AI
with each new conversation, marked as the user's earlier conclusions to check against the data, since the numbers
change as demos are added. Summaries, not whole chats: they keep each question cheap and leave old numbers out.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from stratmax.chat.providers import Answer, ProviderError

MAX_MEMORIES = 50
MAX_TEXT = 2000  # characters per memory
MAX_BLOCK = 8000  # characters of memory the AI gets with each conversation
_lock = threading.Lock()

SUMMARY_SYSTEM = (
    "You write a short memory note from a chat between a Counter-Strike 2 coach and StratMax's AI. Keep only what is "
    "worth remembering for later chats: decisions, conclusions, plans, the opponent or player they concern, the date, "
    "and the sample size a claim rests on. Leave out pleasantries and anything already obvious. Write team and player "
    "names exactly as in the chat. At most 8 short lines, plain text, '- ' bullets. Start with one line 'Title: ...' "
    "of at most 8 words."
)


def path(app: Any) -> Path:
    return Path(app.layout.root) / "ai" / "memory.json"


def load(app: Any) -> list[dict[str, Any]]:
    try:
        d = json.loads(path(app).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return []
    return [m for m in d.get("memories", []) if isinstance(m, dict) and m.get("id")] if isinstance(d, dict) else []


def _save(app: Any, mems: list[dict[str, Any]]) -> None:
    p = path(app)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"memories": mems}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _clean(title: Any, text: Any) -> tuple[str, str]:
    t = " ".join(str(title or "").split())[:80]
    x = str(text or "").replace("\r", "").strip()[:MAX_TEXT]
    if not x:
        raise ProviderError("a memory needs some text")
    return t or x.split("\n", 1)[0][:60], x


def add(app: Any, title: Any, text: Any, conversation: str | None = None) -> dict[str, Any]:
    t, x = _clean(title, text)
    with _lock:
        mems = load(app)
        if len(mems) >= MAX_MEMORIES:
            raise ProviderError(f"the AI memory holds at most {MAX_MEMORIES} notes: delete one first")
        m = {
            "id": uuid.uuid4().hex[:10],
            "title": t,
            "text": x,
            "enabled": True,
            "created": time.time(),
            "conversation": (conversation or "")[:40] or None,
        }
        _save(app, [m, *mems])
    return m


def update(app: Any, mid: str, title: Any = None, text: Any = None, enabled: bool | None = None) -> dict[str, Any]:
    with _lock:
        mems = load(app)
        m = next((x for x in mems if x["id"] == mid), None)
        if m is None:
            raise ProviderError("that memory is gone")
        if title is not None or text is not None:
            m["title"], m["text"] = _clean(m["title"] if title is None else title, m["text"] if text is None else text)
        if enabled is not None:
            m["enabled"] = bool(enabled)
        _save(app, mems)
    return m


def delete(app: Any, mid: str) -> dict[str, Any]:
    with _lock:
        mems = load(app)
        _save(app, [m for m in mems if m["id"] != mid])
    return {"deleted": mid}


def block(app: Any) -> str:
    """The switched-on memories as text for the AI's instructions ('' when there are none)."""
    parts, used = [], 0
    for m in load(app):
        if not m.get("enabled"):
            continue
        day = time.strftime("%Y-%m-%d", time.localtime(m.get("created") or 0))
        part = f"### {m['title']} (saved {day})\n{m['text']}"
        if used + len(part) > MAX_BLOCK:
            break
        parts.append(part)
        used += len(part)
    if not parts:
        return ""
    return (
        "\n\nThe user's saved memory from earlier chats (their conclusions at the time; check numbers against the "
        "tools before relying on them, since demos have been added since):\n\n" + "\n\n".join(parts)
    )


def parse_summary(text: str) -> tuple[str, str]:
    """Split the AI's 'Title: ...' line from the note (pure)."""
    lines = (text or "").strip().splitlines()
    title = ""
    if lines and lines[0].lower().startswith("title:"):
        title = lines[0].split(":", 1)[1].strip().strip("*").strip()
        lines = lines[1:]
    return title[:80], "\n".join(lines).strip()[:MAX_TEXT]


class _NoTools:
    def __init__(self) -> None:
        self.specs: list[Any] = []

    def names(self) -> set[str]:
        return set()

    async def call(self, name: str, args: dict[str, Any]) -> Any:  # pragma: no cover - never offered
        raise ProviderError("no tools here")


def summarize(app: Any, chat: Any, history: list[tuple[str, str]], provider: str | None, model: str | None) -> dict:
    """A draft memory from a chat, written by the chosen AI without tools; the user edits it before saving."""
    import asyncio

    from stratmax.chat.providers import make_provider

    if not history:
        raise ProviderError("this chat has no answers to remember yet")
    p = chat.provider_config(provider)
    prov = make_provider(p, model or p.model, chat.cfg.limits, SUMMARY_SYSTEM, app)
    transcript = "\n\n".join(f"Coach: {q}\n\nStratMax AI: {a}" for q, a in history)
    ans: Answer = asyncio.run(
        prov.ask(f"The chat:\n\n{transcript}\n\nWrite the memory note.", _NoTools(), lambda _e: None)
    )
    title, text = parse_summary(ans.text)
    from stratmax.chat.engine import cost_note

    return {"title": title, "text": text, "cost_note": cost_note(ans)}


__all__ = ["MAX_MEMORIES", "add", "block", "delete", "load", "parse_summary", "summarize", "update"]
