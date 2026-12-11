"""Typed settings. Every field mirrors a commented entry in `config/settings.yaml`."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MATCH_TYPES = ("official", "scrim", "pug", "practice", "trial", "unknown")
SCOPES = ("my_team", "opponent", "prospect", "trial", "benchmark")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InboxSettings(_Strict):
    paths: list[Path] = Field(default_factory=list)
    poll_seconds: int = Field(30, ge=5, le=3600)
    stable_seconds: float = Field(5.0, ge=0, le=600)
    after_ingest: Literal["keep", "delete"] = "delete"  # no longer used (D-128): originals go once stored
    default_scopes: list[str] = Field(default_factory=list)
    default_match_type: str = "unknown"
    benchmark_folder: str = Field("benchmarks", min_length=1, pattern=r'^[^\\/:*?"<>|.][^\\/:*?"<>|]*$')


class ExtractionSettings(_Strict):
    max_total_bytes: int = Field(8 * 1024**3, ge=1024**2)
    max_entries: int = Field(64, ge=1, le=10_000)
    max_nesting: int = Field(1, ge=0, le=3)
    rar_tool: str = "auto"


class StorageSettings(_Strict):
    zstd_level: int = Field(9, ge=1, le=22)
    zstd_workers: int = Field(4, ge=0, le=64)
    lock_timeout_seconds: float = Field(10.0, ge=0.1, le=600)


class IngestSettings(_Strict):
    snapshot_seconds: float = Field(0.5, gt=0, le=10)
    input_history_window_seconds: float = Field(1.0, ge=0, le=10)
    input_coverage_good: float = Field(0.8, ge=0, le=1)
    parse_workers: int = Field(4, ge=1, le=8)


class CS2Settings(_Strict):
    # where `stratmax mistakes export` puts playable demo copies; "auto" = <Steam>\steamapps\common\Counter-Strike
    # Global Offensive\game\csgo when it exists. CS2's playdemo reads paths relative to that folder.
    demo_folder: str = "auto"
    seconds_before: float = Field(5.0, ge=0, le=60)


class UpdateSettings(_Strict):
    # Installed copies only (Phase 12d): look for a newer release on this GitHub repository ("owner/name") once a day
    repo: str = Field("", pattern=r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?$")
    check: bool = True


class ConnectionSettings(_Strict):
    # Phase 13 (D-120): Steam avatars and names for players on the app's pages (the Steam Web API with a key, or
    # Steam's public profile feed without one), cached for `profile_days`
    steam_profiles: bool = True
    profile_days: int = Field(7, ge=1, le=90)


class Settings(_Strict):
    project_root: Path  # the program (a source checkout, or the installed program folder)
    data_dir: Path
    # where config/ and mapdata/ are read and written: the project itself, or the user's StratMax folder when
    # installed (D-117)
    home_dir: Path | None = None
    installed: bool = False
    inbox: InboxSettings = Field(default_factory=InboxSettings)
    extraction: ExtractionSettings = Field(default_factory=ExtractionSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    ingest: IngestSettings = Field(default_factory=IngestSettings)
    cs2: CS2Settings = Field(default_factory=CS2Settings)
    updates: UpdateSettings = Field(default_factory=UpdateSettings)
    connections: ConnectionSettings = Field(default_factory=ConnectionSettings)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @property
    def home(self) -> Path:
        return self.home_dir or self.project_root

    @property
    def config_dir(self) -> Path:
        return self.home / "config"

    @property
    def mapdata_dir(self) -> Path:
        return self.home / "mapdata"
