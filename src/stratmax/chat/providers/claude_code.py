"""Claude on the user's own Claude plan: the user's unmodified Claude Code, through the Claude Agent SDK (D-133).

Anthropic's terms (code.claude.com legal-and-compliance, checked 2026-12-04) allow an end user to sign in to "the
unmodified Claude Code binary with their own Claude subscription"; a product may not offer its own Claude.ai login
or touch the token. So: sign-in only happens in Claude Code's own browser flow (`claude auth login`), StratMax never
reads, stores or passes the token, and an API key from StratMax's `.env` is kept away from this process so usage
stays on the user's plan. Claude Code gets only StratMax's MCP server (read-only tools), none of its own tools, and
none of the user's Claude Code settings, hooks or other MCP servers.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from stratmax.chat.providers import Answer, OnEvent, Provider, ProviderError

SERVER = "stratmax"
PREFIX = f"mcp__{SERVER}__"


def claude_binary() -> str | None:
    """The Claude Code that the Agent SDK ships (unmodified), else one installed on this PC."""
    try:
        import claude_agent_sdk

        exe = (
            Path(claude_agent_sdk.__file__).parent
            / "_bundled"
            / ("claude.exe" if sys.platform == "win32" else "claude")
        )
        if exe.is_file():
            return str(exe)
    except ImportError:
        pass
    from stratmax.mcp_server.setup import find_claude

    return find_claude()


def sign_in_status() -> dict[str, Any]:
    """Whether Claude Code is signed in, and how. Only these fields are kept: never the e-mail, org or token."""
    exe = claude_binary()
    if not exe:
        return {"installed": False, "signed_in": False}
    try:
        res = subprocess.run(
            [exe, "auth", "status"], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace"
        )
        d = json.loads(res.stdout or "{}")
    except OSError, ValueError, subprocess.TimeoutExpired:
        return {"installed": True, "signed_in": False, "problem": "Claude Code did not answer"}
    return {
        "installed": True,
        "signed_in": bool(d.get("loggedIn")) and d.get("authMethod") == "claude.ai",
        "method": d.get("authMethod"),
        "plan": d.get("subscriptionType") or d.get("planTier"),
        "expires": d.get("loginExpiresAt"),
    }


def start_sign_in() -> None:
    """Open Claude Code's own sign-in (it opens the browser) in its own console window; StratMax sees nothing of it."""
    exe = claude_binary()
    if not exe:
        raise ProviderError("Claude Code was not found")
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen([exe, "auth", "login"], creationflags=flags, close_fds=True)


def mcp_server_config(home: Path | None) -> dict[str, Any]:
    env = {"STRATMAX_HOME": str(home)} if home else {}
    code = "from stratmax.mcp_server.server import main; main()"
    return {SERVER: {"type": "stdio", "command": sys.executable, "args": ["-c", code], "env": env}}


