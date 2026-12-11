"""Any AI with an OpenAI-compatible Chat Completions endpoint (D-133): OpenAI, Gemini, OpenRouter, Mistral, xAI,
DeepSeek, Groq, and local models in Ollama or LM Studio. One base URL per provider in `config/ai.yaml`."""

from __future__ import annotations

import json
from typing import Any

from stratmax.chat.config import cost_usd
from stratmax.chat.providers import Answer, OnEvent, Provider, ProviderError


def tool_defs(toolbox: Any) -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": s.name, "description": s.description, "parameters": s.schema}}
        for s in toolbox.specs
    ]


def make_client(cfg: Any, timeout: float = 300.0) -> Any:
    import openai

    key = cfg.key()
    if cfg.needs_key and not key:
        raise ProviderError(f"no {cfg.key_env} in .env: add your key under Settings > Connections > Connect an AI")
    # local servers ask for no key, but the client needs a value
    return openai.AsyncOpenAI(api_key=key or "local", base_url=cfg.base_url, max_retries=2, timeout=timeout)


async def list_models(cfg: Any) -> list[str]:
    """The provider's own model list (`GET /models`); local servers list the models that are downloaded."""
    import openai

    try:
        page = await make_client(cfg, timeout=20.0).models.list()
    except openai.AuthenticationError as exc:
        raise ProviderError("the key was refused") from exc
    except openai.APIConnectionError as exc:
        where = "is it running on this PC?" if cfg.billing == "local" else "network"
        raise ProviderError(f"could not reach {cfg.label} ({where})") from exc
    except openai.APIStatusError as exc:
        raise ProviderError(f"{cfg.label} answered {exc.status_code}") from exc
    return sorted(m.id for m in page.data)


class OpenAICompatProvider(Provider):
    def __init__(self, *args: Any, client: Any = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": self.system}]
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
            self._live = make_client(self.cfg)
        return self._live

    async def ask(self, question: str, toolbox: Any, on_event: OnEvent) -> Answer:
        import openai

        if not self.model:
            raise ProviderError(f"pick a model for {self.cfg.label} first")
        self._live = None
        tools = tool_defs(toolbox)
        self.messages.append({"role": "user", "content": question})
        ans = Answer(text="", billing=self.cfg.billing, model=self.model)
        final = False
        while True:
            kw: dict[str, Any] = {"model": self.model, "messages": self.messages}
            if tools:  # a summary for the memory column asks with no tools
                kw["tools"] = tools
            if final and tools:
                kw["tool_choice"] = "none"
            try:
                r = await self.client().chat.completions.create(**kw)
            except openai.AuthenticationError as exc:
                raise ProviderError(
                    f"{self.cfg.label} refused the key: check it under Settings > Connections > Connect an AI"
                ) from exc
            except openai.RateLimitError as exc:
                raise ProviderError(f"{self.cfg.label} is rate-limiting this key; try again in a minute") from exc
            except openai.APIConnectionError as exc:
                where = "is it running on this PC?" if self.cfg.billing == "local" else "network"
                raise ProviderError(f"could not reach {self.cfg.label} ({where})") from exc
            except openai.APIStatusError as exc:
                raise ProviderError(f"{self.cfg.label} answered {exc.status_code}: {exc.message}") from exc
            if r.usage:
                ans.input_tokens += r.usage.prompt_tokens or 0
                ans.output_tokens += r.usage.completion_tokens or 0
            choice = r.choices[0]
            msg = choice.message
            calls = list(msg.tool_calls or [])
            text = (msg.content or "").strip()
            if text:
                on_event({"type": "text", "text": text})
            entry: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
            if calls:
                entry["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.function.name, "arguments": c.function.arguments},
                    }
                    for c in calls
                ]
            self.messages.append(entry)
            if choice.finish_reason == "length":
                ans.stopped = "the answer hit its length limit"
            if not calls:
                ans.text = text
                break
            if final:  # a model that ignores tool_choice="none": stop here
                ans.text = text or "(the model kept asking for tools after the limit)"
                break
            for c in calls:
                if len(ans.tool_calls) >= self.limits.max_tool_calls:
                    content, final = "tool-call limit reached: answer now with what you have", True
                else:
                    try:
                        args = json.loads(c.function.arguments or "{}")
                    except ValueError:
                        args = None
                    on_event({"type": "tool", "name": c.function.name, "args": args})
                    if args is None:
                        res_text, err = "the arguments were not valid JSON; call the tool again", True
                    else:
                        res = await toolbox.call(c.function.name, args)
                        res_text, err = res.text, res.is_error
                    ans.tool_calls.append({"name": c.function.name, "args": args, "error": err})
                    content = ("ERROR: " + res_text) if err else res_text
                self.messages.append({"role": "tool", "tool_call_id": c.id, "content": content})
            if final:
                ans.stopped = f"stopped at the limit of {self.limits.max_tool_calls} tool calls (config/ai.yaml)"
        ans.cost_usd = cost_usd(self.cfg, self.model, ans.input_tokens, ans.output_tokens)
        return ans


__all__ = ["OpenAICompatProvider", "list_models", "make_client", "tool_defs"]
