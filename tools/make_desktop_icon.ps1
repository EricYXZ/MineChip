# Rebuild the Windows launcher icon using the 20-pixel redstone chip drawn
# in Views/BlockArt.cs. Pixels are resampled at nearest-neighbour distances.
[CmdletBinding()]
param(
    [string]$Output = (Join-Path $PSScriptRoot '../desktop/MineChip.Desktop/MineChip.ico')
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing.Common

function New-MineChipIconTile {
    $tile = [Drawing.Bitmap]::new(20,20,[Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $random = [Random]::new(27)
    function Write-MineChipPixel([int]$x,[int]$y,[int]$rgb,[int]$add=0) {
        $r = [Math]::Clamp((($rgb -shr 16) -band 255)+$add,0,255)
        $g = [Math]::Clamp((($rgb -shr 8) -band 255)+$add,0,255)
        $b = [Math]::Clamp(($rgb -band 255)+$add,0,255)
        $tile.SetPixel($x,$y,[Drawing.Color]::FromArgb(255,$r,$g,$b))
    }
    function Write-MineChipPatch([int]$x,[int]$y,[int]$width,[int]$height,[int]$rgb) {
        for($j=0;$j -lt $height;$j++) {
            for($i=0;$i -lt $width;$i++) { Write-MineChipPixel ($x+$i) ($y+$j) $rgb }
        }
    }
    for($d=-8;$d -lt 8;$d++) {
        $offset = if($d -lt 0){(-$d-1) -shr 1} else {$d -shr 1}
        $end = 7-$offset
        for($v=$offset;$v -lt $end;$v++) { Write-MineChipPixel (10+$d) (2+$v) 0xd9d6ca ($random.Next(-10,11)) }
        $side = if($d -lt 0){0xaaa797}else{0x787370}
        for($v=0;$v -lt 9;$v++) {
            $bright = $random.Next(-12,11)
            if($v -eq 0){$bright+=12}
            Write-MineChipPixel (10+$d) (2+$end+$v) $side $bright
        }
    }
    for($i=0;$i -le 7;$i++){Write-MineChipPixel (3+$i) (6+[int][Math]::Floor(3*$i/7)) 0xeee9d8}
    for($i=0;$i -lt 3;$i++) {
        Write-MineChipPatch (3+2*$i) (9+$i) 1 3 0x332e31
        Write-MineChipPatch (13+2*$i) (11-$i) 1 3 0x332e31
    }
    Write-MineChipPatch 7 5 6 3 0x740e10
    Write-MineChipPatch 8 4 4 5 0xc9251c
    Write-MineChipPatch 9 4 2 3 0xff5035
    Write-MineChipPatch 5 5 3 1 0x740e10
    Write-MineChipPatch 12 6 4 1 0xc9251c
    Write-MineChipPixel 9 4 0xffca9b
    $raw = $tile.Clone()
    try {
        for($x=1;$x -lt 19;$x++){
            for($y=1;$y -lt 19;$y++){
                if($raw.GetPixel($x,$y).A -eq 0){continue}
                foreach($p in @(@(($x+1),$y),@(($x-1),$y),@($x,($y+1)),@($x,($y-1)))) {
                    if($tile.GetPixel($p[0],$p[1]).A -eq 0){Write-MineChipPixel $p[0] $p[1] 0x141313}
                }
            }
        }
    } finally { $raw.Dispose() }
    return $tile
}
$sizes = @(16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
$frames = [System.Collections.Generic.List[byte[]]]::new()
$tile = New-MineChipIconTile
try {
    foreach($side in $sizes){
        $bitmap = [Drawing.Bitmap]::new($side,$side,[Drawing.Imaging.PixelFormat]::Format32bppArgb)
        $image = [Drawing.Graphics]::FromImage($bitmap)
        $png = [IO.MemoryStream]::new()
        try {
            $image.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::NearestNeighbor
            $image.PixelOffsetMode = [Drawing.Drawing2D.PixelOffsetMode]::Half
            $image.DrawImage($tile,0,0,$side,$side)
            $bitmap.Save($png,[Drawing.Imaging.ImageFormat]::Png)
            $frames.Add($png.ToArray())
        } finally { $image.Dispose(); $png.Dispose(); $bitmap.Dispose() }
    }
} finally { $tile.Dispose() }

# An ICO directory is followed by independent RGBA PNGs. Width and height
# use one byte each, with 0 representing a 256-pixel edge.
$buffer = [System.IO.MemoryStream]::new()
$writer = [System.IO.BinaryWriter]::new($buffer)
try {
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]$sizes.Count)
    $offset = 6 + 16 * $frames.Count
    for ($i = 0; $i -lt $sizes.Count; $i++) {
        $edge = [byte]($sizes[$i] % 256)
        $writer.Write($edge)
        $writer.Write($edge)
        $writer.Write([uint16]0)
        $writer.Write([uint16]1)
        $writer.Write([uint16]32)
        $writer.Write([uint32]$frames[$i].Length)
        $writer.Write([uint32]$offset)
        $offset += $frames[$i].Length
    }
    foreach ($frame in $frames) { $writer.Write([byte[]]$frame) }
    $writer.Flush()
    if ($buffer.Length -ne $offset) { throw "Incorrect icon directory length." }
    $file = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
    [System.IO.File]::WriteAllBytes($file, $buffer.ToArray())
    Write-Output "MineChip icon saved to $file ($($sizes.Count) sizes, $offset bytes)."
}
finally {
    $writer.Dispose()
    $buffer.Dispose()
}
