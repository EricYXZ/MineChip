param([string]$Take='demo01',[string]$Build='build',[switch]$Gallery,[switch]$WaitForExit,[string]$Reload='',[switch]$BuildOnly,[string]$Shots='',[switch]$Osc,[string]$PythonExe='python',[string]$Workspace='',[string]$Play='',[switch]$Assemble)
$ErrorActionPreference='Stop'
$source = (Resolve-Path -LiteralPath "$PSScriptRoot/../..").Path
$checkout = Split-Path -Parent $source
if (-not $Workspace) {
    if ($env:MINECHIP_WORKSPACE) {
        $Workspace = $env:MINECHIP_WORKSPACE
    } elseif (Test-Path -LiteralPath "$checkout/pyproject.toml") {
        $Workspace = $checkout
    } else {
        $Workspace = $PWD.Path
    }
}
Set-Location -LiteralPath $Workspace
$env:MINECHIP_WORKSPACE = $PWD.Path
$env:PYTHONPATH = $source
$env:PYTHONSAFEPATH = '1'
$env:PYTHONUTF8 = '1'

function Get-MineChipLabGameDirectory([string]$CommandLine) {
    # Match whole arguments in the form emitted by Start-Process below. A
    # property containing "--gameDir ..." and a directory prefix are not hits.
    $tokens = [regex]::Matches($CommandLine, '\G\s*((?:[^\s"]|"[^"]*")+)(?=\s|\z)')
    $directory = $null
    for ($i = 0; $i -lt $tokens.Count; $i++) {
        if ($tokens[$i].Groups[1].Value -cnotin '--gameDir', '"--gameDir"') { continue }
        $i++
        if ($null -ne $directory -or $i -ge $tokens.Count) { return }
        $value = $tokens[$i].Groups[1].Value
        if ($value -cmatch '^"([^"]+)"$') { $value = $Matches[1] }
        if ($value.Contains('"') -or -not [IO.Path]::IsPathFullyQualified($value)) { return }
        try {
            $directory = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath($value))
        } catch [ArgumentException] { return }
    }
    return $directory
}

function Get-MineChipLiveLab([string]$LabRoot) {
    if (-not (Test-Path -LiteralPath $LabRoot -PathType Container)) { return }
    # Query only javaw. With many historic takes this avoids scanning every
    # old pid.txt, and a recycled PID cannot identify a different game.
    $clients = Get-CimInstance -ClassName Win32_Process -Filter "Name='javaw.exe'" -Property Name,ProcessId,CommandLine
    foreach ($client in $clients) {
        if ($client.Name -ine 'javaw.exe' -or -not $client.CommandLine) { continue }
        $game = Get-MineChipLabGameDirectory $client.CommandLine
        if (-not $game -or -not [StringComparer]::OrdinalIgnoreCase.Equals(
                [IO.Path]::GetDirectoryName($game), $LabRoot)) { continue }
        $takeName = [IO.Path]::GetFileName($game)
        if ($takeName -cnotmatch '^[a-zA-Z0-9_-]+$') { continue }
        $folder = Get-Item -LiteralPath $game -Force -ErrorAction SilentlyContinue
        if (-not $folder.PSIsContainer -or ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        $record = Get-Item -LiteralPath (Join-Path $game 'pid.txt') -Force -ErrorAction SilentlyContinue
        if (-not $record -or $record.PSIsContainer -or $record.Length -gt 32 -or
            ($record.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        $owner = [IO.File]::ReadAllText($record.FullName).Trim()
        if ($owner -cmatch '^[1-9][0-9]{0,9}$' -and $owner -ceq [string]$client.ProcessId) {
            return $takeName
        }
    }
}

function Enter-MineChipLabLaunch([string]$LabRoot) {
    $root = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath($LabRoot))
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try {
        $hash = $algorithm.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToUpperInvariant()))
    } finally {
        $algorithm.Dispose()
    }
    $lock = [Threading.Mutex]::new($false, 'MineChip.Lab.' + [BitConverter]::ToString($hash))
    $held = $false
    try {
        try { $held = $lock.WaitOne(0) }
        catch [Threading.AbandonedMutexException] { $held = $true }
        if (-not $held) { throw '此工作区的 MineChip 游戏副本正在启动。请先退出该副本，再启动新的实验。' }
        $activeTake = Get-MineChipLiveLab $root
        if ($activeTake) { throw "此工作区已有 MineChip 游戏副本运行（$activeTake）。请先退出该副本，再启动新的实验。" }
        return $lock
    } catch {
        if ($held) { $lock.ReleaseMutex() }
        $lock.Dispose()
        throw
    }
}

