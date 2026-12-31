param(
    [switch]$SkipModels,
    [switch]$SkipAvatars
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$Root = Split-Path -Parent $PSScriptRoot
Write-Host "=== CAI DAT TU DONG SHOPEE VID AI TAI: $Root ===" -ForegroundColor Cyan

# 1. Check Python 3.10-3.12
$pyCmd = $null
foreach ($cand in @("py -3.12", "py -3.11", "py -3.10", "python")) {
    try {
        $ver = Invoke-Expression "$cand --version 2>&1"
        if ($LASTEXITCODE -eq 0 -and $ver -match "Python 3\.(10|11|12)") {
            $pyCmd = $cand
            Write-Host "[OK] Tim thay $ver ($cand)" -ForegroundColor Green
            break
        }
    } catch {}
}
if (-not $pyCmd) {
    Write-Host "[LOI] Can cai Python 3.10, 3.11 hoac 3.12 truoc (khuyen nghi Python 3.12)." -ForegroundColor Red
    Write-Host "      Tai tai: https://www.python.org/downloads/ (nho tick 'Add python.exe to PATH')" -ForegroundColor Yellow
    exit 1
}

# Check FFmpeg
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "[CANH BAO] Chua co FFmpeg trong PATH." -ForegroundColor Yellow
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "           Dang thu cai FFmpeg qua winget..." -ForegroundColor Cyan
        winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
    } else {
        Write-Host "           Vui long cai FFmpeg va them vao PATH." -ForegroundColor Yellow
    }
}

# 2. Detect hardware & auto-tune config.yaml + motion_pool.json
Write-Host "`n[1/6] Quet thong so phan cung & tu dong toi uu cau hinh..." -ForegroundColor Cyan
$hwJson = Invoke-Expression "$pyCmd `"$PSScriptRoot\hardware_profile.py`" --root `"$Root`" --apply --json"
if ($LASTEXITCODE -ne 0) { throw "hardware_profile.py that bai" }
$hw = $hwJson | ConvertFrom-Json
$prof = $hw.profile
$specs = $hw.specs
Write-Host "      GPU      : $($specs.gpu_name) ($($specs.vram_mb) MB VRAM)" -ForegroundColor Green
Write-Host "      RAM / CPU: $($specs.ram_gb) GB RAM | $($specs.cpu_cores) luong CPU" -ForegroundColor Green
Write-Host "      Phan loai: $($prof.label)" -ForegroundColor Cyan
Write-Host "      Da ap    : batch_size=$($prof.batch_size), fps=$($prof.fps), $($prof.max_clips) clip MC, PyTorch=$($prof.torch_cuda_tag)" -ForegroundColor Cyan
foreach ($w in $prof.warnings) {
    Write-Host "      [LUU Y]  : $w" -ForegroundColor Yellow
}

# 3. Create clean .env if missing
$envFile = Join-Path $Root ".env"
$envEx = Join-Path $Root ".env.example"
if (-not (Test-Path $envFile) -and (Test-Path $envEx)) {
    Copy-Item $envEx $envFile
    Write-Host "`n[2/6] Da tao file .env sach tu .env.example (gan API Key ngay tren Web dieu khien)." -ForegroundColor Green
} else {
    Write-Host "`n[2/6] Giu nguyen file .env hien co." -ForegroundColor DarkGray
}

# 4. Download MediaMTX + AI Models
Write-Host "`n[3/6] Tai MediaMTX va Model AI..." -ForegroundColor Cyan
$dlArgs = "--root `"$Root`""
if ($SkipModels -or (-not $prof.can_run_musetalk)) {
    $dlArgs += " --skip-models"
}
Invoke-Expression "$pyCmd `"$PSScriptRoot\download_models.py`" $dlArgs"
if ($LASTEXITCODE -ne 0) { throw "Tai model that bai" }

