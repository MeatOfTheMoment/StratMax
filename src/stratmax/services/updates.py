"""Updates for installed copies (Phase 12d, D-118): is a newer StratMax on the public GitHub releases page?

Only an installed copy checks (a source checkout updates with git). The check reads the public Releases API of the
repository named in `config/settings.yaml` (`updates.repo`), at most once a day, with a plain client name and nothing
about the user. When a newer release exists the app shows a banner; "Update" downloads that release's installer
only from GitHub, checks it against the SHA-256 published with it, and starts it after the user confirmed in the page.
Nothing updates on its own.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.storage import catalog

log = logging.getLogger("stratmax.updates")
API = "https://api.github.com/repos/{repo}/releases/latest"
DAY_S = 24 * 3600
ALLOWED_HOSTS = (
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)
USER_AGENT = "StratMax-update-check"
INSTALLER = re.compile(r"^StratMax-Setup-(\d+\.\d+\.\d+)\.exe$")


def current_version(app: App) -> str:
    marker = app.settings.project_root / "installed.json"
    try:
        return str(json.loads(marker.read_text(encoding="utf-8"))["version"])
    except OSError, ValueError, KeyError:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version("stratmax")
        except PackageNotFoundError:
            return "0.0.0"


def _parse(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", v)
    return tuple(int(n) for n in nums[:3]) if nums else (0,)


def _get(url: str, timeout: float = 15) -> bytes:
    if urlparse(url).scheme != "https" or urlparse(url).hostname not in ALLOWED_HOSTS:
        raise AnalysisError(f"refusing to download from {urlparse(url).hostname}")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    catalog.release_shared()  # don't hold the database file while waiting on GitHub (D-147)
    req = urllib.request.Request(url, headers=headers)  # noqa: S310 (https to GitHub only, checked above)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        if urlparse(r.geturl()).hostname not in ALLOWED_HOSTS:
            raise AnalysisError("the download was redirected away from GitHub")
        return r.read()


def _cache(app: App) -> Path:
    return app.layout.root / "cache" / "update.json"


def status(app: App, force: bool = False, fetch=None) -> dict[str, Any]:
    """The newest release and whether it is newer than this copy (checked at most once a day)."""
    s = app.settings.updates
    cur = current_version(app)
    out: dict[str, Any] = {"current": cur, "installed": app.settings.installed, "repo": s.repo or None}
    if not app.settings.installed:
        return {**out, "checking": False, "why": "a source checkout updates with git"}
    if not s.check or not s.repo:
        return {**out, "checking": False, "why": "update checks are off (config/settings.yaml, updates:)"}
    path = _cache(app)
    cached = None
    with contextlib.suppress(OSError, ValueError):
        cached = json.loads(path.read_text(encoding="utf-8"))
    if force or not cached or time.time() - cached.get("checked_at", 0) > DAY_S or cached.get("repo") != s.repo:
        try:
            body = (fetch or _get)(API.format(repo=s.repo))
            rel = json.loads(body)
            assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets") or []}
            inst = next((n for n in assets if INSTALLER.match(n)), None)
            cached = {
                "checked_at": time.time(),
                "repo": s.repo,
                "latest": str(rel.get("tag_name") or "").lstrip("v"),
                "name": rel.get("name"),
                "notes": (rel.get("body") or "")[:5000],
                "page": rel.get("html_url"),
                "installer": assets.get(inst) if inst else None,
                "installer_name": inst,
                "sha256": assets.get(f"{inst}.sha256") if inst else None,
            }
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cached), encoding="utf-8")
        except Exception as exc:  # offline, rate-limited, no release yet: say so, try again tomorrow
            log.info("update check failed: %s", exc)
            return {**out, "checking": True, "error": "could not reach GitHub right now"}
    newer = bool(cached.get("latest")) and _parse(cached["latest"]) > _parse(cur)
    return {
        **out,
        "checking": True,
        **{k: cached.get(k) for k in ("latest", "name", "notes", "page")},
        "newer": newer,
        "can_install": newer and bool(cached.get("installer") and cached.get("sha256")),
    }


def install(app: App, fetch=None, start=None) -> dict[str, Any]:
    """Download the newer installer, check its SHA-256 and start it (the page asked the user first)."""
    st = status(app)
    if not st.get("newer"):
        raise AnalysisError("no newer version to install")
    cached = json.loads(_cache(app).read_text(encoding="utf-8"))
    if not (cached.get("installer") and cached.get("sha256")):
        raise AnalysisError("the release has no installer with a checksum; download it from the releases page")
    get = fetch or _get
    want = get(cached["sha256"]).decode("ascii", "replace").split()[0].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise AnalysisError("the release's checksum file is not a SHA-256")
    data = get(cached["installer"], timeout=300)
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise AnalysisError("the downloaded installer does not match its checksum; nothing was installed")
    folder = app.layout.root / "cache" / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / cached["installer_name"]
    exe.write_bytes(data)
    (start or _start)(exe)
    log.info("update to %s started", cached["latest"])
    return {
        "started": str(exe),
        "version": cached["latest"],
        "note": "the installer closes StratMax, updates it and keeps your StratMax folder as it is",
    }


def _start(exe: Path) -> None:
    subprocess.Popen([str(exe)], close_fds=True)  # our own installer, checked against its SHA-256


__all__ = ["current_version", "install", "status"]
