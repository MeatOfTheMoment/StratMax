"""Connect StratMax to Claude Code / Claude Desktop on Windows (docs/SETUP-WINDOWS.md)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path


def find_uv() -> str | None:
    """Absolute path of uv.exe (hosts start servers with a minimal PATH, so the path must be absolute)."""
    found = shutil.which("uv")
    if found:
        return str(Path(found).resolve())
    pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    for cand in sorted(pkgs.glob("astral-sh.uv_*/uv.exe")) if pkgs.is_dir() else []:
        return str(cand)
    cand = Path.home() / ".local" / "bin" / "uv.exe"
    return str(cand) if cand.is_file() else None


def find_claude() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    cand = Path.home() / ".local" / "bin" / "claude.exe"
    return str(cand) if cand.is_file() else None


def launch_command(project_root: Path) -> list[str]:
    uv = find_uv()
    if not uv:
        raise RuntimeError("uv was not found; install it with `winget install astral-sh.uv`")
    return [uv, "run", "--project", str(project_root), "stratmax-mcp"]


def desktop_config_entry(project_root: Path) -> dict:
    cmd = launch_command(project_root)
    return {"mcpServers": {"stratmax": {"command": cmd[0], "args": cmd[1:]}}}


def claude_code_status(name: str = "stratmax") -> str | None:
    claude = find_claude()
    if not claude:
        return None
    res = subprocess.run(
        [claude, "mcp", "get", name], capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace"
    )
    return res.stdout if res.returncode == 0 else ""


def connect_claude_code(project_root: Path, scope: str = "user", name: str = "stratmax") -> tuple[bool, str]:
    """Register the server with Claude Code (`claude mcp add`). Returns (ok, message)."""
    claude = find_claude()
    if not claude:
        return False, "Claude Code (the `claude` command) was not found on this PC."
    if claude_code_status(name):
        return True, f"Claude Code already knows a server called {name!r} (`claude mcp get {name}` shows it)."
    cmd = [claude, "mcp", "add", "--scope", scope, name, "--", *launch_command(project_root)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
    out = (res.stdout + res.stderr).strip()
    if res.returncode != 0:
        return False, f"`claude mcp add` failed: {out[:500]}"
    return True, out or f"Added {name!r} to Claude Code."


def desktop_config_text(project_root: Path) -> str:
    return json.dumps(desktop_config_entry(project_root), indent=2)
