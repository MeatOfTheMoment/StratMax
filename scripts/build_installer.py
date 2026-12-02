"""Build the StratMax installer (Phase 12c, D-117): stage the program files, then run Inno Setup's compiler.

Usage: uv run python scripts/build_installer.py [--iscc PATH] [--uv PATH] [--stage-only]

The stage holds only what an installed copy needs: the package source, config/ and mapdata/ (shipped defaults the
user's StratMax folder is filled from), pyproject.toml and uv.lock (the exact package versions), uv.exe and uvw.exe,
the install step (installer/prepare.cmd), README and LICENSE, and installed.json (the marker that makes StratMax keep
the user's things in their StratMax folder). Never: data/, .env, demos, notes, tests, docs.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "build" / "installer" / "stage"
FILES = ("pyproject.toml", "uv.lock", ".python-version", "README.md", "LICENSE")
TREES = ("src", "config", "mapdata")
SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "_probe")


def find(name: str, given: str | None, candidates: list[Path]) -> Path:
    if given:
        return Path(given)
    hit = shutil.which(name)
    if hit:
        return Path(hit)
    for c in candidates:
        if c.is_file():
            return c
    sys.exit(f"{name} not found; pass its path")


def stage(uv: Path, version: str) -> Path:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    for t in TREES:
        shutil.copytree(ROOT / t, STAGE / t, ignore=SKIP)
    for f in FILES:
        if (ROOT / f).is_file():
            shutil.copy2(ROOT / f, STAGE / f)
    if not (STAGE / "LICENSE").exists():
        (STAGE / "LICENSE").write_text("MIT License (see the project's repository)\n", encoding="utf-8")
    shutil.copy2(ROOT / "installer" / "prepare.cmd", STAGE / "prepare.cmd")
    shutil.copy2(uv, STAGE / "uv.exe")
    uvw = uv.with_name("uvw.exe")
    if uvw.is_file():
        shutil.copy2(uvw, STAGE / "uvw.exe")
    (STAGE / "installed.json").write_text(
        json.dumps({"version": version, "built": datetime.now(UTC).isoformat(timespec="seconds")}), encoding="utf-8"
    )
    for bad in ("data", ".env"):  # never ship the owner's data or secrets
        assert not (STAGE / bad).exists(), bad
    return STAGE


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iscc")
    ap.add_argument("--uv")
    ap.add_argument("--stage-only", action="store_true")
    args = ap.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    local = Path.home() / "AppData" / "Local"
    uv = find("uv", args.uv, sorted((local / "Microsoft" / "WinGet" / "Packages").glob("astral-sh.uv_*/uv.exe")))
    st = stage(uv, version)
    print(f"staged {sum(1 for _ in st.rglob('*'))} files in {st}")
    if args.stage_only:
        return
    iscc = find(
        "ISCC",
        args.iscc,
        [local / "Programs" / "Inno Setup 6" / "ISCC.exe", Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")],
    )
    subprocess.run(
        [str(iscc), f"/DAppVersion={version}", f"/DStage={st}", str(ROOT / "installer" / "stratmax.iss")], check=True
    )
    print(f"built {ROOT / 'build' / 'installer' / f'StratMax-Setup-{version}.exe'}")


if __name__ == "__main__":
    main()
