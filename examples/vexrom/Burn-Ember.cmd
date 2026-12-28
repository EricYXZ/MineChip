@echo off
setlocal EnableExtensions DisableDelayedExpansion
title MineChip - Flash an Ember Well program
set "SOURCE=%~f1"
if not defined SOURCE set "SOURCE=%~dp0paired.S"
if not exist "%SOURCE%" (
  echo Cannot find the firmware file.
  goto fail
)
cd /d "%~dp0..\.." || exit /b 1
set "MINECHIP_WORKSPACE=%CD%"
set "PYTHONPATH=%CD%\src"
set "PYTHONUTF8=1"
set "OPENBLAS_NUM_THREADS=1"
set "OMP_NUM_THREADS=1"
set "BOARD=build\ember\flash8"
if not exist "%BOARD%\signoff.json" (
  echo First build the programmable CPU from the MineChip repository root.
  echo uv run python -m examples.vexrom.flash_chip --out build/ember/flash8
  goto fail
)
set "PYTHON=.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
:choose
set "OUT=build\ember\burn-%RANDOM%-%RANDOM%"
if exist "%OUT%" goto choose
echo Source: "%SOURCE%"
echo Reading the existing board and writing a new Litematica projection and NBT.
"%PYTHON%" -m minechip flash "%BOARD%" "%SOURCE%" --out "%OUT%"
if errorlevel 1 goto fail
echo.
echo Files: "%CD%\%OUT%\exports"
echo Optional world ZIP, after the master board has passed the game test:
echo uv run minechip flash "%BOARD%" --out "%OUT%" --world
echo No Minecraft save was installed or changed.
if /i not "%~2"=="--quiet" pause
exit /b 0
:fail
if /i not "%~2"=="--quiet" pause
exit /b 1
