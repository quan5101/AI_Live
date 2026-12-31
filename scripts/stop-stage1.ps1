$Root = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $Root "logs\stage1-pids.json"

if (Test-Path $PidFile) {
    $pids = Get-Content $PidFile -Raw | ConvertFrom-Json
    foreach ($name in @("livetalking", "tts", "mediamtx")) {
        $procId = $pids.$name
        if ($procId) {
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($proc) {
                Write-Host "Dang dung $name (PID $procId)..."
                cmd /c "taskkill /F /T /PID $procId >nul 2>&1" | Out-Null
            }
        }
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

# Clean up any leftover python.exe / mediamtx.exe listeners on ports 8010, 8080, 1935
$ports = @(8010, 8080, 1935)
$seen = @{}
foreach ($port in $ports) {
    $lines = netstat -ano | Select-String ":$port\s+.*LISTENING\s+(\d+)$"
    foreach ($line in $lines) {
        if ($line.Matches.Count -gt 0) {
            $ownerPid = [int]$line.Matches[0].Groups[1].Value
            if ($ownerPid -gt 0 -and -not $seen.ContainsKey($ownerPid)) {
                $seen[$ownerPid] = $true
                $proc = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
                if ($proc -and $proc.ProcessName -in @("python", "python3", "mediamtx")) {
                    Write-Host "Dang don tien trinh sot $($proc.ProcessName) (PID $ownerPid, cong $port)..."
                    cmd /c "taskkill /F /T /PID $ownerPid >nul 2>&1" | Out-Null
                }
            }
        }
    }
}

Write-Host "Da dung xong cac tien trinh Chang 1." -ForegroundColor Green
