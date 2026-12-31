@echo off
chcp 65001 >nul
title Cai Dat Shopee Vid AI (Alpha Books AI Live) - Lan Dau
echo ============================================================
echo   CAI DAT TU DONG SHOPEE VID AI (DOC THONG SO MAY & TOI UU)
echo ============================================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-machine.ps1"
if errorlevel 1 (
    echo.
    echo [LOI] Qua trinh cai dat gap su co. Vui long xem thong bao phia tren.
    pause
    exit /b 1
)
echo.
echo ============================================================
echo   CAI DAT HOAN TAT! Bam AlphaBooksAILive.exe hoac LIVE_AI.bat
echo ============================================================
pause
