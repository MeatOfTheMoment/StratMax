"""Find the project, read `config/settings.yaml` and `.env`, and build validated `Settings`."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import ValidationError

from stratmax.settings.models import MATCH_TYPES, SCOPES, Settings
from stratmax.settings.yamlcache import load_yaml


class ConfigError(Exception):
    """A config file is missing or invalid. The message names the file and the setting."""


def find_project_root(start: Path | None = None) -> Path:
    """The folder holding `config/settings.yaml`.

    Order: the STRATMAX_HOME environment variable, then the current folder and its parents,
    then the folder this package was installed from (src layout).
    """
    env = os.environ.get("STRATMAX_HOME")
    if env:
        root = Path(env).expanduser().resolve()
        if not (root / "config" / "settings.yaml").is_file():
            raise ConfigError(f"STRATMAX_HOME={root} has no config/settings.yaml")
        return root
    here = (start or Path.cwd()).resolve()
    for cand in (here, *here.parents):
        if (cand / "config" / "settings.yaml").is_file() and (cand / "pyproject.toml").is_file():
            return cand
    pkg_root = Path(__file__).resolve().parents[3]
    if (pkg_root / "config" / "settings.yaml").is_file():
        return pkg_root
    raise ConfigError("Could not find the StratMax project folder (config/settings.yaml). Set STRATMAX_HOME.")


def read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"Missing config file: {path}")
    try:
        data = load_yaml(path) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: not valid YAML ({exc})") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    return data


def _expand(value: str | Path, root: Path) -> Path:
    p = Path(os.path.expandvars(str(value))).expanduser()
    return p if p.is_absolute() else (root / p)


def load_settings(project_root: Path | None = None, overrides: dict[str, Any] | None = None) -> Settings:
    from stratmax.settings.home import installed_home, is_installed, prepare_home

    root = (project_root or find_project_root()).resolve()
    installed = is_installed(root)
    home = installed_home() if installed else root  # D-117: an installed copy keeps the user's things apart
    if installed:
        prepare_home(root, home)
    load_dotenv(home / ".env", override=False)
    raw = read_yaml(home / "config" / "settings.yaml")
    if overrides:
        raw = _deep_merge(raw, overrides)
    raw["project_root"] = root
    raw["home_dir"] = home if installed else None  # a checkout: config/ and mapdata/ live in the project
    raw["installed"] = installed
    # STRATMAX_DATA_DIR lets tests and experiments use a separate data folder without editing settings.yaml.
    # An installed copy keeps its data in the StratMax folder itself.
    raw["data_dir"] = (
        home if installed else _expand(os.environ.get("STRATMAX_DATA_DIR") or raw.get("data_dir", "data"), root)
    )
    inbox = raw.setdefault("inbox", {}) or {}
    raw["inbox"] = inbox
    inbox["paths"] = [_expand(p, root) for p in (inbox.get("paths") or [])]
    try:
        settings = Settings.model_validate(raw)
    except ValidationError as exc:
        lines = [f"  {'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()]
        raise ConfigError(f"{home / 'config' / 'settings.yaml'} has invalid settings:\n" + "\n".join(lines)) from exc
    for s in settings.inbox.default_scopes:
        if s not in SCOPES:
            raise ConfigError(f"settings.yaml inbox.default_scopes: unknown scope {s!r} (allowed: {', '.join(SCOPES)})")
    if settings.inbox.default_match_type not in MATCH_TYPES:
        raise ConfigError(f"settings.yaml inbox.default_match_type: unknown type {settings.inbox.default_match_type!r}")
    return settings


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out
