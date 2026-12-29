@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
title MineChip
set "MINECHIP_WORKSPACE=%CD%"
set "PYTHONPATH=%CD%\src;%CD%"
set "PYTHONUTF8=1"
if /i "%~1"=="flash" goto cli
if /i "%~1"=="export" goto cli
if /i "%~1"=="snake" goto cli
if /i "%~1"=="hex" goto cli
if exist ".venv\Scripts\python.exe" if exist "src\minechip\desktop.py" goto current
set "APP=dist\MineChip\MineChip.exe"
if exist "%APP%" goto launch
set "APP=desktop\MineChip.Desktop\bin\Release\net8.0-windows\win-x64\MineChip.exe"
if exist "%APP%" goto launch
set "APP=desktop\MineChip.Desktop\bin\Release\net8.0-windows\MineChip.exe"
if exist "%APP%" goto launch
where dotnet >nul 2>&1
if errorlevel 1 (
  echo Use the portable MineChip Windows package or install the .NET 8 SDK.
  goto failed
)
if not exist ".venv\Scripts\python.exe" (
  where uv >nul 2>&1
  if not errorlevel 1 uv sync --locked --no-dev
)
set "DOTNET_CLI_TELEMETRY_OPTOUT=1"
set "DOTNET_PROCESSOR_COUNT=2"
dotnet build desktop\MineChip.Desktop\MineChip.Desktop.csproj -c Release --disable-build-servers -m:1
if errorlevel 1 goto failed
:launch
if not exist "%APP%" goto failed
start "" "%APP%" %*
exit /b 0
:current
".venv\Scripts\python.exe" -m minechip.desktop start %*
if errorlevel 1 goto failed
exit /b 0
:cli
if not exist ".venv\Scripts\python.exe" goto cli_system
".venv\Scripts\python.exe" -m minechip %*
exit /b %ERRORLEVEL%
:cli_system
python -m minechip %*
exit /b %ERRORLEVEL%
:failed
echo See desktop\README.md for the Windows setup.
pause
exit /b 1
