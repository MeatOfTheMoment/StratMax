"""Small, safe edits to config/settings.yaml from the CLI/menu (D-068).

Only the `inbox.paths` list and `inbox.default_match_type` are edited, as text, so every comment in the file stays.
The new file is checked by loading it before it replaces the old one (written atomically);
a file that doesn't load is never saved.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from stratmax.settings.loader import ConfigError, load_settings

_TOP = re.compile(r"^\S")  # a top-level key starts at column 0
_PATHS = re.compile(r"^(\s+)paths:\s*(#.*)?$")
_ITEM = re.compile(r"^\s+-\s")


def _quote(path: str) -> str:
    return "'" + path.replace("'", "''") + "'"  # YAML single quotes: backslashes and spaces stay as they are


def replace_inbox_paths(text: str, paths: list[str]) -> str:
    """settings.yaml text with the `inbox.paths` list replaced by `paths` (comments kept)."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, ln in enumerate(lines) if ln.rstrip() == "inbox:"), None)
    if start is None:
        raise ConfigError("config/settings.yaml has no 'inbox:' section")
    end = next((i for i in range(start + 1, len(lines)) if _TOP.match(lines[i])), len(lines))
    at = next((i for i in range(start + 1, end) if _PATHS.match(lines[i].rstrip("\r\n"))), None)
    if at is None:
        raise ConfigError("config/settings.yaml has no 'paths:' under 'inbox:'")
    indent = _PATHS.match(lines[at].rstrip("\r\n")).group(1)
    stop = at + 1
    while stop < end and _ITEM.match(lines[stop]):
        stop += 1
    nl = "\r\n" if lines[at].endswith("\r\n") else "\n"
    head = f"{indent}paths:{' []' if not paths else ''}{nl}"
    items = [f"{indent}  - {_quote(p)}{nl}" for p in paths]
    return "".join([*lines[:at], head, *items, *lines[stop:]])


def replace_inbox_value(text: str, key: str, value: str) -> str:
    """settings.yaml text with the scalar `inbox.<key>` set to `value` (its comments and the rest kept)."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, ln in enumerate(lines) if ln.rstrip() == "inbox:"), None)
    if start is None:
        raise ConfigError("config/settings.yaml has no 'inbox:' section")
    end = next((i for i in range(start + 1, len(lines)) if _TOP.match(lines[i])), len(lines))
    pat = re.compile(rf"^(\s+){re.escape(key)}:[^#\r\n]*?(\s+#.*)?(\r?\n)?$")
    for i in range(start + 1, end):
        m = pat.match(lines[i])
        if m:
            lines[i] = f"{m.group(1)}{key}: {value}{m.group(2) or ''}{m.group(3) or ''}"
            return "".join(lines)
    raise ConfigError(f"config/settings.yaml has no '{key}:' under 'inbox:'")


def _settings_file(project_root: Path) -> Path:
    from stratmax.settings.home import installed_home, is_installed

    home = installed_home() if is_installed(project_root) else project_root
    return home / "config" / "settings.yaml"


def save_inbox_paths(project_root: Path, paths: list[str]) -> None:
    """Write the new inbox folders into config/settings.yaml after checking that the result loads."""
    cfg = _settings_file(project_root)
    _save(project_root, cfg, replace_inbox_paths(cfg.read_text(encoding="utf-8"), paths))


def save_inbox_default_match_type(project_root: Path, match_type: str) -> None:
    """Write the match type for new inbox downloads into config/settings.yaml after checking that it loads."""
    cfg = _settings_file(project_root)
    _save(project_root, cfg, replace_inbox_value(cfg.read_text(encoding="utf-8"), "default_match_type", match_type))


def _save(project_root: Path, cfg: Path, new: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".yaml", dir=cfg.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(new)
        _check(project_root, Path(tmp))
        os.replace(tmp, cfg)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _check(project_root: Path, candidate: Path) -> None:
    import yaml

    raw = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
    inbox = raw.get("inbox") or {}
    paths = inbox.get("paths")
    if paths is not None and not isinstance(paths, list):
        raise ConfigError("the new inbox.paths is not a list")
    over: dict = {"paths": paths or []}
    if "default_match_type" in inbox:
        over["default_match_type"] = inbox["default_match_type"]
    load_settings(project_root, overrides={"inbox": over})


__all__ = ["replace_inbox_paths", "replace_inbox_value", "save_inbox_default_match_type", "save_inbox_paths"]
