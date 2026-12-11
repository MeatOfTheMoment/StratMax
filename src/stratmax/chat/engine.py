"""One question to one AI, with StratMax's tools (D-133).

`ask()` runs a question in the calling thread (it starts its own event loop). Conversations live in memory for the
app's session, keyed by an id the caller keeps. Only a cost line goes to `data/logs/ai.log`: provider, model, tool
calls, tokens and cost, never the question, the answer or a key. `AskJobs` runs questions in the background for the
web page, which polls for the tool calls made so far and the answer.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from stratmax.chat.config import AIConfig, ProviderConfig, load_ai
from stratmax.chat.providers import APP_NOTE, Answer, OnEvent, Provider, ProviderError, make_provider
from stratmax.chat.tools import ToolBox

log = logging.getLogger("stratmax.ai")
MAX_CONVERSATIONS = 20


def system_prompt(app: Any = None) -> str:
    from datetime import datetime

    from stratmax.mcp_server.server import INSTRUCTIONS

    now = datetime.now().astimezone().strftime("%A %Y-%m-%d %H:%M %Z")
    from stratmax.chat import memory

    mem = memory.block(app) if app is not None else ""
    return f"{INSTRUCTIONS}\n{APP_NOTE}\nIt is now {now} on the user's PC.{mem}"


@dataclass
class Conversation:
    id: str
    provider: Provider
    created: float = field(default_factory=time.time)
    answers: int = 0


class Chat:
    """The app's conversations (in memory)."""

    def __init__(self, app: Any, cfg: AIConfig | None = None, server: Any = None):
        self.app = app
        self.cfg = cfg or load_ai(app.settings.config_dir)
        self.server = server
        self._conv: dict[str, Conversation] = {}
        self._lock = threading.Lock()

    def provider_config(self, pid: str | None) -> ProviderConfig:
        pid = pid or self.cfg.default_provider
        p = self.cfg.providers.get(pid)
        if p is None:
            raise ProviderError(f"no AI called {pid!r} in config/ai.yaml")
        if not p.enabled:
            raise ProviderError(f"{p.label} is turned off in config/ai.yaml")
        return p

    def conversation(
        self,
        conv_id: str | None,
        pid: str | None,
        model: str | None,
        history: list[tuple[str, str]] | None = None,
        resume: str | None = None,
    ) -> Conversation:
        """The conversation `conv_id`, or a new one. A conversation the page kept but StratMax no longer has (it
        restarted) continues from `history` (earlier questions and answers) and, on the Claude plan, `resume`."""
        with self._lock:
            if conv_id and conv_id in self._conv:
                return self._conv[conv_id]
            p = self.provider_config(pid)
            prov = make_provider(p, model or p.model, self.cfg.limits, system_prompt(self.app), self.app)
            if conv_id and (history or resume):
                prov.seed(clean_history(history), resume)
            c = Conversation(conv_id or uuid.uuid4().hex[:12], prov)
            self._conv[c.id] = c
            for old in sorted(self._conv.values(), key=lambda x: x.created)[:-MAX_CONVERSATIONS]:
                self._conv.pop(old.id, None)
            return c

    def forget(self, conv_id: str) -> None:
        with self._lock:
            self._conv.pop(conv_id, None)

    async def _ask(self, c: Conversation, question: str, on_event: OnEvent) -> Answer:
        p = c.provider.cfg
        only = self.cfg.core_tools if p.small_tools else ()
        async with ToolBox(self.server, only=only, max_chars=self.cfg.limits.max_result_chars) as tb:
            writes = {s.name for s in tb.specs if not s.read_only} - set(self.cfg.write_tools)
            tb.specs = [s for s in tb.specs if s.name not in writes]  # read-only tools + allowed write_tools
            return await c.provider.ask(question, tb, on_event)

    def ask(
        self,
        question: str,
        provider: str | None = None,
        model: str | None = None,
        conversation: str | None = None,
        on_event: OnEvent | None = None,
        history: list[tuple[str, str]] | None = None,
        resume: str | None = None,
    ) -> dict[str, Any]:
        q = (question or "").strip()
        if not q:
            raise ProviderError("ask a question first")
        if len(q) > 8000:
            raise ProviderError("keep the question under 8000 characters")
        c = self.conversation(conversation, provider, model, history, resume)
        t0 = time.time()
        docs = _docs_folder(self.app)
        before = _listing(docs)
        clips_dir = _clips_folder(self.app)
        clips_before = _stamps(clips_dir)
        ans = asyncio.run(self._ask(c, q, on_event or (lambda _e: None)))
        made = sorted(_listing(docs) - before)  # documents this answer made (D-138), for Open / Show in folder
        # GIF clips this answer made or made again (D-145), shown under the answer
        clips = sorted(n for n, t in _stamps(clips_dir).items() if clips_before.get(n) != t and n.endswith(".gif"))
        c.answers += 1
        lim = self.cfg.limits
        out = {
            **ans.as_dict(),
            "conversation": c.id,
            "resume": c.provider.resume_token(),
            "provider": c.provider.cfg.id,
            "provider_label": c.provider.cfg.label,
            "seconds": round(time.time() - t0, 1),
            "cost_note": cost_note(ans),
            "costly": ans.cost_usd is not None and ans.cost_usd > lim.warn_cost_usd,
            "local": c.provider.cfg.billing == "local",
            "files": made,
            "clips": clips,
        }
        log.info(
            "answer provider=%s model=%s tools=%d in=%d out=%d cost=%s",
            out["provider"],
            ans.model,
            len(ans.tool_calls),
            ans.input_tokens,
            ans.output_tokens,
            "plan" if ans.billing == "plan" else ("local" if ans.billing == "local" else ans.cost_usd),
        )
        return out


