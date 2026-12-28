"""Test PowerShell's workspace guard with private fixtures, no Java or live process query."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "src/minechip/lab/run.ps1"
PWSH = shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not PWSH, reason="requires local PowerShell 7")

PRELUDE = r"""
$ErrorActionPreference = 'Stop'
$errors = $null
$tokens = $null
$tree = [Management.Automation.Language.Parser]::ParseFile($env:LAB_SCRIPT, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors -join ' ') }
$functions = $tree.FindAll({
    param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -like '*-MineChip*Lab*'
}, $true)
if ($functions.Count -ne 3) { throw 'missing launch guard' }
$definitions = ($functions | ForEach-Object { $_.Extent.Text }) -join [Environment]::NewLine
. ([scriptblock]::Create($definitions))
$homeDir = $env:LAB_HOME
$lab = Join-Path $homeDir 'build/lab'
$take = Join-Path $lab 'snake_abc'
$global:clients = @()
function Get-CimInstance {
    param($ClassName, $Filter, $Property)
    if ($ClassName -ne 'Win32_Process' -or $Filter -ne "Name='javaw.exe'") { throw 'unexpected process query' }
    $global:clients
}
function New-Client([string]$Line, [int]$Number = 4512, [string]$Image = 'javaw.exe') {
    [pscustomobject]@{Name=$Image; ProcessId=$Number; CommandLine=$Line}
}
function Start-Process { throw 'unexpected Start-Process' }
function Invoke-BlockedPython { throw 'unexpected runtime preparation' }
function Check($ok, $reason) { if (-not $ok) { throw $reason } }
"""


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "工程 A [01]"
    take = folder / "build/lab/snake_abc"
    take.mkdir(parents=True)
    (take / "pid.txt").write_text("4512\n", encoding="ascii")
    return folder


def run_fixture(home, script):
    encoded = base64.b64encode((PRELUDE + script).encode("utf-16le")).decode("ascii")
    proc = subprocess.run(
        [PWSH, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        env={**os.environ, "LAB_SCRIPT": str(SCRIPT), "LAB_HOME": str(home)},
        cwd=home,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=40,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-3000:]
    assert proc.stdout.strip() == "PASS"


def test_exact_directory_and_live_process_identity(home):
    run_fixture(
        home,
        r"""
$line = '"javaw.exe" -cp "libraries with spaces.jar" --gameDir "' + $take + '" --assetsDir "elsewhere"'
$global:clients = @(New-Client $line)
Check ((Get-MineChipLiveLab $lab) -ceq 'snake_abc') 'expected a matching live take'
$other = Join-Path $homeDir 'other/build/lab/snake_abc'
$global:clients = @(
    (New-Client $line 4513),
    (New-Client $line 4512 'java.exe'),
    (New-Client $line 4512 'explorer.exe'),
    (New-Client ''),
    (New-Client ('javaw --gameDir "' + $other + '"')),
    (New-Client ('javaw --gameDir "' + $take + '-more"')),
    (New-Client ('javaw --gameDir "' + $take + '/child"')),
    (New-Client ('javaw --gameDir "' + $homeDir + '/build/lab2/snake_abc"')),
    (New-Client ('javaw --assetsDir "' + $take + '"')),
    (New-Client ('javaw --gameDirExtra "' + $take + '"')),
    (New-Client ('javaw "-Dtext=--gameDir ' + $take + '"')),
    (New-Client ('javaw --gameDir "' + $take + '" --gameDir "' + $other + '"'))
)
Check (-not (Get-MineChipLiveLab $lab)) 'unrelated process or recycled PID'
$whole = if ($IsWindows) {'C:\LabRoot\minechip\build\lab\board1'} else {'/mnt/lab/board1'}
Check ((Get-MineChipLabGameDirectory ('javaw --gameDir ' + $whole + ' --x 7')) -eq $whole) 'unquoted take'
Check (-not (Get-MineChipLabGameDirectory 'javaw -Dtext="keep --gameDir /foo hidden"')) 'embedded flag'
Check (-not (Get-MineChipLabGameDirectory 'javaw --gameDir')) 'missing path'
Check (-not (Get-MineChipLabGameDirectory 'javaw --gameDir local/subdir')) 'relative path'
$global:clients = @(New-Client $line)
foreach ($wrong in @('0', '4512x', '4512 4513', '999', ('1' * 128))) {
    Set-Content -LiteralPath (Join-Path $take 'pid.txt') -Value $wrong -Encoding ascii
    Check (-not (Get-MineChipLiveLab $lab)) 'bad stale PID'
}
'PASS'
""",
    )


def test_concurrent_checks_are_serialized_per_workspace(home):
    run_fixture(
        home,
        r"""
