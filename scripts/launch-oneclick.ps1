param(
    [switch]$WithWatchdog,
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$Root = Split-Path -Parent $PSScriptRoot
$ObsDir = "C:\Program Files\obs-studio\bin\64bit"
$ObsExe = Join-Path $ObsDir "obs64.exe"
$WebUrl = "http://127.0.0.1:8090"

function Test-TcpPort([int]$Port) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        $ok = $async.AsyncWaitHandle.WaitOne(800, $false)
        if ($ok -and $client.Connected) {
            $client.EndConnect($async)
            $client.Close()
            return $true
        }
        $client.Close()
        return $false
    } catch {
        return $false
    }
}

function Test-HttpOk([string]$Url) {
    try {
        $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Start-ObsIfNeeded {
    $running = Get-Process -Name "obs64" -ErrorAction SilentlyContinue
    if ($running) {
        Write-Host "[OBS] OBS Studio dang mo san." -ForegroundColor DarkGray
        return
    }
    if (Test-Path $ObsExe) {
        Write-Host "[OBS] Dang mo OBS Studio..." -ForegroundColor Cyan
        Start-Process -FilePath $ObsExe -WorkingDirectory $ObsDir | Out-Null
    } else {
        Write-Host "[OBS] Khong tim thay OBS tai $ObsExe (bo qua)." -ForegroundColor Yellow
    }
}

try {
    $mtxUp = Test-TcpPort 1935
    $ttsUp = Test-HttpOk "http://127.0.0.1:8080/health"
    $ltUp = Test-HttpOk "http://127.0.0.1:8010/api/admin/sessions"
    $brainUp = Test-HttpOk "http://127.0.0.1:8090/api/ping"
    $stage1Up = $mtxUp -and $ttsUp -and $ltUp

    if ($stage1Up -and $brainUp) {
        $action = "open_only"
    } elseif ($stage1Up -and -not $brainUp) {
        $action = "start_brain_only"
    } else {
        $action = "start_all"
    }

    if ($CheckOnly) {
        Write-Output "CHECK: mediamtx=$mtxUp tts=$ttsUp livetalking=$ltUp brain=$brainUp -> action=$action"
        exit 0
    }

    Write-Host "=== MO HE THONG SHOPEE AI LIVE ===" -ForegroundColor Cyan
    if ($action -eq "open_only") {
        Write-Host "He thong dang chay san! Dang mo lai OBS (neu tat) va trinh duyet..." -ForegroundColor Green
        Start-ObsIfNeeded
        Start-Process $WebUrl | Out-Null
    } elseif ($action -eq "start_brain_only") {
        Write-Host "Chang 1 dang chay san! Chi bat them Web dieu khien (khong lam dut OBS)..." -ForegroundColor Green
        $bArgs = @()
        if ($WithWatchdog) { $bArgs += "-WithWatchdog" }
        & (Join-Path $PSScriptRoot "start-brain.ps1") @bArgs
        Start-ObsIfNeeded
    } else {
        Write-Host "Dang khoi dong tron bo 4 dich vu + Web dieu khien..." -ForegroundColor Cyan
        $aArgs = @()
        if ($WithWatchdog) { $aArgs += "-WithWatchdog" }
        & (Join-Path $PSScriptRoot "start-all.ps1") @aArgs
        Start-ObsIfNeeded
    }

    Write-Host ""
    Write-Host "XONG! De tat toan bo he thong, bam nut do 'Tat toan bo he thong' tren trang web:" -ForegroundColor Green
    Write-Host "  $WebUrl" -ForegroundColor Green
    Start-Sleep -Seconds 2
} catch {
    Write-Host ""
    Write-Host "CO LOI KHI KHOI DONG: $($_.Exception.Message)" -ForegroundColor Red
    if (-not $CheckOnly) {
        Read-Host "Nhan Enter de dong cua so nay"
    }
    exit 1
}
