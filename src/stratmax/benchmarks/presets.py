"""Presets (config/presets/*.yaml, D-077): named benchmark datasets and the rules that pick their matches.

A preset's matches are the stored matches tagged `benchmark:<id>`. Its rules decide which of those count right now:
not older than `max_age_days`, not before `patch_cutoff`, only `teams` (or all), and at most
`max_maps_per_team_per_map` newest maps per team per map. Matches that don't count are kept on disk and listed with
the reason. Pure functions apart from reading the YAML files.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from stratmax.settings.loader import ConfigError
from stratmax.settings.yamlcache import load_yaml


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    tier: str  # tier1 / division
    division: str | None
    region: str
    source: str
    max_age_days: int | None = None
    max_maps_per_team_per_map: int | None = None
    patch_cutoff: date | None = None
    teams: tuple[str, ...] = ()  # empty = all
    scouting: tuple[str, ...] = ()  # teams whose full scouting views may use these demos
    scout_all: bool = False  # `scouting: all`: every team in this preset's demos (D-132)
    min_player_rounds: int = 20
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


def _date(v: Any) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v))


def load_presets(config_dir: Path) -> dict[str, Preset]:
    folder = config_dir / "presets"
    out: dict[str, Preset] = {}
    for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
        try:
            d = load_yaml(path) or {}
            rules = d.get("rules") or {}
            teams = d.get("teams")
            scout = d.get("scouting")
            scout_all = isinstance(scout, str) and scout.strip().lower() == "all"
            named = [scout] if isinstance(scout, str) else scout or []
            p = Preset(
                id=str(d["id"]),
                name=str(d.get("name") or d["id"]),
                tier=str(d.get("tier") or "division"),
                division=d.get("division"),
                region=str(d.get("region") or "world"),
                source=str(d.get("source") or "manual"),
                max_age_days=rules.get("max_age_days"),
                max_maps_per_team_per_map=rules.get("max_maps_per_team_per_map"),
                patch_cutoff=_date(rules.get("patch_cutoff")),
                teams=() if teams in (None, "all") else tuple(str(t) for t in teams),
                scouting=() if scout_all else tuple(str(t) for t in named),
                scout_all=scout_all,
                min_player_rounds=int(d.get("min_player_rounds") or 20),
                raw=d,
            )
        except (KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
            raise ConfigError(f"{path}: invalid preset ({exc})") from exc
        if p.id in out:
            raise ConfigError(f"{path}: preset id {p.id!r} is used twice")
        out[p.id] = p
    return out


def references(
    presets: dict[str, Preset], current: str | None, target: str | None, region: str
) -> dict[str, str | None]:
    """Preset ids for the three references: the team's current division, its target division and tier 1."""

    def find(division: str | None) -> str | None:
        if not division:
            return None
        hits = [p.id for p in presets.values() if (p.division or "").lower() == division.lower() and p.region == region]
        return hits[0] if hits else None

    tier1 = next((p.id for p in presets.values() if p.tier == "tier1"), None)
    return {"current_division": find(current), "target_division": find(target), "tier1": tier1}


def apply_rules(matches: pl.DataFrame, p: Preset, today: date | None = None) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(matches that count, matches left out with `reason`). matches: match_id, map_name, played_at, team_a_name,
    team_b_name."""
    today = today or date.today()
    rows = matches.sort("played_at", descending=True, nulls_last=True).to_dicts()
    kept, out = [], []
    per_team: dict[tuple[str, str], int] = {}
    for m in rows:
        played: datetime | None = m.get("played_at")
        day = played.date() if isinstance(played, datetime) else played
        reason = None
        if p.max_age_days is not None and day is not None and day < today - timedelta(days=int(p.max_age_days)):
            reason = f"older than {p.max_age_days} days"
        elif p.patch_cutoff is not None and day is not None and day < p.patch_cutoff:
            reason = f"before the patch cutoff {p.patch_cutoff.isoformat()}"
        elif p.teams and not ({m.get("team_a_name"), m.get("team_b_name")} & set(p.teams)):
            reason = "neither team is in the preset's team list"
        elif p.max_maps_per_team_per_map is not None:
            teams = [t for t in (m.get("team_a_name"), m.get("team_b_name")) if t]
            if teams and all(per_team.get((t, m["map_name"]), 0) >= p.max_maps_per_team_per_map for t in teams):
                reason = f"both teams already have {p.max_maps_per_team_per_map} newer maps on {m['map_name']}"
        if reason:
            out.append({**m, "reason": reason})
            continue
        for t in (m.get("team_a_name"), m.get("team_b_name")):
            if t:
                per_team[(t, m["map_name"])] = per_team.get((t, m["map_name"]), 0) + 1
        kept.append(m)
    schema = matches.schema
    keep = pl.DataFrame(kept, schema=schema) if kept else matches.clear()
    left = pl.DataFrame(out) if out else matches.clear().with_columns(reason=pl.lit(None, dtype=pl.String))
    return keep, left


__all__ = ["Preset", "apply_rules", "load_presets", "references"]