$primary = Enter-MineChipLabLaunch $lab
$worker = [PowerShell]::Create()
try {
    $other = Join-Path $homeDir 'other/build/lab'
    $code = $definitions + [Environment]::NewLine + @'
function Get-CimInstance { return }
try {
    $held = Enter-MineChipLabLaunch $args[0]
    $held.ReleaseMutex()
    $held.Dispose()
    'unexpected success'
} catch { $_.Exception.Message }
$independent = Enter-MineChipLabLaunch $args[1]
$independent.ReleaseMutex()
$independent.Dispose()
'other workspace ok'
'@
    $result = $worker.AddScript($code).AddArgument($lab).AddArgument($other).Invoke()
    Check ($worker.Streams.Error.Count -eq 0) ('worker error ' + ($worker.Streams.Error -join ' '))
    Check ($result.Count -eq 2 -and $result[0].Contains('正在启动') -and $result[1] -eq 'other workspace ok') ('launch race ' + ($result -join ';'))
} finally {
    $primary.ReleaseMutex()
    $primary.Dispose()
    $worker.Dispose()
}
$released = Enter-MineChipLabLaunch $lab
$released.ReleaseMutex()
$released.Dispose()
'PASS'
""",
    )


def test_interactive_and_trial_launchers_reject_before_java_or_new_take(home):
    board = home / "board"
    board.mkdir()
    (board / "test.txt").write_text("clock 1 2 3\n", encoding="ascii")
    (board / "lab.json").write_text('{"lowImpact": true}', encoding="ascii")
    for mode in ("interactive", "test"):
        config = dict(
            format="minechip/snake-console-1",
            check=mode == "test",
            rate=600,
            period=1796,
            wait=2464,
            segments=[[2, 0]],
            edges=2,
        )
        (home / f"{mode}.json").write_text(json.dumps(config), encoding="ascii")
    run_fixture(
        home,
        r"""
$global:clients = @(New-Client ('javaw.exe --gameDir "' + $take + '" --quickPlaySingleplayer chip'))
foreach ($mode in 'interactive', 'test', 'lab') {
    $opts = @{
        Workspace=$homeDir
        Build=(Join-Path $homeDir 'board')
        Take=('second_' + $mode)
        PythonExe='Invoke-BlockedPython'
    }
    if ($mode -ne 'lab') {
        $opts.Reload = $take
        $opts.Play = Join-Path $homeDir ($mode + '.json')
    }
    if ($mode -ne 'interactive') { $opts.WaitForExit = $true }
    $denied = ''
    try { & $env:LAB_SCRIPT @opts }
    catch { $denied = $_.Exception.Message }
    Check ($denied.Contains('请先退出') -and $denied.Contains('snake_abc')) ($mode + ' failed: ' + $denied)
    Check (-not (Test-Path -LiteralPath (Join-Path $lab $opts.Take))) 'created an unwanted take'
}
$global:clients = @()
$allowed = Enter-MineChipLabLaunch $lab
$allowed.ReleaseMutex()
$allowed.Dispose()
'PASS'
""",
    )
    assert (home / "build/lab/snake_abc/pid.txt").read_text().strip() == "4512"
    assert not (home / "build/runtime").exists()