class ClaudeCodeProvider(Provider):
    def __init__(self, cfg: Any, model: str, limits: Any, system: str, app: Any = None):
        super().__init__(cfg, model, limits, system)
        self.app = app
        self.session_id: str | None = None
        self.history: list[tuple[str, str]] = []
        self.seeded = False

    def seed(self, history: list[tuple[str, str]], resume: str | None = None) -> None:
        self.history, self.seeded = list(history), True
        self.session_id = resume or None

    def resume_token(self) -> str | None:
        return self.session_id

    def _with_history(self, question: str) -> str:
        """The question with the earlier part of the conversation as text, when Claude Code can't resume it."""
        past = "\n\n".join(f"User: {q}\n\nYou answered: {a}" for q, a in self.history)
        return f"Earlier in this conversation:\n\n{past}\n\nNow the user asks: {question}" if past else question

    async def ask(self, question: str, toolbox: Any, on_event: OnEvent) -> Answer:
        from claude_agent_sdk import ClaudeSDKError

        if self.seeded and not self.session_id:
            self.seeded = False
            return await self._run(self._with_history(question), toolbox, on_event)
        try:
            ans = await self._run(question, toolbox, on_event)
            if not (self.seeded and ans.stopped and not ans.text):
                self.seeded = False
                return ans
        except ClaudeSDKError, ProviderError:
            if not self.seeded:
                raise
        self.seeded, self.session_id = False, None  # the old session is gone: start again with the text
        return await self._run(self._with_history(question), toolbox, on_event)

    def options(self, toolbox: Any) -> Any:
        from claude_agent_sdk import ClaudeAgentOptions

        read_only = [PREFIX + s.name for s in toolbox.specs]
        home = self.app.settings.project_root if self.app is not None else None
        return ClaudeAgentOptions(
            tools=[],  # none of Claude Code's own tools: no files, no shell, no web
            mcp_servers=mcp_server_config(home) if read_only else {},  # none for a memory summary
            strict_mcp_config=True,  # not the user's other MCP servers
            allowed_tools=read_only,
            permission_mode="dontAsk",  # anything not allowed above is refused, never asked
            setting_sources=[],  # not the user's Claude Code settings, hooks or CLAUDE.md
            system_prompt=self.system,
            model=None if self.model in ("", "default") else self.model,
            max_turns=self.limits.max_tool_calls + 2,
            cli_path=claude_binary(),
            cwd=str(self.app.layout.root) if self.app is not None else None,
            resume=self.session_id,
            # keep any API key from StratMax's .env away: this provider runs on the user's own Claude plan
            env={"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""},
            client_app="stratmax",
            stderr=lambda _line: None,
        )

    async def _run(self, question: str, toolbox: Any, on_event: OnEvent) -> Answer:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeSDKError,
            ResultMessage,
            SystemMessage,
            TextBlock,
            ToolResultBlock,
            ToolUseBlock,
            UserMessage,
            query,
        )

        status = sign_in_status()
        if not status["signed_in"]:
            raise ProviderError(
                "Claude Code is not signed in to a Claude plan: press Sign in under"
                " Settings > Connections > Connect an AI"
            )
        ans = Answer(text="", billing="plan", model=self.model or "default")
        calls: dict[str, dict[str, Any]] = {}
        texts: list[str] = []
        try:
            async for m in query(prompt=question, options=self.options(toolbox)):
                if isinstance(m, SystemMessage) and m.subtype == "init":
                    src = (m.data or {}).get("apiKeySource")
                    if src not in (None, "none"):  # never bill an API key through this option
                        raise ProviderError("Claude Code would use an API key here, not your Claude plan; stopped")
                    ans.model = (m.data or {}).get("model") or ans.model
                elif isinstance(m, AssistantMessage):
                    for b in m.content:
                        if isinstance(b, TextBlock) and b.text.strip():
                            texts.append(b.text.strip())
                            on_event({"type": "text", "text": b.text.strip()})
                        elif isinstance(b, ToolUseBlock):
                            name = b.name.removeprefix(PREFIX)
                            calls[b.id] = {"name": name, "args": b.input, "error": False}
                            on_event({"type": "tool", "name": name, "args": b.input})
                elif isinstance(m, UserMessage) and isinstance(m.content, list):
                    for b in m.content:
                        if isinstance(b, ToolResultBlock) and b.tool_use_id in calls and b.is_error:
                            calls[b.tool_use_id]["error"] = True
                elif isinstance(m, ResultMessage):
                    self.session_id = m.session_id
                    u = m.usage or {}
                    ans.input_tokens = int(
                        (u.get("input_tokens") or 0)
                        + (u.get("cache_creation_input_tokens") or 0)
                        + (u.get("cache_read_input_tokens") or 0)
                    )
                    ans.output_tokens = int(u.get("output_tokens") or 0)
                    if m.subtype == "error_max_turns":
                        ans.stopped = (
                            f"stopped at the limit of {self.limits.max_tool_calls} tool calls (config/ai.yaml)"
                        )
                    elif m.is_error:
                        ans.stopped = f"Claude Code stopped: {m.stop_reason or m.subtype}"
                    if m.result:
                        texts.append(m.result.strip())
        except ClaudeSDKError as exc:
            raise ProviderError(f"Claude Code failed: {exc}") from exc
        ans.tool_calls = list(calls.values())
        ans.text = texts[-1] if texts else ""
        return ans


__all__ = ["ClaudeCodeProvider", "claude_binary", "sign_in_status", "start_sign_in"]
