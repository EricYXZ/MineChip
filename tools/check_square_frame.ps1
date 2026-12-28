# Inspect a raw front-on, unshaded Java Edition framebuffer. Nothing is rendered or changed.
# Detect the regular lamp texture first, then compare the independently decoded lights.
param(
    [Parameter(Mandatory)][string]$Photo,
    [Parameter(Mandatory)][ValidatePattern('^(edge-[0-9]{5}|square)\.png$')][string]$Image
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing.Common

function Find-MineChipLampCenters([int[]]$Histogram) {
    $centers = [Collections.Generic.List[double]]::new()
    $lo = -1
    for ($i=0; $i -lt $Histogram.Length; $i++) {
        if ($Histogram[$i] -ge 36) {
            if ($lo -lt 0) { $lo = $i }
        } elseif ($lo -ge 0) {
            if ($i - $lo -lt 20 -or $i - $lo -gt 30) { throw 'Unexpected lamp texture width.' }
            $centers.Add(($lo + $i - 1) / 2.0)
            $lo = -1
        }
    }
    if ($centers.Count -ne 16) { throw "Found $($centers.Count) rows or columns, expected 16." }
    $pitch = ($centers[15] - $centers[0]) / 15
    for ($i=0; $i -lt 16; $i++) {
        if ([Math]::Abs($centers[$i] - ($centers[0] + $i * $pitch)) -gt 1.5) { throw 'Uneven pixel spacing.' }
    }
    return $centers.ToArray()
}

$metadata = Get-Content -Encoding utf8 -Raw -LiteralPath (Join-Path $Photo 'photo-capture.json') | ConvertFrom-Json
$path = (Get-Item -LiteralPath (Join-Path $Photo $Image)).FullName
$sha = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
if ($metadata.status.status -ne 'PASS' -or $metadata.images.$Image -cne $sha) { throw 'Unverified or changed framebuffer.' }
$shot = @($metadata.status.saved | Where-Object { [IO.Path]::GetFileName($_.file) -ceq $Image })
if ($shot.Count -ne 1) { throw 'Missing or ambiguous photo record.' }
$bitmap = [System.Drawing.Bitmap]::new($path)
try {
    if ($bitmap.Width -ne 1080 -or $bitmap.Height -ne 1080) { throw 'Requires the 1080x1080 front camera.' }
    $cols = [int[]]::new(1080)
    $rows = [int[]]::new(1080)
    # The central 80% excludes the decorative frame. Sum warm texture marks on
    # each axis. The pitch and phase come entirely from the observed pixels.
    for ($x=108; $x -lt 972; $x++) {
        for ($y=108; $y -lt 972; $y+=4) {
            $c = $bitmap.GetPixel($x,$y)
            if ($c.R -gt 52 -and $c.R - $c.B -gt 22 -and $c.R - $c.G -ge 10) { $cols[$x]++ }
            $c = $bitmap.GetPixel($y,$x)
            if ($c.R -gt 52 -and $c.R - $c.B -gt 22 -and $c.R - $c.G -ge 10) { $rows[$x]++ }
        }
    }
    $cx = @(Find-MineChipLampCenters $cols)
    $cy = @(Find-MineChipLampCenters $rows)
    $width = $cx[15]-$cx[0]
    $height = $cy[15]-$cy[0]
    if ([Math]::Abs($width - $height) -gt 1.5) { throw "Display is not square, $width x $height." }
    $observed = [Text.StringBuilder]::new(256)
    $bright = 255.0
    $dark = 0.0
    foreach ($y in $cy) {
        foreach ($x in $cx) {
            $luma = 0.0
            for ($v=-9; $v -le 9; $v+=2) {
                for ($u=-9; $u -le 9; $u+=2) {
                    $c = $bitmap.GetPixel([int]$x+$u,[int]$y+$v)
                    $luma += (2*$c.R + 3*$c.G + $c.B)/600
                }
            }
            if ($luma -gt 90) {
                $null = $observed.Append('1')
                $bright = [Math]::Min($bright,$luma)
            } else {
                $null = $observed.Append('0')
                $dark = [Math]::Max($dark,$luma)
            }
        }
    }
} finally {
    $bitmap.Dispose()
}
$bits = $observed.ToString()
$expected = $shot[0].lamps
if ($Image -ceq 'square.png') {
    $hex = $metadata.parked.lamps_hex
    if ($metadata.reload -ne 'PASS' -or $hex -cnotmatch '^[0-9a-f]{64}$') { throw 'Invalid parked-state record.' }
    $expected = -join (0..255 | ForEach-Object {
        $nibble = [Convert]::ToInt32([string]$hex[63-[Math]::Floor($_/4)],16)
        ($nibble -shr ($_ % 4)) -band 1
    })
}
if ($bits -cne $expected -or $bright - $dark -lt 30.0) { throw 'Observed texture and measured output differ, or low contrast.' }
[ordered]@{
    status='PASS'
    name=$Image
    sha256=$sha
    panel=@($cx.Length,$cy.Length)
    center_span_px=@($width,$height)
    pitch_px=@([Math]::Round($width/15,3),[Math]::Round($height/15,3))
    lit=$bits.Replace('0','').Length
    matched=$bits.Length
    brightest_off=[Math]::Round($dark,2)
    dimmest_on=[Math]::Round($bright,2)
} | ConvertTo-Json -Depth 4
