$ErrorActionPreference = "Stop"

$LauncherDir = $PSScriptRoot
$Root = Split-Path -Parent $LauncherDir
$Csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$IconPath = Join-Path $LauncherDir "app.ico"
$IconPreview = Join-Path $LauncherDir "icon_preview.png"
$SrcPath = Join-Path $LauncherDir "Program.cs"
$ExePath = Join-Path $Root "AlphaBooksAILive.exe"

if (-not (Test-Path $Csc)) {
    throw "Khong tim thay trinh bien dich .NET tai $Csc"
}

Write-Host "[1/3] Tao icon ung dung da kich thuoc (16/32/48/256px)..." -ForegroundColor Cyan
Add-Type -AssemblyName System.Drawing

function New-RoundedRectPath([float]$x, [float]$y, [float]$w, [float]$h, [float]$r) {
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = $r * 2
    $path.AddArc($x, $y, $d, $d, 180, 90)
    $path.AddArc($x + $w - $d, $y, $d, $d, 270, 90)
    $path.AddArc($x + $w - $d, $y + $h - $d, $d, $d, 0, 90)
    $path.AddArc($x, $y + $h - $d, $d, $d, 90, 90)
    $path.CloseFigure()
    return $path
}

function New-AppIconBitmap([int]$size) {
    $bmp = New-Object System.Drawing.Bitmap($size, $size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $g.Clear([System.Drawing.Color]::Transparent)

    $pad = [float]($size * 0.06)
    $box = [float]($size - $pad * 2)
    $rad = [float]($size * 0.22)
    $bgPath = New-RoundedRectPath $pad $pad $box $box $rad
    $bgBrush = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        (New-Object System.Drawing.RectangleF($pad, $pad, $box, $box)),
        [System.Drawing.Color]::FromArgb(255, 15, 23, 42),
        [System.Drawing.Color]::FromArgb(255, 20, 46, 40),
        45.0
    )
    $g.FillPath($bgBrush, $bgPath)

    $borderPen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(140, 34, 197, 94), [float]([Math]::Max(1.0, $size * 0.025)))
    $g.DrawPath($borderPen, $bgPath)

    # Stylized open book emblem in crisp white + emerald spine
    $cx = [float]($size * 0.50)
    $cy = [float]($size * 0.55)
    $bw = [float]($size * 0.30)
    $bh = [float]($size * 0.24)
    $dip = [float]($size * 0.06)

    $leftPage = [System.Drawing.PointF[]]@(
        (New-Object System.Drawing.PointF($cx, ($cy - $bh * 0.45))),
        (New-Object System.Drawing.PointF(($cx - $bw), ($cy - $bh * 0.72))),
        (New-Object System.Drawing.PointF(($cx - $bw), ($cy + $bh * 0.52))),
        (New-Object System.Drawing.PointF($cx, ($cy + $bh * 0.78 + $dip * 0.2)))
    )
    $rightPage = [System.Drawing.PointF[]]@(
        (New-Object System.Drawing.PointF($cx, ($cy - $bh * 0.45))),
        (New-Object System.Drawing.PointF(($cx + $bw), ($cy - $bh * 0.72))),
        (New-Object System.Drawing.PointF(($cx + $bw), ($cy + $bh * 0.52))),
        (New-Object System.Drawing.PointF($cx, ($cy + $bh * 0.78 + $dip * 0.2)))
    )
    $whiteBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(245, 248, 250, 252))
    $mintBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 74, 222, 128))
    $g.FillPolygon($whiteBrush, $leftPage)
    $g.FillPolygon($mintBrush, $rightPage)

    $spinePen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(255, 15, 23, 42), [float]([Math]::Max(1.0, $size * 0.025)))
    $g.DrawLine($spinePen, $cx, ($cy - $bh * 0.45), $cx, ($cy + $bh * 0.80))

    # Broadcast signal arc above book
    $arcPen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(235, 34, 197, 94), [float]([Math]::Max(1.5, $size * 0.04)))
    $arcPen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
    $arcPen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
    $arcW = [float]($size * 0.30)
    $g.DrawArc($arcPen, ($cx - $arcW / 2), [float]($size * 0.22), $arcW, [float]($size * 0.18), 205, 130)

    # Coral-red LIVE indicator dot (top-right corner)
    $dotD = [float]($size * 0.20)
    $dotX = [float]($size * 0.72)
    $dotY = [float]($size * 0.10)
    $ringBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 15, 23, 42))
    $liveBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 239, 68, 68))
    $g.FillEllipse($ringBrush, ($dotX - $size * 0.02), ($dotY - $size * 0.02), ($dotD + $size * 0.04), ($dotD + $size * 0.04))
    $g.FillEllipse($liveBrush, $dotX, $dotY, $dotD, $dotD)

    $bgBrush.Dispose(); $borderPen.Dispose(); $whiteBrush.Dispose(); $mintBrush.Dispose(); $spinePen.Dispose(); $arcPen.Dispose(); $ringBrush.Dispose(); $liveBrush.Dispose(); $bgPath.Dispose(); $g.Dispose()
    return $bmp
}

