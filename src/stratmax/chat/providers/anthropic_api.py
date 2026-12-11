"""Claude through the Claude API with the user's own key (Messages API, manual tool loop; D-133).

StratMax owns the loop (not the SDK's tool runner) so the limits and the cost line work the same for every provider.
Tools and the system prompt never change within a conversation, so they are cached (`cache_control`).
"""

from __future__ import annotations

import json
from typing import Any

from stratmax.chat.config import cost_usd
from stratmax.chat.providers import Answer, OnEvent, Provider, ProviderError

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def tool_defs(toolbox: Any) -> list[dict[str, Any]]:
    return [{"name": s.name, "description": s.description, "input_schema": s.schema} for s in toolbox.specs]


class AnthropicProvider(Provider):
    def __init__(self, *args: Any, client: Any = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.messages: list[dict[str, Any]] = []
        self._client = client
        self._live: Any = None

    def seed(self, history: list[tuple[str, str]], resume: str | None = None) -> None:
        for q, a in history:
            self.messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a or "(no answer)"}]

    def client(self) -> Any:
        """A client for this question's event loop (each question runs its own loop), or the one a test gave."""
        if self._client is not None:
            return self._client
        if self._live is None:
            import anthropic

            key = self.cfg.key()
            if not key:
                raise ProviderError(
                    f"no {self.cfg.key_env} in .env: add your Claude API key under"
                    " Settings > Connections > Connect an AI"
                )
            self._live = anthropic.AsyncAnthropic(api_key=key, max_retries=2, timeout=300.0)
        return self._live

    async def _create(self, tools: list[dict[str, Any]], final: bool) -> Any:
        kw: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "system": self.system,
            "messages": self.messages,
            "cache_control": {"type": "ephemeral"},
        }
        if tools:  # a summary for the memory column asks with no tools
            kw["tools"] = tools
        if final and tools:
            kw["tool_choice"] = {"type": "none"}
        c = self.client()
        if self.model in self.cfg.fallbacks:  # a declined answer is handed to another model server-side
            return await c.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kw)
        return await c.messages.create(**kw)

    async def ask(self, question: str, toolbox: Any, on_event: OnEvent) -> Answer:
        import anthropic

        self._live = None
        tools = tool_defs(toolbox)
        self.messages.append({"role": "user", "content": question})
        ans = Answer(text="", billing=self.cfg.billing, model=self.model)
        weighted_in = 0.0
        final = False
        while True:
            try:
                r = await self._create(tools, final)
            except anthropic.AuthenticationError as exc:
                raise ProviderError(
                    "the Claude API key was refused: check it under Settings > Connections > Connect an AI"
                ) from exc
            except anthropic.RateLimitError as exc:
                raise ProviderError("the Claude API is rate-limiting this key; try again in a minute") from exc
            except anthropic.APIStatusError as exc:
                raise ProviderError(f"the Claude API answered {exc.status_code}: {exc.message}") from exc
            except anthropic.APIConnectionError as exc:
                raise ProviderError("could not reach the Claude API (network)") from exc
            u = r.usage
            created = getattr(u, "cache_creation_input_tokens", 0) or 0
            read = getattr(u, "cache_read_input_tokens", 0) or 0
            ans.input_tokens += u.input_tokens + created + read
            ans.output_tokens += u.output_tokens
            weighted_in += u.input_tokens + 1.25 * created + 0.1 * read
            self.messages.append({"role": "assistant", "content": r.content})
            if r.stop_reason == "pause_turn":
                continue
            uses = [b for b in r.content if b.type == "tool_use"]
            text = "\n".join(b.text for b in r.content if b.type == "text").strip()
            if text:
                on_event({"type": "text", "text": text})
            if r.stop_reason == "refusal":
                ans.stopped = "the model declined to answer this"
            elif r.stop_reason == "max_tokens":
                ans.stopped = "the answer hit its length limit"
            if not uses or r.stop_reason != "tool_use":
                ans.text = text
                break
            results = []
            for b in uses:
                if len(ans.tool_calls) >= self.limits.max_tool_calls:
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": b.id,
                            "content": "tool-call limit reached: answer now with what you have",
                            "is_error": True,
                        }
                    )
                    final = True
                    continue
                on_event({"type": "tool", "name": b.name, "args": b.input})
                res = await toolbox.call(b.name, b.input if isinstance(b.input, dict) else json.loads(b.input))
                ans.tool_calls.append({"name": b.name, "args": b.input, "error": res.is_error})
                results.append(
                    {"type": "tool_result", "tool_use_id": b.id, "content": res.text, "is_error": res.is_error}
                )
            self.messages.append({"role": "user", "content": results})  # all results in one message
            if final:
                ans.stopped = f"stopped at the limit of {self.limits.max_tool_calls} tool calls (config/ai.yaml)"
        ans.cost_usd = cost_usd(self.cfg, self.model, round(weighted_in), ans.output_tokens)
        return ans


__all__ = ["AnthropicProvider", "tool_defs"]