# Helper to create venv + install packages (prefers uv if available, else pip)
$hasUv = [bool](Get-Command uv -ErrorAction SilentlyContinue)
function Ensure-Venv([string]$DirPath, [string]$ReqFile) {
    $venvDir = Join-Path $DirPath ".venv"
    $venvPy = Join-Path $venvDir "Scripts\python.exe"
    if (-not (Test-Path $venvPy)) {
        if ($hasUv) {
            uv venv $venvDir
        } else {
            Invoke-Expression "$pyCmd -m venv `"$venvDir`""
        }
    }
    if (Test-Path $ReqFile) {
        if ($hasUv) {
            uv pip install --python $venvPy -r $ReqFile
        } else {
            & $venvPy -m pip install --upgrade pip
            & $venvPy -m pip install -r $ReqFile
        }
    }
}

# 5. Setup 3 clean venvs
Write-Host "`n[4/6] Cai moi truong Python cho Brain (:8090), TTS (:8080) va LiveTalking (:8010)..." -ForegroundColor Cyan
Write-Host "  -> brain/.venv" -ForegroundColor Gray
Ensure-Venv (Join-Path $Root "brain") (Join-Path $Root "brain\requirements.txt")
Write-Host "  -> tts-server/.venv" -ForegroundColor Gray
Ensure-Venv (Join-Path $Root "tts-server") (Join-Path $Root "tts-server\requirements.txt")

if ($prof.can_run_musetalk) {
    Write-Host "  -> livetalking/.venv (PyTorch $($prof.torch_cuda_tag))" -ForegroundColor Gray
    $ltDir = Join-Path $Root "livetalking"
    $ltVenv = Join-Path $ltDir ".venv"
    $ltPy = Join-Path $ltVenv "Scripts\python.exe"
    if (-not (Test-Path $ltPy)) {
        if ($hasUv) { uv venv $ltVenv } else { Invoke-Expression "$pyCmd -m venv `"$ltVenv`"" }
    }
    $torchIdx = "https://download.pytorch.org/whl/$($prof.torch_cuda_tag)"
    if ($hasUv) {
        uv pip install --python $ltPy torch torchvision torchaudio --index-url $torchIdx
        uv pip install --python $ltPy -r (Join-Path $ltDir "requirements.txt")
    } else {
        & $ltPy -m pip install --upgrade pip
        & $ltPy -m pip install torch torchvision torchaudio --index-url $torchIdx
        & $ltPy -m pip install -r (Join-Path $ltDir "requirements.txt")
    }
} else {
    Write-Host "  -> Bo qua livetalking/.venv vi may khong co GPU NVIDIA >= 4GB." -ForegroundColor Yellow
}

# 6. Pre-bake enabled MC avatar clips matching this machine's tier
Write-Host "`n[5/6] Dung san ($($prof.max_clips)) clip MC phu hop voi suc manh may nay..." -ForegroundColor Cyan
$clipMap = @{
    "shop_host"        = "assets\host_video\mc_bookstore_v3a.mp4"
    "shop_host_active" = "assets\host_video\mc_active_speak.mp4"
    "act_wave"         = "assets\host_video\act_wave.mp4"
    "act_point_cart"   = "assets\host_video\act_point_cart.mp4"
    "act_nod_listen"   = "assets\host_video\act_nod_listen.mp4"
    "act_heart_thanks" = "assets\host_video\act_heart_thanks.mp4"
    "act_two_hands"    = "assets\host_video\act_two_hands.mp4"
    "act_count_points" = "assets\host_video\act_count_points.mp4"
    "act_thumbs_up"    = "assets\host_video\act_thumbs_up.mp4"
    "act_lean_curious" = "assets\host_video\act_lean_curious.mp4"
}
if ($prof.can_run_musetalk -and (-not $SkipAvatars)) {
    foreach ($cid in $prof.enabled_clips) {
        $avatarDir = Join-Path $Root "livetalking\data\avatars\$cid\full_imgs"
        if ((Test-Path $avatarDir) -and ((Get-ChildItem $avatarDir -Filter "*.png" -ErrorAction SilentlyContinue).Count -gt 10)) {
            Write-Host "  [OK] Da co san clip: $cid" -ForegroundColor DarkGray
            continue
        }
        $relVid = $clipMap[$cid]
        if (-not $relVid) { continue }
        $fullVid = Join-Path $Root $relVid
        if (Test-Path $fullVid) {
            Write-Host "  [BAKE] Dang dung clip '$cid'..." -ForegroundColor Cyan
            & (Join-Path $PSScriptRoot "rebuild-avatar.ps1") -Video $fullVid -AvatarId $cid -MaxSeconds 8
        }
    }
} else {
    Write-Host "  Bo qua pre-bake avatar." -ForegroundColor DarkGray
}

# 7. Rebuild launcher exe + Desktop shortcut
Write-Host "`n[6/6] Tao shortcut khoi dong 1 cham ngoai Desktop..." -ForegroundColor Cyan
$buildScript = Join-Path $Root "launcher\build-exe.ps1"
if (Test-Path $buildScript) {
    try {
        & $buildScript
    } catch {
        Write-Host "  [LUU Y] Khong build lai .exe duoc ($($_.Exception.Message)) — dung LIVE_AI.bat binh thuong." -ForegroundColor Yellow
    }
}

Write-Host "`n=== HOAN TAT CAI DAT! ===" -ForegroundColor Green
Write-Host "  Mo app bang shortcut Desktop 'Alpha Books AI Live' hoac bam AlphaBooksAILive.exe / LIVE_AI.bat" -ForegroundColor Green
Write-Host "  Web dieu khien: http://127.0.0.1:8090" -ForegroundColor Green
