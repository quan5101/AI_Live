param(
    [switch]$NoWait
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$Root = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $Root "logs"
$PidFile = Join-Path $LogDir "stage1-pids.json"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# Stop stale instances if running
if (Test-Path $PidFile) {
    & (Join-Path $PSScriptRoot "stop-stage1.ps1") | Out-Null
}

$pids = @{}

Write-Host "[1/3] Khoi dong MediaMTX (RTMP :1935)..." -ForegroundColor Cyan
$mtxExe = Join-Path $Root "mediamtx\mediamtx.exe"
$mtxYml = Join-Path $Root "mediamtx\mediamtx.yml"
$pMtx = Start-Process -FilePath $mtxExe -ArgumentList "`"$mtxYml`"" -WorkingDirectory (Join-Path $Root "mediamtx") -PassThru -WindowStyle Minimized `
    -RedirectStandardOutput (Join-Path $LogDir "mediamtx.out.log") `
    -RedirectStandardError (Join-Path $LogDir "mediamtx.err.log")
$pids.mediamtx = $pMtx.Id
Start-Sleep -Seconds 1

Write-Host "[2/3] Khoi dong VieNeu-TTS Server (:8080, CPU ONNX = 0GB VRAM)..." -ForegroundColor Cyan
$ttsPy = Join-Path $Root "tts-server\.venv\Scripts\python.exe"
$ttsSrv = Join-Path $Root "tts-server\server.py"
$pTts = Start-Process -FilePath $ttsPy -ArgumentList "`"$ttsSrv`"" -WorkingDirectory (Join-Path $Root "tts-server") -PassThru -WindowStyle Minimized `
    -RedirectStandardOutput (Join-Path $LogDir "tts.out.log") `
    -RedirectStandardError (Join-Path $LogDir "tts.err.log")
$pids.tts = $pTts.Id

$ttsReady = $false
for ($i = 0; $i -lt 90; $i++) {
    Start-Sleep -Seconds 1
    if ($pTts.HasExited) { break }
    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:8080/health" -TimeoutSec 2
        if ($h.status -eq "ok") {
            Write-Host "    TTS san sang | voice=$($h.voice_source) | out=$($h.sample_rate)Hz" -ForegroundColor Green
            $ttsReady = $true
            break
        }
    } catch {}
}
if (-not $ttsReady) {
    $pids | ConvertTo-Json | Set-Content $PidFile
    Write-Host "LOI: VieNeu-TTS khong khoi dong duoc. Xem log: $LogDir\tts.err.log" -ForegroundColor Red
    exit 1
}

Write-Host "[3/3] Khoi dong LiveTalking + MuseTalk 1.5 (:8010 -> rtmp://127.0.0.1:1935/live/livestream)..." -ForegroundColor Cyan
$ltPy = Join-Path $Root "livetalking\.venv\Scripts\python.exe"
$ltDir = Join-Path $Root "livetalking"
$pLt = Start-Process -FilePath $ltPy -ArgumentList "app.py --config config.yaml" -WorkingDirectory $ltDir -PassThru -WindowStyle Minimized `
    -RedirectStandardOutput (Join-Path $LogDir "livetalking.out.log") `
    -RedirectStandardError (Join-Path $LogDir "livetalking.err.log")
$pids.livetalking = $pLt.Id

$pids | ConvertTo-Json | Set-Content $PidFile

if (-not $NoWait) {
    $ltReady = $false
    for ($i = 0; $i -lt 120; $i++) {
        Start-Sleep -Seconds 1
        if ($pLt.HasExited) { break }
        try {
            $r = Invoke-RestMethod -Uri "http://127.0.0.1:8010/api/admin/sessions" -TimeoutSec 2
            if ($r.code -eq 0) {
                Write-Host "    LiveTalking san sang! Session: $($r.data.sessions.Count)" -ForegroundColor Green
                $ltReady = $true
                break
            }
        } catch {}
    }
    if (-not $ltReady) {
        Write-Host "LOI: LiveTalking chua san sang. Xem log: $LogDir\livetalking.err.log" -ForegroundColor Red
        exit 1
    }
}

Write-Host ""
Write-Host "=== CHANG 1 DA CHAY ===" -ForegroundColor Green
Write-Host "  RTMP cho OBS : rtmp://127.0.0.1:1935/live/livestream"
Write-Host "  API dieu khien: http://127.0.0.1:8010/human"
Write-Host "  TTS Server   : http://127.0.0.1:8080/health"
Write-Host "  Thu noi      : .\scripts\test-speak.ps1 -Text `"Chao anh chi vao xem live a!`""
Write-Host "  Dung he thong: .\scripts\stop-stage1.ps1"