if($Take -notmatch '^[A-Za-z0-9_-]+$'){ throw 'Invalid take' }
if($Assemble -and (-not $BuildOnly -or -not $WaitForExit -or $Reload -or $Gallery -or $Shots -or $Osc -or $Play)){
    throw 'Assemble requires a fresh, isolated -BuildOnly -WaitForExit trial'
}
if($BuildOnly -and ($Reload -or $Gallery)){ throw 'BuildOnly requires a fresh lab world' }
if($Shots -and (-not $Reload -or $Gallery -or $BuildOnly)){throw 'Shots requires -Reload and a fresh take, without -Gallery or -BuildOnly'}
if($Osc -and (-not $Reload -or $Gallery -or $BuildOnly -or $Shots)){throw 'Osc requires -Reload and a fresh verification take'}
if($Play -and (-not $Reload -or $Gallery -or $Shots -or $Osc -or $BuildOnly)){
    throw 'Play needs an isolated copy of a qualified world'
}
$hasBuild=$PSBoundParameters.ContainsKey('Build') -or -not $Shots
if(-not $hasBuild){$Build="$PSScriptRoot"}
$Build=(Resolve-Path -LiteralPath $Build).Path
if($Osc -and -not (Test-Path -LiteralPath "$Build\osc.json" -PathType Leaf)){throw 'Missing osc.json in build directory'}
$configFile=Join-Path $Build 'lab.json'
$settings=@{}
if(Test-Path -LiteralPath $configFile) {
    $settings=Get-Content -LiteralPath $configFile -Encoding utf8 -Raw | ConvertFrom-Json -AsHashtable
}
$hasState=$hasBuild -and (Select-String -LiteralPath "$Build\test.txt" -Pattern '^\s*(state|clock)\s+' -Quiet)
$rig=(-not $Gallery -and -not $Shots -and -not $Play) -and ((Test-Path -LiteralPath $configFile) -or $BuildOnly -or $hasState -or $Osc)
$heap=if($rig -and $settings.ContainsKey('heapMB')){[int]$settings['heapMB']}else{2304}
$timeout=if(-not $rig){300}elseif($settings.ContainsKey('timeoutSeconds')){[int]$settings['timeoutSeconds']}else{1800}
$width=1440; $height=900; $renderDistance=6; $fps=20
$processors=6; $simulationDistance=7
$lowImpact=$settings.ContainsKey('lowImpact') -and $settings.lowImpact -eq $true
if($lowImpact){
    $processors=2; $simulationDistance=5; $renderDistance=3; $fps=10
    $width=640; $height=400
}
if($Play){
    $Play=(Resolve-Path -LiteralPath $Play).Path
    $mode=Get-Content -LiteralPath $Play -Encoding utf8 -Raw | ConvertFrom-Json -AsHashtable
    $flashTrial=$mode['format'] -eq 'minechip/flash-run-1'
    $snakeTrial=$mode['format'] -in @('minechip/snake-console-1','minechip/snake-keys-1')
    if($flashTrial -and -not $WaitForExit){throw 'The ROM observer is for isolated tests only'}
    if(-not ($flashTrial -or $snakeTrial) -and $mode['format'] -ne 'minechip/well-console-1'){throw 'Unknown player console configuration'}
    if($mode['check'] -ne [bool]$WaitForExit){throw 'Interactive and test modes cannot be combined'}
    $lowImpact=$true; $processors=2; $simulationDistance=5; $renderDistance=4
    $width=1152; $height=864; $fps=24; $heap=1536; $timeout=1800
    if($mode['check']){
        $width=640; $height=400; $fps=10
        if($snakeTrial -or $flashTrial){
            # Blind physical trials only sample loaded terminals. Keep the
            # server simulation distance and signed world tickets intact.
            $heap=1152; $renderDistance=2; $fps=6
        }
        # Slow caps are intentional. The full-loop test may need over an
        # hour for 666 board periods even when the server never falls behind.
        $rate=[int]$mode['rate']
        if($rate -lt 200 -or $rate -gt 3000){throw 'Invalid console rate'}
        if($snakeTrial){
            $segments=$mode['segments'].Count
            $ticks=(2.0*$mode['wait']+3.0*$mode['period'])*$segments+$mode['edges']*$mode['period']
            $timeout=[int][Math]::Max(1800.0,180.0+[Math]::Ceiling(2.0*$ticks/$rate))
        }elseif($mode['loop'] -or $flashTrial){
            $ticks=20.0*$mode['wait']+(3.0+$mode['edges'])*$mode['period']
            $timeout=[int][Math]::Max(1800.0,180.0+[Math]::Ceiling(2.0*$ticks/$rate))
        }
    }
}
if($Shots){
    $Shots=(Resolve-Path -LiteralPath $Shots).Path
    $views=Get-Content -LiteralPath $Shots -Encoding utf8 -Raw | ConvertFrom-Json -AsHashtable
    if(-not $views['views'] -or $views['views'].Count -lt 1){throw 'Shots requires a non-empty views array'}
    $width=if($views.ContainsKey('width')){[int]$views['width']}else{1920}
    $height=if($views.ContainsKey('height')){[int]$views['height']}else{1200}
    $renderDistance=if($views.ContainsKey('renderDistance')){[int]$views['renderDistance']}else{12}
    $fps=if($lowImpact){15}else{30}
    $heap=if($views.ContainsKey('heapMB')){[int]$views['heapMB']}else{2800}
    $timeout=if($views.ContainsKey('timeoutSeconds')){[int]$views['timeoutSeconds']}else{1800}
    if($width -lt 320 -or $width -gt 8192 -or $height -lt 240 -or $height -gt 8192){throw 'Invalid shot dimensions'}
    if($renderDistance -lt 2 -or $renderDistance -gt 32){throw 'renderDistance must be 2..32'}
}
if($heap -lt 512 -or $heap -gt 65536){throw 'heapMB outside 512..65536'}
if($timeout -lt 5 -or $timeout -gt 86400){throw 'timeoutSeconds outside 5..86400'}
foreach ($parent in @('build', 'build/lab')) {
    if ((Test-Path -LiteralPath $parent) -and ((Get-Item -LiteralPath $parent).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Refusing redirected lab path: $parent"
    }
}
# Serialize the live-process check through publication of the new PID. An
# interactive launcher exits immediately afterwards, so the receipt and exact
# game directory, not the lifetime of this shell, identify the running copy.
$launchLock = Enter-MineChipLabLaunch (Join-Path $PWD.Path 'build/lab')
try {
$runtimeFile = Join-Path $PWD 'build\runtime\runtime.json'
if(-not (Test-Path -LiteralPath $runtimeFile -PathType Leaf)){
    & $PythonExe -m rededa.runtime prepare
    if($LASTEXITCODE -ne 0){throw 'Run python -m minechip doctor and check the local 26.4 installation'}
}
& $PythonExe -c "from rededa import runtime; runtime.load()"
if($LASTEXITCODE -ne 0){throw 'Invalid local runtime. Run python -m minechip prepare'}
$runtime = Get-Content -LiteralPath $runtimeFile -Encoding utf8 -Raw | ConvertFrom-Json
$cp = (Get-Content -LiteralPath $runtime.full_cp -Encoding utf8 -Raw).Trim()
$dir = Join-Path $PWD.Path "build/lab/$Take"
if(Test-Path -LiteralPath $dir){throw 'Choose a fresh take ID'}
New-Item -ItemType Directory -Path "$dir\mods","$dir\saves","$dir\classes" -Force | Out-Null
Copy-Item -LiteralPath $runtime.fabric_api -Destination "$dir\mods"
if($Play){
    # Console trials can observe signed physical taps, but have no access to
    # the harness, expected outputs, placement commands or meter mixins.
    $entry=if($flashTrial){'FlashMonitor'}elseif($snakeTrial){'SnakeConsole'}else{'WellConsole'}
    $sources = @(Join-Path "$PSScriptRoot/java/eda" "$entry.java")
}else{
$sources = @(
    'Probe.java', 'Meter.java', 'LabPlan.java', 'Harness.java', 'Shots.java', 'BoardCamera.java',
    'meter/CountChanges.java', 'meter/CountNeighbors.java'
) | ForEach-Object { Join-Path "$PSScriptRoot/java/eda" $_ }
}
& $runtime.javac "-J-XX:ActiveProcessorCount=$processors" -proc:none -encoding UTF-8 -classpath $cp -d "$dir\classes" @sources
if($LASTEXITCODE -ne 0){throw 'javac failed'}
if($Play){
    Copy-Item -LiteralPath $Play -Destination "$dir\well.json"
    ('{"schemaVersion":1,"id":"minechip_well","version":"1.0.0","environment":"client","entrypoints":{"client":["eda.'+$entry+'"]},"depends":{"minecraft":"26.4","fabric-api":"*"}}') | Set-Content "$dir\classes\fabric.mod.json" -Encoding utf8NoBOM
}else{
'{"schemaVersion":1,"id":"rededa_probe","version":"2.0.0","environment":"client","entrypoints":{"client":["eda.Probe"]},"mixins":["rededa.mixins.json"],"depends":{"minecraft":"26.4","fabric-api":"*"}}' | Set-Content "$dir\classes\fabric.mod.json" -Encoding utf8NoBOM
'{"required":true,"package":"eda.meter","compatibilityLevel":"JAVA_25","mixins":["CountChanges","CountNeighbors"],"injectors":{"defaultRequire":1}}' | Set-Content "$dir\classes\rededa.mixins.json" -Encoding utf8NoBOM
}
& $runtime.jar cf "$dir\mods\probe.jar" -C "$dir\classes" .
if($LASTEXITCODE -ne 0){throw 'jar failed'}
if($hasBuild -and -not $Play){Copy-Item -LiteralPath "$Build\test.txt" -Destination "$dir\test.txt"}
if(-not $Shots -and -not $Play -and -not $Assemble){Copy-Item -LiteralPath "$Build\place.mcfunction" -Destination "$dir\inspect.mcfunction"}
if($Shots){
    Copy-Item -LiteralPath $Shots -Destination "$dir\shots.json"
    if($views['clocked']){
        if(-not $hasBuild){throw 'Clocked camera needs a board project'}
        Copy-Item -LiteralPath "$Build\osc.json" -Destination "$dir\osc.json"
    }
    '1' | Set-Content -LiteralPath "$dir\reload.txt" -Encoding ascii
}
if($rig){
    if(Test-Path -LiteralPath $configFile){
        Copy-Item -LiteralPath $configFile -Destination "$dir\lab.json"
    }else{
        '{}' | Set-Content -LiteralPath "$dir\lab.json" -Encoding utf8NoBOM
    }
    if($BuildOnly){ '1' | Set-Content -LiteralPath "$dir\build-only.txt" -Encoding ascii }
    if($Reload){ '1' | Set-Content -LiteralPath "$dir\reload.txt" -Encoding ascii }
    if($Osc){
        Copy-Item -LiteralPath "$Build\osc.json" -Destination "$dir\osc.json"
        if(Test-Path -LiteralPath "$Build\program-rom.json" -PathType Leaf){
            # Observation pins only. The executing world already contains its ROM.
            Copy-Item -LiteralPath "$Build\program-rom.json" -Destination "$dir\program-rom.json"
        }
    }
}
if(-not $Play -and (Test-Path "$Build\watch.txt")){Copy-Item "$Build\watch.txt" "$dir\watch.txt"}
if($Gallery){ Set-Content "$dir\gallery.txt" -Value "1" }
if($Reload){
    Copy-Item -Recurse -LiteralPath $Reload -Destination "$dir\saves\chip"
    Set-Content "$dir\place.mcfunction" -Value '' -Encoding ascii
}elseif($Assemble){
    # Build a new world and regenerate the only permitted data pack.
    # Never pass the ordinary setblock program to this trial.
    & $PythonExe -m minechip.lab.assembly "$Build" --stage "$Take"
    if($LASTEXITCODE -ne 0){throw 'assembly staging failed'}
}else{
    & $PythonExe "$PSScriptRoot/new_world.py" "$dir\saves\chip" "$Build"
    if($LASTEXITCODE -ne 0){throw 'world template failed'}
    Copy-Item "$Build\place.mcfunction" "$dir\place.mcfunction"
}
$cp=(Get-Content -LiteralPath $runtime.client_cp -Encoding utf8 -Raw).Trim()
$pauseOnBlur=if($Play -and -not $WaitForExit){'true'}else{'false'}
@("version:5136",'graphicsPreset:"custom"',"chunkSectionFadeInTime:0.0","maxFps:$fps","renderDistance:$renderDistance","simulationDistance:$simulationDistance","pauseOnLostFocus:$pauseOnBlur","soundCategory_master:0.0","fullscreen:false","lang:zh_cn","onboardAccessibility:false","skipMultiplayerWarning:true","tutorialStep:none","enableVsync:false","inactivityFpsLimit:minimized","clouds:false","mipmapLevels:0") | Set-Content -Encoding ascii "$dir\options.txt"
if($lowImpact){
    # Budget only this lab process. Never evict another session or change
    # global system settings. Allow a transient memory spike to pass.
    $waiting=[Diagnostics.Stopwatch]::StartNew()
    $threshold=[Math]::Max(2048, $heap+512)
    $reportedWait=$false
    do {
        $memory=Get-CimInstance Win32_OperatingSystem
        if($memory.FreePhysicalMemory -ge ($threshold*1024) -and
           $memory.FreeVirtualMemory -ge (($heap+1024)*1024)){break}
        if(-not $reportedWait){
            $available=[int]($memory.FreePhysicalMemory/1024)
            Write-Output "正在等待可用内存。当前 $available MiB，实验需要至少 $threshold MiB。"
            $reportedWait=$true
        }
        if($waiting.Elapsed.TotalSeconds -ge [Math]::Min(900,$timeout/4)){
            throw "Insufficient memory for isolated low-impact lab. Need $threshold MiB available."
        }
        Start-Sleep -Seconds 4
    } while($true)
}
if($rig -and $settings.ContainsKey('stagingSettleSeconds')){
    # The outer host monitor covers preparation, this drain and the whole JVM.
    # Avoid overlapping filesystem work from the fresh copy with game startup.
    $drain=$settings.stagingSettleSeconds
    if($drain -isnot [long] -and $drain -isnot [int]){throw 'Expected integer stagingSettleSeconds'}
    if($drain -lt 0 -or $drain -gt 30){throw 'stagingSettleSeconds outside 0..30'}
    if($drain){Start-Sleep -Seconds $drain}
}
$windowStyle=if($Play -and -not $WaitForExit){'Normal'}else{'Hidden'}
$proc=Start-Process -FilePath $runtime.javaw -ArgumentList @("-Xmx${heap}M","-XX:ActiveProcessorCount=$processors",'--enable-native-access=ALL-UNNAMED','--add-exports','java.base/jdk.internal.misc=ALL-UNNAMED','-XX:StackShadowPages=32','-XX:+UnlockDiagnosticVMOptions','-XX:-UseBASE64Intrinsics','-cp',"`"$cp`"",$runtime.main_class,'--version',$runtime.version_id,'--gameDir',"`"$dir`"",'--assetsDir',"`"$($runtime.assets)`"",'--assetIndex',$runtime.asset_index,'--username','RedstoneLab','--accessToken','0','--versionType','release','--width',"$width",'--height',"$height",'--quickPlaySingleplayer','chip') -WindowStyle $windowStyle -WorkingDirectory $dir -RedirectStandardOutput "$dir\game.log" -RedirectStandardError "$dir\game.err" -PassThru
$proc.Id | Set-Content -LiteralPath "$dir\pid.txt"
if($lowImpact -and -not $proc.HasExited){ $proc.PriorityClass=[System.Diagnostics.ProcessPriorityClass]::BelowNormal }
$proc.Id
} finally {
    $launchLock.ReleaseMutex()
    $launchLock.Dispose()
}

if($WaitForExit){
    if(-not $proc.WaitForExit($timeout*1000)){
        $message="Timed out after $timeout seconds in $dir. Stopping this isolated JVM, PID $($proc.Id)."
        Add-Content -LiteralPath "$dir\failure.txt" -Value $message -Encoding utf8
        if(-not $proc.HasExited) {
            $proc.Kill($true)
            $null=$proc.WaitForExit(10000)
        }
        throw $message
    }
    if($proc.ExitCode -ne 0){throw "Minecraft exited with $($proc.ExitCode). See $dir\game.log and game.err"}
    if($rig -or $Shots -or $Play){
        $statusFile=if($Play){Join-Path $dir 'play-status.json'}elseif($Shots){Join-Path $dir 'shot-status.json'}else{Join-Path $dir 'status.json'}
        if(-not (Test-Path -LiteralPath $statusFile)){throw "Missing trial status. See $dir\failure.txt and game.log"}
        $status=Get-Content -LiteralPath $statusFile -Raw -Encoding utf8 | ConvertFrom-Json
        if($status.status -ne 'PASS' -or (Test-Path -LiteralPath "$dir\failure.txt")){
            throw "EDA failed in $dir at GT $($status.tick), vector $($status.vector). $($status.detail)"
        }
    }
}
