@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
title MineChip - Ember Well 8x16
set "MINECHIP_WORKSPACE=%CD%"
set "PYTHONPATH=%CD%\src"
set "PYTHONUTF8=1"
set "OPENBLAS_NUM_THREADS=1"
set "OMP_NUM_THREADS=1"
set "PYTHON=.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"

set "BOARD=build\ember\well8"
set "CHIP=serv_well8"
if exist "build\ember\well8-quiet\serv_well8.zip" set "BOARD=build\ember\well8-quiet"
if /i "%~1"=="--serv" (
  shift
  goto launch
)
if /i "%~1"=="--vex" (
  shift
  goto vex
)
if /i "%~1"=="--rom" (
  shift
  goto rom
)
if /i "%~1"=="--flash" (
  shift
  goto flash
)
if exist "build\ember\flash8\vex_flash8.zip" goto flash
if exist "build\ember\rom8\vex_rom8.zip" goto rom
if not exist "build\ember\vex8\vex_well8.zip" goto launch
:vex
set "BOARD=build\ember\vex8"
set "CHIP=vex_well8"
goto launch
:rom
set "BOARD=build\ember\rom8"
set "CHIP=vex_rom8"
goto launch
:flash
set "BOARD=build\ember\flash8"
set "CHIP=vex_flash8"

:launch
if not exist "%BOARD%\%CHIP%.zip" (
  echo No verified world found. See docs\ember-well.md for the build steps.
  goto failed
)
echo Launching an isolated 8x16 %CHIP% board. Installed saves stay untouched.
echo In the game press T and enter /well edit or /well play FC F3.
echo To reduce the speed enter /well rate 200. Use /well pause to stop.
if /i "%~1"=="--check" (
  "%PYTHON%" -m minechip play "%BOARD%" --check
  exit /b
)
if /i "%~1"=="--check-loop" (
  "%PYTHON%" -m minechip play "%BOARD%" --check-loop
  exit /b
)
"%PYTHON%" -m minechip play "%BOARD%"
if errorlevel 1 goto failed
exit /b 0
:failed
pause
exit /b 1
