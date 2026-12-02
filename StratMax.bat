@echo off
rem Double-click to open StratMax in its own window. The window stays open until you choose "q" (Quit).
title StratMax
cd /d "%~dp0"

set "UV=uv"
where uv >nul 2>nul
if errorlevel 1 (
  for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\astral-sh.uv_*") do set "UV=%%D\uv.exe"
)

"%UV%" run --project "%~dp0." stratmax %*
if errorlevel 1 (
  echo.
  echo StratMax stopped with an error. The details are above and in data\logs\stratmax.log.
)
echo.
pause
