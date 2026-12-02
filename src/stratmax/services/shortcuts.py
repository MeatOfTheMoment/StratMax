"""Windows shortcuts that start StratMax as an app in one click (Phase 12a, D-108).

The shortcut runs `uvw.exe` (uv's windowless twin, so no console window opens) with
`run --project <StratMax folder> stratmax app`. Shortcuts are written by Windows' own WScript.Shell through PowerShell;
the paths are passed as environment variables, never pasted into the script, so spaces and quotes in them are safe.
The installer (Phase 12c) will make the same shortcut for installed copies.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from stratmax.services.analysis import AnalysisError

PS_SCRIPT = r"""
$ws = New-Object -ComObject WScript.Shell
$folders = @([Environment]::GetFolderPath('Programs'))
if ($env:SM_DESKTOP -eq '1') { $folders += [Environment]::GetFolderPath('Desktop') }
foreach ($f in $folders) {
  $path = Join-Path $f 'StratMax.lnk'
  $lnk = $ws.CreateShortcut($path)
  $lnk.TargetPath = $env:SM_TARGET
  $lnk.Arguments = $env:SM_ARGS
  $lnk.WorkingDirectory = $env:SM_DIR
  $lnk.Description = 'StratMax: CS2 demo analysis (opens in your browser)'
  if ($env:SM_ICON) { $lnk.IconLocation = $env:SM_ICON }
  $lnk.Save()
  Write-Output $path
}
"""


def find_uvw() -> Path:
    for name in ("uvw", "uvw.exe"):
        hit = shutil.which(name)
        if hit:
            return Path(hit)
    uv = shutil.which("uv")
    if uv and (Path(uv).parent / "uvw.exe").exists():
        return Path(uv).parent / "uvw.exe"
    packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    for hit in sorted(packages.glob("astral-sh.uv_*/uvw.exe")) if packages.is_dir() else []:
        return hit
    raise AnalysisError("uvw.exe (part of uv) was not found; install or update uv (winget install astral-sh.uv)")


def make_shortcuts(project_root: Path, desktop: bool = True) -> list[str]:
    if os.name != "nt":
        raise AnalysisError("shortcuts are made on Windows only")
    uvw = find_uvw()
    icon = project_root / "src" / "stratmax" / "review" / "static" / "stratmax.ico"
    env = {
        **os.environ,
        "SM_TARGET": str(uvw),
        "SM_ARGS": f'run --project "{project_root}" stratmax app',
        "SM_DIR": str(project_root),
        "SM_DESKTOP": "1" if desktop else "0",
        "SM_ICON": str(icon) if icon.exists() else "",
    }
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0"
    res = subprocess.run(  # fixed program and script; the values come through the environment
        [
            str(shell / "powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            PS_SCRIPT,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if res.returncode != 0:
        raise AnalysisError(f"Windows refused to make the shortcut: {res.stderr.strip()[:300]}")
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


__all__ = ["find_uvw", "make_shortcuts"]
