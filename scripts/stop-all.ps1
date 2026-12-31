$Root = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $Root "logs\stage2-pids.json"

if (Test-Path $PidFile) {
    $pids = Get-Content $PidFile -Raw | ConvertFrom-Json
    foreach ($name in @("watchdog", "brain")) {
        $procId = $pids.$name
        if ($procId) {
            Write-Host "Dang dung $name (PID $procId)..."
            cmd /c "taskkill /F /T /PID $procId >nul 2>&1" | Out-Null
        }
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

# Clean up any leftover python listener on port 8090
$lines = netstat -ano | Select-String ":8090\s+.*LISTENING\s+(\d+)$"
foreach ($line in $lines) {
    if ($line.Matches.Count -gt 0) {
        $ownerPid = [int]$line.Matches[0].Groups[1].Value
        $proc = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -in @("python", "python3")) {
            cmd /c "taskkill /F /T /PID $ownerPid >nul 2>&1" | Out-Null
        }
    }
}

& (Join-Path $PSScriptRoot "stop-stage1.ps1")
Write-Host "Da tat sach toan bo Chang 1 + Chang 2." -ForegroundColor Green