def _docs_folder(app: Any) -> Any:
    from stratmax.services.documents import folder

    return folder(app) if app is not None else None


def _clips_folder(app: Any) -> Any:
    from stratmax.services.clips import folder

    return folder(app) if app is not None else None


def _stamps(path: Any) -> dict[str, float]:
    try:
        return {p.name: p.stat().st_mtime for p in path.iterdir() if p.is_file()} if path is not None else {}
    except OSError:
        return {}


def _listing(path: Any) -> set[str]:
    try:
        return {p.name for p in path.iterdir() if p.is_file()} if path is not None else set()
    except OSError:
        return set()


MAX_HISTORY = 12


def clean_history(history: Any) -> list[tuple[str, str]]:
    """The last questions and answers the page sent back, as plain text pairs (bounded)."""
    out = []
    for h in (history or [])[-MAX_HISTORY:]:
        if isinstance(h, dict):
            q, a = h.get("q"), h.get("a")
        elif isinstance(h, list | tuple) and len(h) == 2:
            q, a = h
        else:
            continue
        if isinstance(q, str) and q.strip():
            out.append((q.strip()[:8000], str(a or "").strip()[:6000]))
    return out


def cost_note(a: Answer) -> str:
    tokens = f"{a.input_tokens:,} tokens in, {a.output_tokens:,} out"
    if a.billing == "plan":
        return f"on your Claude plan ({tokens})"
    if a.billing == "local":
        return f"free, local ({tokens})"
    if a.cost_usd is None:
        return f"{tokens} (no price for this model in config/ai.yaml)"
    return f"about ${a.cost_usd:.4f} ({tokens})"


class AskJobs:
    """Questions running in the background for the web page; finished ones are kept for a while to be collected."""

    KEEP_S = 1800

    def __init__(self, chat: Chat):
        self.chat = chat
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def start(
        self,
        question: str,
        provider: str | None,
        model: str | None,
        conversation: str | None,
        history: list[Any] | None = None,
        resume: str | None = None,
    ) -> str:
        jid = uuid.uuid4().hex[:12]
        job: dict[str, Any] = {"id": jid, "state": "running", "events": [], "started": time.time()}
        with self._lock:
            for k in [k for k, j in self._jobs.items() if time.time() - j["started"] > self.KEEP_S]:
                self._jobs.pop(k)
            self._jobs[jid] = job

        def event(e: dict[str, Any]) -> None:
            with self._lock:
                job["events"].append(e)

        def run() -> None:
            try:
                res = self.chat.ask(question, provider, model, conversation, event, clean_history(history), resume)
                with self._lock:
                    job.update(state="done", answer=res)
            except ProviderError as exc:
                with self._lock:
                    job.update(state="error", error=str(exc))
            except Exception as exc:
                log.exception("the AI question failed")
                with self._lock:
                    job.update(state="error", error=f"something went wrong: {type(exc).__name__}")

        threading.Thread(target=run, name="stratmax-ask", daemon=True).start()
        return jid

    def status(self, jid: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(jid)
            if job is None:
                raise ProviderError("that question is not known (StratMax may have restarted)")
            return {k: (list(v) if k == "events" else v) for k, v in job.items()}


__all__ = ["AskJobs", "Chat", "clean_history", "cost_note", "system_prompt"]
