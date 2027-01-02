$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$Csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$Iscc = 'C:\Users\bagus\AppData\Local\Programs\Inno Setup 6\ISCC.exe'
$BinDir = Join-Path $Root 'bin'
$DistDir = Join-Path $Root 'dist'
$LocalBinDir = Join-Path $env:LOCALAPPDATA 'Resonix\bin'
$IconPath = Join-Path $Root 'assets\resonix_nb_max.ico'

if (-not (Test-Path $Csc)) { throw "csc.exe tidak ditemukan: $Csc" }
if (-not (Test-Path $Iscc)) { throw "ISCC.exe tidak ditemukan: $Iscc" }

New-Item -ItemType Directory -Force -Path $BinDir, $DistDir, $LocalBinDir | Out-Null

# Stop running binaries only if present so output files are unlocked
foreach ($procName in @('Resonix', 'wasapi_capture')) {
    Get-Process -Name $procName -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Milliseconds 300

Write-Host '[1/3] Compiling bin\wasapi_capture.exe ...'
$CapOut = Join-Path $BinDir 'wasapi_capture.exe'
$CapSrc = Join-Path $Root 'scripts\wasapi_capture.cs'
& $Csc /nologo /target:exe /optimize+ /unsafe "/out:$CapOut" $CapSrc
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $CapOut)) { throw 'Gagal compile wasapi_capture.cs' }
Copy-Item -Path $CapOut -Destination (Join-Path $LocalBinDir 'wasapi_capture.exe') -Force

Write-Host '[2/3] Compiling Resonix.exe (WinExe) ...'
$LauncherOut = Join-Path $Root 'Resonix.exe'
$LauncherSrc = Join-Path $Root 'launcher\ResonixLauncher.cs'
& $Csc /nologo /target:winexe /optimize+ "/win32icon:$IconPath" /r:System.Windows.Forms.dll "/out:$LauncherOut" $LauncherSrc
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $LauncherOut)) { throw 'Gagal compile ResonixLauncher.cs' }

Write-Host '[3/3] Compiling dist\ResonixSetup.exe (Inno Setup 6) ...'
$IssPath = Join-Path $Root 'installer\Resonix.iss'
& $Iscc $IssPath
if ($LASTEXITCODE -ne 0) { throw "ISCC.exe gagal dengan kode $LASTEXITCODE" }

$SetupExe = Join-Path $DistDir 'ResonixSetup.exe'
if (-not (Test-Path $SetupExe)) { throw 'ResonixSetup.exe tidak terbentuk.' }

Write-Host ''
foreach ($f in @($CapOut, $LauncherOut, $SetupExe)) {
    $sz = [math]::Round((Get-Item $f).Length / 1KB, 1)
    Write-Host "  OK  $f  ($sz KB)"
}
exit 0
