@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0..\.." || exit /b 1
set "MINECHIP_WORKSPACE=%CD%"
set "PYTHONPATH=%CD%\src;%CD%"
set "PYTHONUTF8=1"
set "MINECHIP_DESKTOP=1"
set "BOARD=build\snake\release"
if not exist "%BOARD%\vex_snake.zip" set "BOARD=dist\MineChip\samples\snake"
if not exist "%BOARD%\vex_snake.zip" (
    echo No qualified Snake world. See examples\snake\README.md.
    echo Open MineChip.cmd to play the native RTL simulation.
    goto failed
)
set "ENGINE=dist\MineChip\runtime\python\python.exe"
if not exist "%ENGINE%" set "ENGINE=.venv\Scripts\python.exe"
if not exist "%ENGINE%" (
    echo Please build the desktop application or run uv sync --locked.
    goto failed
)
"%ENGINE%" -B -X utf8 -u -P -m minechip snake "%BOARD%" --rate 600 %*
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
