"""What the Ask page and `stratmax ask` call (D-133): the AIs and their state, keys, models, questions.

Keys go only into `.env` (the same writer as Settings > Connections) and are never returned. The Claude plan option
asks Claude Code whether it is signed in and starts its own sign-in; StratMax never sees the token.
"""

from __future__ import annotations

import asyncio
import re
import threading
from typing import Any

from stratmax.chat.config import load_ai
from stratmax.chat.engine import AskJobs, Chat
from stratmax.chat.providers import ProviderError
from stratmax.services.core import App

KEY = re.compile(r"[A-Za-z0-9._~+/=-]{16,300}")
_chats: dict[int, tuple[Chat, AskJobs]] = {}
_lock = threading.Lock()


def chat(app: App) -> tuple[Chat, AskJobs]:
    with _lock:
        if id(app) not in _chats:
            c = Chat(app)
            _chats[id(app)] = (c, AskJobs(c))
        return _chats[id(app)]


def providers(app: App) -> dict[str, Any]:
    from stratmax.chat.providers.claude_code import sign_in_status

    cfg = load_ai(app.settings.config_dir)
    out = []
    for p in cfg.providers.values():
        row: dict[str, Any] = {
            "id": p.id,
            "label": p.label,
            "kind": p.kind,
            "billing": p.billing,
            "enabled": p.enabled,
            "model": p.model,
            "models": list(p.models),
            "needs_key": p.needs_key,
            "key_set": bool(p.key()) if p.needs_key else None,
            "key_url": p.key_url,
            "small_tools": p.small_tools,
        }
        if p.kind == "claude_code" and p.enabled:
            row["claude"] = sign_in_status()
        row["ready"] = (
            row.get("claude", {}).get("signed_in", False)
            if p.kind == "claude_code"
            else (bool(row["key_set"]) if p.needs_key else True)
        )
        out.append(row)
    return {
        "providers": out,
        "default": cfg.default_provider,
        "limits": {"max_tool_calls": cfg.limits.max_tool_calls, "warn_cost_usd": cfg.limits.warn_cost_usd},
        "notes": [
            "API use is billed per use by the provider, separately from any subscription such as Claude Pro or "
            "ChatGPT Plus; each answer shows its cost.",
            "The AI only gets StratMax's read-only tools. Private team notes never leave StratMax; shareable notes "
            "do reach the AI you pick.",
            "Local models (Ollama, LM Studio) are free and keep everything on this PC, but answer less reliably.",
        ],
    }


def models(app: App, pid: str) -> dict[str, Any]:
    from stratmax.chat.providers.openai_compat import list_models

    cfg = load_ai(app.settings.config_dir)
    p = cfg.providers.get(pid)
    if p is None:
        raise ProviderError(f"no AI called {pid!r}")
    if p.kind != "openai":
        return {"provider": pid, "models": list(p.models), "model": p.model}
    found = asyncio.run(list_models(p))
    return {"provider": pid, "models": found, "model": p.model if p.model in found else (found[0] if found else "")}


def set_key(app: App, pid: str, key: str | None) -> dict[str, Any]:
    from stratmax.services.app_actions import _set_env

    p = load_ai(app.settings.config_dir).providers.get(pid)
    if p is None or not p.needs_key:
        raise ProviderError(f"{pid!r} takes no key")
    k = (key or "").strip()
    if k and not KEY.fullmatch(k):
        raise ProviderError("that does not look like an API key (16 to 300 letters, digits and . _ - + / =)")
    _set_env(app, p.key_env, k or None)
    return {"provider": pid, "key_set": bool(k)}


def sign_in() -> dict[str, Any]:
    from stratmax.chat.providers.claude_code import start_sign_in

    start_sign_in()
    return {
        "started": True,
        "note": "Claude Code's own sign-in opened in a new window and your browser; finish it there, then press Check",
    }


__all__ = ["chat", "models", "providers", "set_key", "sign_in"]
