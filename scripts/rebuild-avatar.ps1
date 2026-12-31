param(
    [Parameter(Mandatory = $true)]
    [string]$Video,
    [string]$AvatarId = "shop_host",
    [int]$MaxSeconds = 12
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$LtDir = Join-Path $Root "livetalking"
$Py = Join-Path $LtDir ".venv\Scripts\python.exe"

if (-not (Test-Path $Video)) {
    throw "Khong tim thay file video: $Video"
}

$resolved = (Resolve-Path $Video).Path
$normRel = "..\assets\host_video\_norm_avatar.mp4"
$normFull = Join-Path $Root "assets\host_video\_norm_avatar.mp4"

Write-Host "[1/2] Chuan hoa video ve 25fps ($MaxSeconds giay)..." -ForegroundColor Cyan
ffmpeg -y -v error -i $resolved -t $MaxSeconds -r 25 -c:v libx264 -crf 18 -an $normFull

Write-Host "[2/2] Pre-bake avatar '$AvatarId' cho MuseTalk 1.5..." -ForegroundColor Cyan
Push-Location $LtDir
try {
    $env:PYTHONPATH = "avatars\musetalk\utils;."
    & $Py -m avatars.musetalk.genavatar --avatar_id $AvatarId --file $normRel --version v15
    if ($LASTEXITCODE -ne 0) {
        throw "genavatar that bai (exit $LASTEXITCODE)"
    }
} finally {
    Pop-Location
}

Write-Host "XONG! Da cap nhat avatar '$AvatarId'. Khoi dong lai start-stage1.ps1 de su dung." -ForegroundColor Green
