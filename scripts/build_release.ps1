$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$Gpp = 'D:\Programs\WinLibs\mingw64\bin\g++.exe'
$Windres = 'D:\Programs\WinLibs\mingw64\bin\windres.exe'
$Iscc = 'C:\Users\bagus\AppData\Local\Programs\Inno Setup 6\ISCC.exe'
$BinDir = Join-Path $Root 'bin'
$DistDir = Join-Path $Root 'dist'
$LocalBinDir = Join-Path $env:LOCALAPPDATA 'Resonix\bin'

if (-not (Test-Path $Gpp)) { throw "g++.exe tidak ditemukan: $Gpp" }
if (-not (Test-Path $Windres)) { throw "windres.exe tidak ditemukan: $Windres" }
if (-not (Test-Path $Iscc)) { throw "ISCC.exe tidak ditemukan: $Iscc" }

New-Item -ItemType Directory -Force -Path $BinDir, $DistDir, $LocalBinDir | Out-Null

# Stop running binaries only if present so output files are unlocked
foreach ($procName in @('Resonix', 'wasapi_capture', 'resonix_engine')) {
    Get-Process -Name $procName -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Milliseconds 350

Write-Host '[1/4] Compiling bin\wasapi_capture.exe (C++20 MMCSS)...'
$CapOut = Join-Path $BinDir 'wasapi_capture.exe'
$CapSrc = Join-Path $Root 'native\wasapi_capture.cpp'
& $Gpp -O3 -std=c++20 -static -static-libgcc -static-libstdc++ -Wall -Wextra $CapSrc -o $CapOut -lole32 -luuid -lavrt -lwinmm -lksuser
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $CapOut)) { throw 'Gagal compile native\wasapi_capture.cpp' }
Copy-Item -Path $CapOut -Destination (Join-Path $LocalBinDir 'wasapi_capture.exe') -Force

Write-Host '[2/4] Building bin\resonix_engine.exe (Rust Zero-GC LTO)...'
$EngineDir = Join-Path $Root 'engine'
Push-Location $EngineDir
try {
    & cargo build --release
    if ($LASTEXITCODE -ne 0) { throw 'Gagal build Rust resonix_engine' }
} finally {
    Pop-Location
}
$EngBuilt = Join-Path $EngineDir 'target\release\resonix_engine.exe'
$EngOut = Join-Path $BinDir 'resonix_engine.exe'
if (-not (Test-Path $EngBuilt)) { throw "Binary Rust tidak ditemukan: $EngBuilt" }
Copy-Item -Path $EngBuilt -Destination $EngOut -Force

Write-Host '[3/4] Compiling Resonix.exe (C++20 Win32 Launcher)...'
$LauncherDir = Join-Path $Root 'launcher'
$RcFile = Join-Path $LauncherDir 'ResonixLauncher.rc'
$ResFile = Join-Path $LauncherDir 'ResonixLauncher.res'
$LauncherSrc = Join-Path $LauncherDir 'ResonixLauncher.cpp'
$LauncherOut = Join-Path $Root 'Resonix.exe'
& $Windres $RcFile -O coff -o $ResFile
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $ResFile)) { throw 'Gagal compile ResonixLauncher.rc' }
& $Gpp -O2 -std=c++20 -mwindows -municode -static -static-libgcc -static-libstdc++ $LauncherSrc $ResFile -o $LauncherOut -lshell32 -ladvapi32 -luser32
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $LauncherOut)) { throw 'Gagal compile ResonixLauncher.cpp' }

Write-Host '[4/4] Compiling dist\ResonixSetup.exe (Inno Setup 6)...'
$IssPath = Join-Path $Root 'installer\Resonix.iss'
& $Iscc $IssPath
if ($LASTEXITCODE -ne 0) { throw "ISCC.exe gagal dengan kode $LASTEXITCODE" }

$SetupExe = Join-Path $DistDir 'ResonixSetup.exe'
if (-not (Test-Path $SetupExe)) { throw 'ResonixSetup.exe tidak terbentuk.' }

Write-Host ''
foreach ($f in @($CapOut, $EngOut, $LauncherOut, $SetupExe)) {
    $sz = [math]::Round((Get-Item $f).Length / 1KB, 1)
    Write-Host "  OK  $f  ($sz KB)"
}
exit 0
