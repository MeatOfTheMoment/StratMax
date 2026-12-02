"""config/my_team.yaml as typed settings (Phase 3, D-013, D-050)."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from stratmax.settings.loader import ConfigError, read_yaml

STATUSES = ("active", "stand-in", "benched", "former", "trial", "prospect")
# Statuses that make a player count as "us" when recognising our side in a demo.
PLAYING_STATUSES = ("active", "stand-in", "benched", "trial")
ROLES = ("entry", "second", "support", "awp", "lurker", "anchor", "rotator", "igl")

Status = Literal["active", "stand-in", "benched", "former", "trial", "prospect"]


class _S(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TeamInfo(_S):
    name: str
    aliases: list[str] = Field(default_factory=list)
    faceit_team_id: str | None = None
    region: str = "NA"
    current_division: str | None = None
    target_division: str | None = None
    map_pool: list[str] = Field(default_factory=list)

    def names(self) -> list[str]:
        return [self.name, *self.aliases]


class Recognition(_S):
    min_roster_players: int = Field(3, ge=1, le=5)


class SeedEntry(_S):
    steamid: int
    name: str | None = None
    status: Status = "active"
    role: str | None = None
    since: date | None = None
    until: date | None = None


class MyTeam(_S):
    team: TeamInfo
    recognition: Recognition = Field(default_factory=Recognition)
    roster_seed: list[SeedEntry] = Field(default_factory=list)


def load_my_team(config_dir: Path) -> MyTeam | None:
    # STRATMAX_TEAM_FILE: use another my_team.yaml (the tests use a fixed example team)
    path = (
        Path(os.environ["STRATMAX_TEAM_FILE"]) if os.environ.get("STRATMAX_TEAM_FILE") else config_dir / "my_team.yaml"
    )
    if not path.is_file():
        return None
    try:
        mt = MyTeam.model_validate(read_yaml(path))
    except ValidationError as exc:
        lines = [f"  {'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()]
        raise ConfigError(f"{path} has invalid settings:\n" + "\n".join(lines)) from exc
    for e in mt.roster_seed:
        if e.role and e.role not in ROLES:
            raise ConfigError(f"{path}: role {e.role!r} for {e.name or e.steamid} is not one of {', '.join(ROLES)}")
    return mt
