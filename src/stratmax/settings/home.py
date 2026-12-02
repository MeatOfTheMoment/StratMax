"""Where an installed StratMax keeps the user's own things (Phase 12c, D-117).

A source checkout (the owner's project folder) keeps everything in the project: `config/`, `mapdata/`, `data/`.
An installed copy has a file `installed.json` next to its `pyproject.toml`; the program folder is then replaced by
every update, so the user's own things live in their **StratMax folder** instead (chosen at install, default
`%LOCALAPPDATA%\\StratMax`, remembered in `%APPDATA%\\StratMax\\location.json`):

    <StratMax folder>\\config\\    settings, my_team.yaml, presets (copied from the program on first use)
    <StratMax folder>\\mapdata\\   zone files, jump spots, low-contrast spots (the map editor writes here)
    <StratMax folder>\\.env        FACEIT key and other secrets
    <StratMax folder>\\...         the database, stored demos, Parquet tables, notes, logs (as data\\ today)

`prepare_home` runs at every start: it copies shipped files the user does not have yet and refreshes the shipped
game data (prices, economy defaults, patches, weapon names, analysis thresholds) that the user never edits, but never
overwrites the user's own files: settings, my_team.yaml, presets, and anything in mapdata\\.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

INSTALLED_MARKER = "installed.json"
# config files that belong to the user once they exist (changed through the app or by hand)
USER_CONFIG = ("settings.yaml", "my_team.yaml", "presets")


def is_installed(program_root: Path) -> bool:
    return (program_root / INSTALLED_MARKER).is_file()


def location_file() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "StratMax" / "location.json"


def default_home() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "StratMax"


def installed_home() -> Path:
    """The StratMax folder of an installed copy: STRATMAX_DATA_DIR, else location.json, else the default."""
    env = os.environ.get("STRATMAX_DATA_DIR")
    if env:
        return Path(os.path.expandvars(env)).expanduser()
    try:
        data = json.loads(location_file().read_text(encoding="utf-8"))
        if data.get("data_dir"):
            return Path(os.path.expandvars(str(data["data_dir"]))).expanduser()
    except OSError, ValueError, AttributeError:
        pass
    return default_home()


def _copy_tree_missing(src: Path, dst: Path) -> list[str]:
    """Copy files from src that dst lacks; never overwrite."""
    added = []
    for f in src.rglob("*"):
        if f.is_dir() or "__pycache__" in f.parts:
            continue
        target = dst / f.relative_to(src)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
            added.append(target.relative_to(dst).as_posix())
    return added


def prepare_home(program_root: Path, home: Path) -> dict[str, list[str]]:
    """Make sure the user's StratMax folder has its config and map data (see the module docstring)."""
    home.mkdir(parents=True, exist_ok=True)
    report = {"added": [], "refreshed": []}
    src_cfg, dst_cfg = program_root / "config", home / "config"
    if src_cfg.is_dir():
        for f in src_cfg.rglob("*"):
            if f.is_dir() or "__pycache__" in f.parts:
                continue
            rel = f.relative_to(src_cfg)
            target = dst_cfg / rel
            mine = rel.parts[0] in USER_CONFIG
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, target)
                report["added"].append(f"config/{rel.as_posix()}")
            elif not mine and target.read_bytes() != f.read_bytes():
                shutil.copy2(f, target)  # shipped game data: the new version wins
                report["refreshed"].append(f"config/{rel.as_posix()}")
    if (program_root / "mapdata").is_dir():
        report["added"] += [f"mapdata/{p}" for p in _copy_tree_missing(program_root / "mapdata", home / "mapdata")]
    return report


__all__ = ["INSTALLED_MARKER", "default_home", "installed_home", "is_installed", "location_file", "prepare_home"]
