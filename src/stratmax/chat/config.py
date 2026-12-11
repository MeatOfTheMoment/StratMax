"""`config/ai.yaml`: the AIs StratMax can ask and the limits of one question (D-133)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from stratmax.settings.loader import ConfigError, read_yaml

KINDS = ("anthropic", "openai", "claude_code")
BILLING = ("api", "plan", "local")


@dataclass(frozen=True)
class ProviderConfig:
    id: str
    label: str
    kind: str
    billing: str
    model: str = ""
    models: tuple[str, ...] = ()
    key_env: str | None = None
    key_url: str | None = None
    base_url: str | None = None
    prices: dict[str, tuple[float, float]] = field(default_factory=dict)
    fallbacks: tuple[str, ...] = ()
    small_tools: bool = False
    enabled: bool = True

    def key(self) -> str | None:
        """The provider's key from the environment (.env is loaded at start), or None. Never logged."""
        return (os.environ.get(self.key_env) or None) if self.key_env else None

    @property
    def needs_key(self) -> bool:
        return bool(self.key_env)


@dataclass(frozen=True)
class Limits:
    max_tool_calls: int = 25
    warn_cost_usd: float = 0.5
    max_result_chars: int = 40000


@dataclass(frozen=True)
class AIConfig:
    providers: dict[str, ProviderConfig]
    default_provider: str
    limits: Limits
    core_tools: tuple[str, ...]
    write_tools: tuple[str, ...] = ()  # tools that create something, allowed in the chat anyway (D-138)


def _price(v: Any) -> tuple[float, float]:
    a, b = v
    return float(a), float(b)


def load_ai(config_dir: Path) -> AIConfig:
    raw = read_yaml(config_dir / "ai.yaml") if (config_dir / "ai.yaml").is_file() else {}
    out: dict[str, ProviderConfig] = {}
    try:
        for pid, d in (raw.get("providers") or {}).items():
            kind, billing = str(d["kind"]), str(d.get("billing") or "api")
            if kind not in KINDS or billing not in BILLING:
                raise ValueError(f"kind must be one of {KINDS} and billing one of {BILLING}")
            out[str(pid)] = ProviderConfig(
                id=str(pid),
                label=str(d.get("label") or pid),
                kind=kind,
                billing=billing,
                model=str(d.get("model") or ""),
                models=tuple(str(m) for m in d.get("models") or ()),
                key_env=d.get("key_env") or None,
                key_url=d.get("key_url") or None,
                base_url=d.get("base_url") or None,
                prices={str(m): _price(p) for m, p in (d.get("prices") or {}).items()},
                fallbacks=tuple(str(m) for m in d.get("fallbacks") or ()),
                small_tools=bool(d.get("small_tools")),
                enabled=d.get("enabled", True) is not False,
            )
        lim = raw.get("limits") or {}
        limits = Limits(
            max_tool_calls=int(lim.get("max_tool_calls", 25)),
            warn_cost_usd=float(lim.get("warn_cost_usd", 0.5)),
            max_result_chars=int(lim.get("max_result_chars", 40000)),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(f"config/ai.yaml: {exc}") from exc
    default = str(raw.get("default_provider") or next(iter(out), ""))
    if out and default not in out:
        raise ConfigError(f"config/ai.yaml: default_provider {default!r} is not one of the providers")
    return AIConfig(
        out,
        default,
        limits,
        tuple(str(t) for t in raw.get("core_tools") or ()),
        tuple(str(t) for t in raw.get("write_tools") or ()),
    )


def cost_usd(p: ProviderConfig, model: str, input_tokens: int, output_tokens: int) -> float | None:
    """US$ for these tokens, from the provider's prices; None when the model has no price in config."""
    if p.billing != "api" or model not in p.prices:
        return None
    pin, pout = p.prices[model]
    return round((input_tokens * pin + output_tokens * pout) / 1_000_000, 6)


__all__ = ["AIConfig", "Limits", "ProviderConfig", "cost_usd", "load_ai"]
