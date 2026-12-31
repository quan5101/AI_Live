param(
    [Parameter(Mandatory = $true)]
    [string]$Text,
    [switch]$Interrupt
)

$payload = @{
    text      = $Text
    type      = "echo"
    interrupt = [bool]$Interrupt
    sessionid = "0"
} | ConvertTo-Json -Compress

$bytes = [System.Text.Encoding]::UTF8.GetBytes($payload)
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$res = Invoke-RestMethod -Uri "http://127.0.0.1:8010/human" -Method Post -ContentType "application/json; charset=utf-8" -Body $bytes -TimeoutSec 30
$sw.Stop()
Write-Host "Gui thanh cong trong $([math]::Round($sw.Elapsed.TotalMilliseconds, 1)) ms | resp=$($res | ConvertTo-Json -Compress)" -ForegroundColor Green
