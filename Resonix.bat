@echo off
chcp 65001 >nul
title Resonix
set "ROOT=%~dp0"

:menu
cls
powershell -NoProfile -Command ^
  "Write-Host ''; " ^
  "Write-Host '  RESONIX' -NoNewline -ForegroundColor Cyan; Write-Host '  audio bridge' -ForegroundColor DarkGray; " ^
  "Write-Host ''; " ^
  "Write-Host '  [1] ' -NoNewline -ForegroundColor Cyan;   Write-Host 'Bluetooth         ' -NoNewline -ForegroundColor White; Write-Host 'HP ke laptop (native)' -ForegroundColor DarkGray; " ^
  "Write-Host '  [2] ' -NoNewline -ForegroundColor Cyan;   Write-Host 'Hotspot / Wi-Fi   ' -NoNewline -ForegroundColor White; Write-Host 'HP ke laptop (5 GHz auto)' -ForegroundColor DarkGray; " ^
  "Write-Host '  [3] ' -NoNewline -ForegroundColor Cyan;   Write-Host 'Pair nirkabel     ' -NoNewline -ForegroundColor White; Write-Host 'kode 6 digit tanpa kabel' -ForegroundColor DarkGray; " ^
  "Write-Host '  [4] ' -NoNewline -ForegroundColor Green;  Write-Host 'Laptop -> HP (QR) ' -NoNewline -ForegroundColor White; Write-Host 'HP jadi speaker laptop (scan QR)' -ForegroundColor DarkGray; " ^
  "Write-Host '  [5] ' -NoNewline -ForegroundColor Magenta; Write-Host 'Multi-output      ' -NoNewline -ForegroundColor White; Write-Host 'TWS + headset kabel' -ForegroundColor DarkGray; " ^
  "Write-Host '  [6] ' -NoNewline -ForegroundColor DarkCyan; Write-Host 'Rapikan sound     ' -NoNewline -ForegroundColor Gray;  Write-Host 'sisakan 1 output & 1 input VAIO' -ForegroundColor DarkGray; " ^
  "Write-Host '  [7] ' -NoNewline -ForegroundColor DarkCyan; Write-Host 'Pulihkan sound    ' -NoNewline -ForegroundColor Gray;  Write-Host 'aktifkan lagi 7 output & 7 input' -ForegroundColor DarkGray; " ^
  "Write-Host '  [0] ' -NoNewline -ForegroundColor DarkGray; Write-Host 'Keluar' -ForegroundColor DarkGray; " ^
  "Write-Host ''"

set "pick="
set /p "pick=  > "

if "%pick%"=="1" goto bt
if "%pick%"=="2" goto wifi
if "%pick%"=="3" goto pair
if "%pick%"=="4" goto cast
if "%pick%"=="5" goto multi
if "%pick%"=="6" goto clean
if "%pick%"=="7" goto restore
if "%pick%"=="0" exit /b
goto menu

:bt
start shell:AppsFolder\55746MarkSmirnov.BluetoothAudioReveicer_xwrbx6997tsfc!App
exit /b

:wifi
cls
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%scripts\wireless.ps1" -Mode connect
goto menu

:pair
cls
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%scripts\wireless.ps1" -Mode pair
goto menu

:cast
cls
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%scripts\cast.ps1"
goto menu

:multi
cls
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%scripts\multi.ps1"
goto menu

:clean
cls
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%scripts\cleanup.ps1"
goto menu

:restore
cls
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%scripts\cleanup.ps1" -Restore
goto menu
