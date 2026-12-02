@echo off
rem StratMax installer step (Phase 12c, D-117): prepare Python 3.14 and the locked packages next to the program,
rem then fetch the map files once. Everything uv downloads stays inside the program folder, so the uninstaller can
rem remove it. A log is written to prepare.log.
setlocal
set "APPDIR=%~dp0"
set "UV_PYTHON_INSTALL_DIR=%APPDIR%python"
set "UV_CACHE_DIR=%APPDIR%cache"
set "UV_PROJECT_ENVIRONMENT=%APPDIR%.venv"
set "UV_PYTHON_PREFERENCE=only-managed"
cd /d "%APPDIR%"
echo [%date% %time%] preparing StratMax in %APPDIR% > "%APPDIR%prepare.log"
"%APPDIR%uv.exe" sync --frozen --no-dev --python 3.14 >> "%APPDIR%prepare.log" 2>&1
if errorlevel 1 (
  echo Preparing Python and the packages failed; see %APPDIR%prepare.log >> "%APPDIR%prepare.log"
  exit /b 1
)
"%APPDIR%.venv\Scripts\python.exe" -m stratmax map-files >> "%APPDIR%prepare.log" 2>&1
exit /b 0
