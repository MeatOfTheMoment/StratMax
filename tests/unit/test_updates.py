"""Phase 12d: the update check against a fake releases feed (no network)."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from stratmax.services import updates as U
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.settings import load_settings

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = b"MZ fake installer bytes"


def installed_app(tmp_path, monkeypatch, version="0.1.0", repo="someone/stratmax") -> App:
    prog = tmp_path / "prog"
    shutil.copytree(ROOT / "config", prog / "config", ignore=shutil.ignore_patterns("__pycache__"))
    (prog / "mapdata").mkdir()
    (prog / "pyproject.toml").write_text("[project]\nname='stratmax'\n", encoding="utf-8")
    (prog / "installed.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(tmp_path / "home"))
    s = load_settings(prog, overrides={"updates": {"repo": repo}})
    return App(s)


def feed(tag="v0.2.0", sha=None, with_sha=True):
    sha = sha or hashlib.sha256(INSTALLER).hexdigest()
    name = f"StratMax-Setup-{tag.lstrip('v')}.exe"
    assets = [{"name": name, "browser_download_url": f"https://github.com/x/releases/download/{tag}/{name}"}]
    if with_sha:
        assets.append({"name": name + ".sha256", "browser_download_url": f"https://github.com/x/{name}.sha256"})
    release = {
        "tag_name": tag,
        "name": f"StratMax {tag}",
        "body": "New: things",
        "html_url": "https://github.com/x",
        "assets": assets,
    }
    calls = []

    def fetch(url, timeout=15):
        calls.append(url)
        if url.endswith("/latest"):
            return json.dumps(release).encode()
        if url.endswith(".sha256"):
            return f"{sha}  {name}\n".encode()
        return INSTALLER

    return fetch, calls


def test_newer_same_and_older(tmp_path, monkeypatch):
    app = installed_app(tmp_path, monkeypatch)
    fetch, calls = feed("v0.2.0")
    st = U.status(app, fetch=fetch)
    assert st["newer"] and st["can_install"] and st["latest"] == "0.2.0" and st["current"] == "0.1.0"
    U.status(app, fetch=fetch)
    assert sum(u.endswith("/latest") for u in calls) == 1  # checked once a day, not on every page
    assert not U.status(app, force=True, fetch=feed("v0.1.0")[0])["newer"]
    assert not U.status(app, force=True, fetch=feed("v0.0.9")[0])["newer"]


def test_install_checks_the_checksum(tmp_path, monkeypatch):
    app = installed_app(tmp_path, monkeypatch)
    started = []
    fetch, _ = feed("v0.2.0")
    U.status(app, fetch=fetch)
    res = U.install(app, fetch=fetch, start=started.append)
    assert res["version"] == "0.2.0" and started and started[0].read_bytes() == INSTALLER
    bad, _ = feed("v0.3.0", sha="0" * 64)
    U.status(app, force=True, fetch=bad)
    with pytest.raises(AnalysisError, match="does not match"):
        U.install(app, fetch=bad, start=started.append)
    assert len(started) == 1  # nothing started for the bad download
    nosha, _ = feed("v0.4.0", with_sha=False)
    assert not U.status(app, force=True, fetch=nosha)["can_install"]


def test_checkouts_and_switched_off_copies_never_go_online(tmp_path, monkeypatch, settings):
    def boom(url, timeout=15):
        raise AssertionError("no network")

    assert U.status(App(settings), fetch=boom)["checking"] is False  # a source checkout
    assert U.status(installed_app(tmp_path, monkeypatch, repo=""), fetch=boom)["checking"] is False
    with pytest.raises(AnalysisError):
        U._get("http://example.com/x")  # only https to GitHub
