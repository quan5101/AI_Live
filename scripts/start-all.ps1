param(
    [switch]$WithWatchdog,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
& (Join-Path $PSScriptRoot "start-stage1.ps1")
$brainArgs = @()
if ($WithWatchdog) { $brainArgs += "-WithWatchdog" }
if ($NoBrowser) { $brainArgs += "-NoBrowser" }
& (Join-Path $PSScriptRoot "start-brain.ps1") @brainArgs

Write-Host ""
Write-Host "=== HE THONG FULL (CHANG 1 + CHANG 2) DA SAN SANG ===" -ForegroundColor Green
Write-Host "  Bang dieu khien Web : http://127.0.0.1:8090"
Write-Host "  RTMP cho OBS        : rtmp://127.0.0.1:1935/live/livestream"
Write-Host "  Tat toan bo         : .\scripts\stop-all.ps1"
