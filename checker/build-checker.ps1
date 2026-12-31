$ErrorActionPreference = "Stop"

$CheckerDir = $PSScriptRoot
$Root = Split-Path -Parent $CheckerDir
$Csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$SrcPath = Join-Path $CheckerDir "Program.cs"
$ExePath = Join-Path $Root "KiemTraCauHinhAILive.exe"
$IconPath = Join-Path $Root "launcher\app.ico"

if (-not (Test-Path $Csc)) {
    throw "Khong tim thay trinh bien dich .NET tai $Csc"
}

$cscArgs = @(
    "/nologo",
    "/target:winexe",
    "/optimize+",
    "/out:$ExePath",
    "/reference:System.dll,System.Drawing.dll,System.Windows.Forms.dll"
)
if (Test-Path $IconPath) {
    $cscArgs += "/win32icon:$IconPath"
}
$cscArgs += $SrcPath

& $Csc @cscArgs
if ($LASTEXITCODE -ne 0) {
    throw "Bien dich that bai (exit $LASTEXITCODE)"
}

$sizeKb = [Math]::Round((Get-Item $ExePath).Length / 1024, 1)
Write-Host "BUILD_OK $ExePath ($sizeKb KB)" -ForegroundColor Green
