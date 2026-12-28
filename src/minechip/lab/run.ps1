param([string]$Take='demo01',[string]$Build='build/full_adder',[switch]$Gallery,[switch]$WaitForExit,[string]$Reload='',[switch]$BuildOnly,[string]$Shots='',[switch]$Osc,[string]$PythonExe='python',[string]$Workspace='')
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

if($Take -notmatch '^[A-Za-z0-9_-]+$'){ throw 'Invalid take' }
if($BuildOnly -and ($Reload -or $Gallery)){ throw 'BuildOnly requires a fresh lab world' }
if($Shots -and (-not $Reload -or $Gallery -or $BuildOnly)){throw 'Shots requires -Reload and a fresh take, without -Gallery or -BuildOnly'}
if($Osc -and (-not $Reload -or $Gallery -or $BuildOnly -or $Shots)){throw 'Osc requires -Reload and a fresh verification take'}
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
$rig=(-not $Gallery -and -not $Shots) -and ((Test-Path -LiteralPath $configFile) -or $BuildOnly -or $hasState -or $Osc)
$heap=if($rig -and $settings.ContainsKey('heapMB')){[int]$settings['heapMB']}else{2304}
$timeout=if(-not $rig){300}elseif($settings.ContainsKey('timeoutSeconds')){[int]$settings['timeoutSeconds']}else{1800}
$width=1440; $height=900; $renderDistance=6; $fps=20
if($Shots){
    $Shots=(Resolve-Path -LiteralPath $Shots).Path
    $views=Get-Content -LiteralPath $Shots -Encoding utf8 -Raw | ConvertFrom-Json -AsHashtable
    if(-not $views['views'] -or $views['views'].Count -lt 1){throw 'Shots requires a non-empty views array'}
    $width=if($views.ContainsKey('width')){[int]$views['width']}else{1920}
    $height=if($views.ContainsKey('height')){[int]$views['height']}else{1200}
    $renderDistance=if($views.ContainsKey('renderDistance')){[int]$views['renderDistance']}else{12}
    $fps=30
    $heap=if($views.ContainsKey('heapMB')){[int]$views['heapMB']}else{2800}
    $timeout=if($views.ContainsKey('timeoutSeconds')){[int]$views['timeoutSeconds']}else{1800}
    if($width -lt 320 -or $width -gt 8192 -or $height -lt 240 -or $height -gt 8192){throw 'Invalid shot dimensions'}
    if($renderDistance -lt 2 -or $renderDistance -gt 32){throw 'renderDistance must be 2..32'}
}
if($heap -lt 512 -or $heap -gt 65536){throw 'heapMB outside 512..65536'}
if($timeout -lt 5 -or $timeout -gt 86400){throw 'timeoutSeconds outside 5..86400'}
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
foreach ($parent in @('build', 'build/lab')) {
    if ((Test-Path -LiteralPath $parent) -and ((Get-Item -LiteralPath $parent).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Refusing redirected lab path: $parent"
    }
}
if(Test-Path -LiteralPath $dir){throw 'Choose a fresh take ID'}
New-Item -ItemType Directory -Path "$dir\mods","$dir\saves","$dir\classes" -Force | Out-Null
Copy-Item -LiteralPath $runtime.fabric_api -Destination "$dir\mods"
$sources = @(
    'Probe.java', 'Meter.java', 'LabPlan.java', 'Harness.java', 'Shots.java',
    'meter/CountChanges.java', 'meter/CountNeighbors.java'
) | ForEach-Object { Join-Path "$PSScriptRoot/java/eda" $_ }
& $runtime.javac -proc:none -encoding UTF-8 -classpath $cp -d "$dir\classes" @sources
if($LASTEXITCODE -ne 0){throw 'javac failed'}
'{"schemaVersion":1,"id":"rededa_probe","version":"2.0.0","environment":"client","entrypoints":{"client":["eda.Probe"]},"mixins":["rededa.mixins.json"],"depends":{"minecraft":"26.4","fabric-api":"*"}}' | Set-Content "$dir\classes\fabric.mod.json" -Encoding utf8NoBOM
'{"required":true,"package":"eda.meter","compatibilityLevel":"JAVA_25","mixins":["CountChanges","CountNeighbors"],"injectors":{"defaultRequire":1}}' | Set-Content "$dir\classes\rededa.mixins.json" -Encoding utf8NoBOM
& $runtime.jar cf "$dir\mods\probe.jar" -C "$dir\classes" .
if($LASTEXITCODE -ne 0){throw 'jar failed'}
if($hasBuild){Copy-Item -LiteralPath "$Build\test.txt" -Destination "$dir\test.txt"}
if(-not $Shots){Copy-Item -LiteralPath "$Build\place.mcfunction" -Destination "$dir\inspect.mcfunction"}
if($Shots){
    Copy-Item -LiteralPath $Shots -Destination "$dir\shots.json"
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
    if($Osc){Copy-Item -LiteralPath "$Build\osc.json" -Destination "$dir\osc.json"}
}
if(Test-Path "$Build\watch.txt"){Copy-Item "$Build\watch.txt" "$dir\watch.txt"}
if($Gallery){ Set-Content "$dir\gallery.txt" -Value "1" }
if($Reload){
    Copy-Item -Recurse -LiteralPath $Reload -Destination "$dir\saves\chip"
    Set-Content "$dir\place.mcfunction" -Value '' -Encoding ascii
}else{
    & $PythonExe "$PSScriptRoot/new_world.py" "$dir\saves\chip" "$Build"
    if($LASTEXITCODE -ne 0){throw 'world template failed'}
    Copy-Item "$Build\place.mcfunction" "$dir\place.mcfunction"
}
$cp=(Get-Content -LiteralPath $runtime.client_cp -Encoding utf8 -Raw).Trim()
@("version:5136",'graphicsPreset:"custom"',"chunkSectionFadeInTime:0.0","maxFps:$fps","renderDistance:$renderDistance","simulationDistance:7","pauseOnLostFocus:false","soundCategory_master:0.0","fullscreen:false","lang:zh_cn","onboardAccessibility:false","skipMultiplayerWarning:true","tutorialStep:none","enableVsync:false","inactivityFpsLimit:minimized","clouds:false","mipmapLevels:0") | Set-Content -Encoding ascii "$dir\options.txt"
$proc=Start-Process -FilePath $runtime.javaw -ArgumentList @("-Xmx${heap}M",'-XX:ActiveProcessorCount=6','--enable-native-access=ALL-UNNAMED','--add-exports','java.base/jdk.internal.misc=ALL-UNNAMED','-XX:StackShadowPages=32','-XX:+UnlockDiagnosticVMOptions','-XX:-UseBASE64Intrinsics','-cp',"`"$cp`"",$runtime.main_class,'--version',$runtime.version_id,'--gameDir',"`"$dir`"",'--assetsDir',"`"$($runtime.assets)`"",'--assetIndex',$runtime.asset_index,'--username','RedstoneLab','--accessToken','0','--versionType','release','--width',"$width",'--height',"$height",'--quickPlaySingleplayer','chip') -WindowStyle Hidden -WorkingDirectory $dir -RedirectStandardOutput "$dir\game.log" -RedirectStandardError "$dir\game.err" -PassThru
$proc.Id | Set-Content "$dir\pid.txt"
$proc.Id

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
    if($rig -or $Shots){
        $statusFile=if($Shots){Join-Path $dir 'shot-status.json'}else{Join-Path $dir 'status.json'}
        if(-not (Test-Path -LiteralPath $statusFile)){throw "Missing trial status. See $dir\failure.txt and game.log"}
        $status=Get-Content -LiteralPath $statusFile -Raw -Encoding utf8 | ConvertFrom-Json
        if($status.status -ne 'PASS' -or (Test-Path -LiteralPath "$dir\failure.txt")){
            throw "EDA failed in $dir at GT $($status.tick), vector $($status.vector). $($status.detail)"
        }
    }
}
