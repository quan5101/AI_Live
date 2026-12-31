param(
    [string]$Text = "Chào anh chị vào xem live ạ, mã A12 hôm nay giảm còn 59 nghìn freeship toàn quốc ạ"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$OutDir = Join-Path $Root "logs\qa"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$rtmp = "rtmp://127.0.0.1:1935/live/livestream"

Write-Host "1. Kiem tra /health TTS..." -ForegroundColor Cyan
$ttsHealth = Invoke-RestMethod -Uri "http://127.0.0.1:8080/health" -TimeoutSec 5
Write-Host ($ttsHealth | ConvertTo-Json -Compress)

Write-Host "2. Kiem tra VRAM hien tai..." -ForegroundColor Cyan
nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv,noheader

Write-Host "3. Gui cau tieng Viet cho MC noi..." -ForegroundColor Cyan
& (Join-Path $PSScriptRoot "test-speak.ps1") -Text $Text

Write-Host "4. Ghi mau 8 giay tu luong RTMP & kiem tra ffprobe + am luong..." -ForegroundColor Cyan
Start-Sleep -Seconds 1
$sampleMp4 = Join-Path $OutDir "stage1_sample.mp4"
ffmpeg -y -v error -t 8 -i $rtmp -c copy $sampleMp4
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels -of default=noprint_wrappers=1 $sampleMp4
Write-Host "--- volumedetect ---" -ForegroundColor Cyan
$vdOut = cmd /c "ffmpeg -hide_banner -i `"$sampleMp4`" -af volumedetect -f null NUL 2>&1"
$vdOut | Select-String "mean_volume|max_volume"

Write-Host "5. Chup 2 anh QA (giay 2 va giay 5)..." -ForegroundColor Cyan
ffmpeg -y -v error -ss 2 -i $sampleMp4 -frames:v 1 (Join-Path $OutDir "qa_frame_2s.png")
ffmpeg -y -v error -ss 5 -i $sampleMp4 -frames:v 1 (Join-Path $OutDir "qa_frame_5s.png")

Write-Host "6. Kiem tra VRAM khi dang phat..." -ForegroundColor Cyan
nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv,noheader
Write-Host "XONG! Xem anh QA tai: $OutDir" -ForegroundColor Green
