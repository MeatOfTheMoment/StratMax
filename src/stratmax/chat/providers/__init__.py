"""One connector per kind of AI (D-133). Each keeps its own conversation and runs one question at a time."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from stratmax.chat.config import Limits, ProviderConfig

APP_NOTE = (
    "You are answering inside StratMax's own app (its Ask page), for the StratMax user. Answer from StratMax's "
    "tools, say how many rounds and matches each claim rests on, and say plainly when the data is thin or missing. "
    "Keep answers short and in plain language; use a small table only when it helps. To prepare for a match, "
    "call get_next_match for the opponent and time, get_faceit_team for their FACEIT record and maps, and "
    "get_team_habits / get_team_profile with their name for what the stored demos show. Your tools only read: "
    "don't offer to change anything (playlists, notes, tags); the user can do that in StratMax's pages. The one "
    "exception: when the user asks for a PDF or document, make it with make_document (a new file; the page shows "
    "it with Open and Show in folder) and answer with a short summary instead of the whole text. When the user "
    "asks to see or clip a moment, make_replay_clip makes a GIF from the 2D replay (the page shows it under your "
    "answer); to put a clip in a PDF, add its `embed` line to make_document's content."
)

Event = dict[str, Any]
OnEvent = Callable[[Event], None]


@dataclass
class Answer:
    text: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    billing: str = "api"
    model: str = ""
    stopped: str | None = None  # why the answer stopped early (tool-call limit, refusal, length, error)

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "tool_calls": self.tool_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "billing": self.billing,
            "model": self.model,
            "stopped": self.stopped,
        }


class ProviderError(RuntimeError):
    """A provider could not answer (no key, not signed in, unreachable). The message is safe to show."""


class Provider:
    """Base: `await ask(question, toolbox, on_event)` answers one question and keeps the conversation."""

    def __init__(self, cfg: ProviderConfig, model: str, limits: Limits, system: str):
        self.cfg, self.model, self.limits, self.system = cfg, model, limits, system

    def seed(self, history: list[tuple[str, str]], resume: str | None = None) -> None:
        """Continue a conversation the page kept after StratMax restarted: earlier questions and answers as text
        (the tool calls behind them are not kept). `resume` is only used by the Claude plan option."""

    def resume_token(self) -> str | None:
        return None

    async def ask(self, question: str, toolbox: Any, on_event: OnEvent) -> Answer:  # pragma: no cover
        raise NotImplementedError


def make_provider(cfg: ProviderConfig, model: str, limits: Limits, system: str, app: Any = None) -> Provider:
    if cfg.kind == "anthropic":
        from stratmax.chat.providers.anthropic_api import AnthropicProvider

        return AnthropicProvider(cfg, model, limits, system)
    if cfg.kind == "openai":
        from stratmax.chat.providers.openai_compat import OpenAICompatProvider

        return OpenAICompatProvider(cfg, model, limits, system)
    if cfg.kind == "claude_code":
        from stratmax.chat.providers.claude_code import ClaudeCodeProvider

        return ClaudeCodeProvider(cfg, model, limits, system, app)
    raise ProviderError(f"unknown kind of AI {cfg.kind!r}")


__all__ = ["APP_NOTE", "Answer", "Event", "OnEvent", "Provider", "ProviderError", "make_provider"]
