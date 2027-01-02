$ErrorActionPreference = 'Stop'

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir   = Split-Path -Parent $scriptDir
$cppFile   = Join-Path $rootDir 'native\wasapi_capture.cpp'
$serverPy  = Join-Path $scriptDir 'cast_server.py'
$engineExe = Join-Path $rootDir 'bin\resonix_engine.exe'
$exeFile   = Join-Path $rootDir 'bin\wasapi_capture.exe'

if (-not (Test-Path $exeFile)) {
    $gpp = 'D:\Programs\WinLibs\mingw64\bin\g++.exe'
    if (-not (Test-Path $gpp)) {
        Write-Host '  g++.exe tidak ditemukan untuk kompilasi wasapi_capture.cpp.' -ForegroundColor Red
        exit 1
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $exeFile) | Out-Null
    & $gpp -O3 -std=c++20 -static -static-libgcc -static-libstdc++ $cppFile -o $exeFile -lole32 -luuid -lavrt -lwinmm -lksuser
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $exeFile)) {
        Write-Host '  Gagal menyiapkan wasapi_capture.exe.' -ForegroundColor Red
        exit 1
    }
}

if (Test-Path $engineExe) {
    & $engineExe --capture "$exeFile" --assets (Join-Path $rootDir 'assets')
} else {
    $python = 'C:\Python314\python.exe'
    if (-not (Test-Path $python)) { $python = (Get-Command python).Source }
    & $python -u "$serverPy" --capture "$exeFile"
}
Write-Host ''
Read-Host '  Enter untuk kembali'
