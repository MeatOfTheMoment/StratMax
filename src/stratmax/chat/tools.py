"""StratMax's tools for an AI: the MCP server's own tools, called in-process (D-133).

The MCP server object is used through `mcp.Client(server)` (an in-memory connection, no subprocess), so a chat gets
exactly what Claude Code or Claude Desktop get: the same descriptions and arguments, and every result after the same
`privacy.redact` pass (private notes never leave StratMax). Results go to the AI as compact JSON; one that is too
long is shortened at item level, so it stays valid JSON and says what was left out (D-148).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]
    read_only: bool


@dataclass(frozen=True)
class ToolResult:
    text: str
    is_error: bool


class ToolBox:
    """`async with ToolBox() as tb:` lists and calls the tools; `only` limits them to a few (small local models)."""

    def __init__(self, server: Any = None, only: tuple[str, ...] = (), max_chars: int = 40000):
        self._server = server
        self._only = set(only)
        self.max_chars = max_chars
        self._client: Any = None
        self.specs: list[ToolSpec] = []

    async def __aenter__(self) -> ToolBox:
        from mcp import Client

        if self._server is None:
            from stratmax.mcp_server.server import mcp as server

            self._server = server
        self._client = Client(self._server)
        await self._client.__aenter__()
        tools = (await self._client.list_tools()).tools
        self.specs = [
            ToolSpec(
                name=t.name,
                description=" ".join((t.description or "").split()),
                schema=dict(t.input_schema or {"type": "object", "properties": {}}),
                read_only=bool(t.annotations and t.annotations.read_only_hint),
            )
            for t in tools
            if not self._only or t.name in self._only
        ]
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._client.__aexit__(*exc)

    def names(self) -> set[str]:
        return {s.name for s in self.specs}

    async def call(self, name: str, arguments: dict[str, Any] | None) -> ToolResult:
        if name not in self.names():
            return ToolResult(f"there is no tool called {name!r}", True)
        if arguments is not None and not isinstance(arguments, dict):
            return ToolResult("the arguments must be a JSON object", True)
        try:
            res = await self._client.call_tool(name, arguments or {})
        except Exception as exc:  # a broken call goes back to the model as a tool error, never a crash
            return ToolResult(f"the tool failed: {type(exc).__name__}: {exc}", True)
        text = "\n".join(getattr(c, "text", "") for c in res.content if getattr(c, "type", "") == "text")
        return ToolResult(fit_text(text, self.max_chars) or "(empty result)", bool(res.is_error))


ASK_LESS = "ask for less, e.g. a map, a player, a match or a smaller limit"


def _compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _lists(data: Any, path: str = "") -> list[tuple[str, list]]:
    """Every list in a JSON value with its path (e.g. "rounds", "teams.us.players")."""
    found: list[tuple[str, list]] = []
    if isinstance(data, dict):
        for k, v in data.items():
            found += _lists(v, f"{path}.{k}" if path else str(k))
    elif isinstance(data, list):
        found.append((path or "(top)", data))
        for i, v in enumerate(data):
            found += _lists(v, f"{path}[{i}]")
    return found


def fit_text(text: str, max_chars: int) -> str:
    """A tool result as compact JSON, at most `max_chars` long, still valid JSON (D-148).

    Too long: the list taking the most room keeps the first half of its items (results list the most important
    first), again until it fits, and `_cut` says per list how many items were kept of how many. Text that isn't
    JSON is cut at max_chars with a note.
    """
    try:
        data = json.loads(text)
    except ValueError:
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + f"\n[cut: the result had {len(text)} characters; {ASK_LESS}]"
    out = _compact(data)
    if len(out) <= max_chars:
        return out
    full = len(out)
    kept: dict[str, tuple[int, int]] = {}
    while len(out) > max_chars:
        cands = [(len(_compact(lst)), p, lst) for p, lst in _lists(data) if len(lst) > 1]
        if not cands:
            break
        _size, path, lst = max(cands, key=lambda c: c[0])
        total = kept.get(path, (0, len(lst)))[1]
        del lst[max(1, len(lst) // 2) :]
        kept[path] = (len(lst), total)
        note = {
            "why": f"the result had {full} characters, more than this chat takes ({max_chars}); {ASK_LESS}",
            "lists_shortened": {p: f"first {k} of {t} items" for p, (k, t) in kept.items()},
        }
        out = _compact({"_cut": note, **data} if isinstance(data, dict) else {"_cut": note, "result": data})
    if len(out) > max_chars:  # nothing left to shorten: say so rather than send broken JSON
        return _compact({"_cut": f"the result had {full} characters and could not be shortened; {ASK_LESS}"})
    return out


__all__ = ["ToolBox", "ToolResult", "ToolSpec", "fit_text"]
