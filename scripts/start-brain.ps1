param(
    [switch]$WithWatchdog,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$Root = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $Root "logs"
$PidFile = Join-Path $LogDir "stage2-pids.json"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# Stop stale brain/watchdog if recorded
if (Test-Path $PidFile) {
    $old = Get-Content $PidFile -Raw | ConvertFrom-Json
    foreach ($k in @("brain", "watchdog")) {
        if ($old.$k) {
            cmd /c "taskkill /F /T /PID $($old.$k) >nul 2>&1" | Out-Null
        }
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

$py = Join-Path $Root "brain\.venv\Scripts\python.exe"
$srv = Join-Path $Root "brain\server.py"
$pids = @{}

Write-Host "[1/2] Khoi dong Brain & Bang dieu khien Web (:8090)..." -ForegroundColor Cyan
$pBrain = Start-Process -FilePath $py -ArgumentList "`"$srv`"" -WorkingDirectory $Root -PassThru -WindowStyle Minimized `
    -RedirectStandardOutput (Join-Path $LogDir "brain.out.log") `
    -RedirectStandardError (Join-Path $LogDir "brain.err.log")
$pids.brain = $pBrain.Id

$ready = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    if ($pBrain.HasExited) { break }
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:8090/api/ping" -TimeoutSec 2
        if ($r.status -eq "ok") {
            $ready = $true
            break
        }
    } catch {}
}
if (-not $ready) {
    $pids | ConvertTo-Json | Set-Content $PidFile
    Write-Host "LOI: Brain khong khoi dong duoc. Xem log: $LogDir\brain.err.log" -ForegroundColor Red
    exit 1
}
Write-Host "    Brain san sang tai http://127.0.0.1:8090" -ForegroundColor Green

if ($WithWatchdog) {
    Write-Host "[2/2] Khoi dong Watchdog 24/7..." -ForegroundColor Cyan
    $wd = Join-Path $Root "brain\watchdog.py"
    $pWd = Start-Process -FilePath $py -ArgumentList "`"$wd`" --interval 30" -WorkingDirectory $Root -PassThru -WindowStyle Minimized `
        -RedirectStandardOutput (Join-Path $LogDir "watchdog.out.log") `
        -RedirectStandardError (Join-Path $LogDir "watchdog.err.log")
    $pids.watchdog = $pWd.Id
} else {
    Write-Host "[2/2] Bo qua Watchdog (them -WithWatchdog neu muon tu khoi dong lai 24/7)." -ForegroundColor DarkGray
}

$pids | ConvertTo-Json | Set-Content $PidFile

if (-not $NoBrowser) {
    Start-Process "http://127.0.0.1:8090" | Out-Null
}