$sizes = @(16, 32, 48, 256)
$pngBlobs = @()
foreach ($sz in $sizes) {
    $bmp = New-AppIconBitmap $sz
    if ($sz -eq 256) {
        $bmp.Save($IconPreview, [System.Drawing.Imaging.ImageFormat]::Png)
    }
    $ms = New-Object System.IO.MemoryStream
    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
    $pngBlobs += ,($ms.ToArray())
    $ms.Dispose()
    $bmp.Dispose()
}

# Write multi-size PNG-in-ICO header
$fs = New-Object System.IO.FileStream($IconPath, [System.IO.FileMode]::Create)
$bw = New-Object System.IO.BinaryWriter($fs)
$bw.Write([uint16]0) # reserved
$bw.Write([uint16]1) # ICO type
$bw.Write([uint16]$sizes.Count)

$offset = 6 + (16 * $sizes.Count)
for ($i = 0; $i -lt $sizes.Count; $i++) {
    $sz = $sizes[$i]
    $data = $pngBlobs[$i]
    $bw.Write([byte]($(if ($sz -ge 256) { 0 } else { $sz })))
    $bw.Write([byte]($(if ($sz -ge 256) { 0 } else { $sz })))
    $bw.Write([byte]0) # color count
    $bw.Write([byte]0) # reserved
    $bw.Write([uint16]1) # planes
    $bw.Write([uint16]32) # bit count
    $bw.Write([uint32]$data.Length)
    $bw.Write([uint32]$offset)
    $offset += $data.Length
}
foreach ($data in $pngBlobs) {
    $bw.Write($data)
}
$bw.Flush()
$bw.Close()
$fs.Close()

Write-Host "[2/3] Bien dich AlphaBooksAILive.exe..." -ForegroundColor Cyan
& $Csc /nologo /target:winexe /optimize+ /utf8output "/win32icon:$IconPath" "/out:$ExePath" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Net.Http.dll "$SrcPath"
if ($LASTEXITCODE -ne 0) {
    throw "Bien dich that bai (exit $LASTEXITCODE)"
}

Write-Host "[3/3] Tao shortcut ngoai Desktop..." -ForegroundColor Cyan
$Desktop = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $Desktop "Alpha Books AI Live.lnk"
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

public static class UnicodeShortcut {
    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    private class ShellLink {}

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    private interface IShellLinkW {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszFile, int cchMaxPath, IntPtr pfd, int fFlags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszName, int cchMaxName);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszDir, int cchMaxPath);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszArgs, int cchMaxPath);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        void GetHotkey(out short pwHotkey);
        void SetHotkey(short wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszIconPath, int cchIconPath, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, int dwReserved);
        void Resolve(IntPtr hwnd, int fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }

    public static void Create(string lnkPath, string targetPath, string workDir, string iconPath, int iconIndex, string desc) {
        IShellLinkW link = (IShellLinkW)new ShellLink();
        link.SetPath(targetPath);
        link.SetWorkingDirectory(workDir);
        link.SetIconLocation(iconPath, iconIndex);
        link.SetDescription(desc);
        ((IPersistFile)link).Save(lnkPath, false);
    }
}
'@
[UnicodeShortcut]::Create($ShortcutPath, $ExePath, $Root, $ExePath, 0, "Alpha Books AI Live Studio - Khoi dong 1 cham")

$fi = Get-Item $ExePath
Write-Host "XONG! $($fi.FullName) ($([math]::Round($fi.Length / 1KB, 1)) KB)" -ForegroundColor Green
Write-Host "Shortcut: $ShortcutPath" -ForegroundColor Green
