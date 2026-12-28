@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title MineChip
set "MINECHIP_WORKSPACE=%CD%"
set "PYTHONPATH=%CD%\src"
set "PYTHONUTF8=1"
if exist ".venv\Scripts\python.exe" goto ready
where uv >nul 2>&1
if errorlevel 1 goto system
uv sync --locked
if errorlevel 1 goto failed
:ready
set "PYTHON=.venv\Scripts\python.exe"
goto launch
:system
set "PYTHON=python"
"%PYTHON%" -c "import pyslang, nbtlib, z3, pysat, xxhash, lz4" >nul 2>&1
if errorlevel 1 (
  echo Install uv or run python -m pip install -r requirements.txt first.
  goto failed
)
:launch
if not exist "build\memory-pdk\library.json" goto generate
if not exist "build\pdk\cells\manifest.json" goto generate
goto studio
:generate
echo Building local cell and memory views...
"%PYTHON%" -m minechip pdk
if errorlevel 1 (
  echo Some library views are unavailable. Check Yosys and your C++17 compiler.
  echo Run python -m minechip pdk again after setup.
)
:studio
"%PYTHON%" -m minechip studio %*
if errorlevel 1 goto failed
exit /b 0
:failed
pause
exit /b 1
