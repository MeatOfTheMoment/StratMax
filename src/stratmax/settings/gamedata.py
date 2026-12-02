"""Versioned game knowledge from config/: item prices and economy defaults (decisions D-009, D-024)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from stratmax.settings.loader import ConfigError, read_yaml


@dataclass(frozen=True)
class PriceTable:
    id: str
    prices: dict[str, int]
    verified: dict[str, bool]
    by_defindex: dict[int, str]
    slots: dict[str, str]

    def price(self, item: str) -> int | None:
        return self.prices.get(item)

    def name(self, defindex: int | None) -> str | None:
        return self.by_defindex.get(defindex) if defindex is not None else None


@dataclass(frozen=True)
class EconomyRules:
    id: str
    values: dict[str, Any]

    def v(self, section: str, key: str) -> Any:
        try:
            return self.values[section][key]["value"]
        except KeyError as exc:
            raise ConfigError(f"economy_defaults.yaml ruleset {self.id}: missing {section}.{key}") from exc

    def get(self, section: str, key: str, default: Any = None) -> Any:
        spec = self.values.get(section, {}).get(key)
        return spec["value"] if isinstance(spec, dict) and "value" in spec else default

    def kill_reward(self, weapon: str | None) -> int:
        """Money for killing an enemy with this weapon (kill_rewards, else player.kill_default)."""
        w = (weapon or "").lower()
        if w.startswith("knife") or w == "bayonet":
            w = "knife"
        r = self.get("kill_rewards", w)
        return int(r) if r is not None else int(self.v("player", "kill_default"))


def _pick(entries: list[dict[str, Any]], when: date | None, file: str) -> dict[str, Any]:
    if not entries:
        raise ConfigError(f"{file}: no entries")
    dated = []
    for e in entries:
        vf = e.get("valid_from")
        if isinstance(vf, str):
            vf = date.fromisoformat(vf)
        if not isinstance(vf, date):
            raise ConfigError(f"{file}: entry {e.get('id')!r} needs a valid_from date")
        dated.append((vf, e))
    dated.sort(key=lambda x: x[0])
    if when is None:
        return dated[-1][1]
    chosen = dated[0][1]
    for vf, e in dated:
        if vf <= when:
            chosen = e
    return chosen


def _as_date(when: date | datetime | None) -> date | None:
    if isinstance(when, datetime):
        return when.date()
    return when


def load_price_table(config_dir: Path, when: date | datetime | None = None) -> PriceTable:
    data = read_yaml(config_dir / "item_prices.yaml")
    e = _pick(data.get("price_tables") or [], _as_date(when), "item_prices.yaml")
    items = e.get("items") or {}
    prices, verified, by_defindex, slots = {}, {}, {}, {}
    for name, spec in items.items():
        if not isinstance(spec, dict):
            raise ConfigError(f"item_prices.yaml {e['id']}: item {name!r} must be a mapping")
        if "price" in spec:
            if not isinstance(spec["price"], int):
                raise ConfigError(f"item_prices.yaml {e['id']}: item {name!r} needs an integer price")
            prices[name] = spec["price"]
            verified[name] = spec.get("verified") == "observed"
        if "defindex" in spec:
            d = spec["defindex"]
            if not isinstance(d, int) or d in by_defindex:
                raise ConfigError(f"item_prices.yaml {e['id']}: item {name!r} has a missing or repeated defindex")
            by_defindex[d] = name
        slots[name] = str(spec.get("slot", "other"))
    return PriceTable(e["id"], prices, verified, by_defindex, slots)


def load_economy_rules(config_dir: Path, when: date | datetime | None = None) -> EconomyRules:
    data = read_yaml(config_dir / "economy_defaults.yaml")
    e = _pick(data.get("rulesets") or [], _as_date(when), "economy_defaults.yaml")
    return EconomyRules(e["id"], {k: v for k, v in e.items() if isinstance(v, dict)})


@dataclass(frozen=True)
class ResolvedRules:
    """The economy rules one match was played with (D-009, D-084): defaults file entry + the demo's convars."""

    rules: EconomyRules
    defaults_id: str
    overrides: list[dict[str, Any]]  # {key, convar, default, demo}
    convars_seen: dict[str, str]  # economy convars the demo recorded (overriding or not)

    @property
    def ruleset_id(self) -> str:
        if not self.overrides:
            return self.defaults_id
        import hashlib
        import json

        blob = json.dumps(self.overrides, sort_keys=True, default=str).encode()
        return f"{self.defaults_id}+{hashlib.sha256(blob).hexdigest()[:8]}"

    def as_json(self) -> dict[str, Any]:
        return {
            section: {k: (v.get("value") if isinstance(v, dict) else v) for k, v in keys.items()}
            for section, keys in self.rules.values.items()
        }


def _num(text: str) -> int | None:
    try:
        return round(float(text))
    except TypeError, ValueError:
        return None


def resolve_economy_rules(defaults: EconomyRules, convars: dict[str, str]) -> ResolvedRules:
    """Override the defaults with every economy value the demo records (each value names its `convar`)."""
    values = {
        s: {k: dict(v) if isinstance(v, dict) else v for k, v in keys.items()} for s, keys in defaults.values.items()
    }
    overrides: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    for section, keys in values.items():
        for key, spec in keys.items():
            if not isinstance(spec, dict) or "convar" not in spec:
                continue
            names = spec["convar"] if isinstance(spec["convar"], list) else [spec["convar"]]
            found = {n: convars[n] for n in names if n in convars}
            seen.update(found)
            if not found:
                continue
            default = spec["value"]
            if section == "round_loss" and key == "ladder":
                base = _num(found.get(names[0], "")) if names[0] in found else default[0]
                step = (
                    _num(found.get(names[1], "")) if len(names) > 1 and names[1] in found else default[1] - default[0]
                )
                if base is None or step is None:
                    continue
                new: Any = [base + i * step for i in range(len(default))]
            else:
                new = _num(found[names[0]])
                if new is None:
                    continue
            if new != default:
                spec["value"] = new
                spec["verified"] = "demo"
                overrides.append(
                    {"key": f"{section}.{key}", "convar": ",".join(found), "default": default, "demo": new}
                )
    return ResolvedRules(EconomyRules(defaults.id, values), defaults.id, overrides, seen)
