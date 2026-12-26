$ErrorActionPreference = 'Stop'

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$csFile    = Join-Path $scriptDir 'wasapi_capture.cs'
$serverPy  = Join-Path $scriptDir 'cast_server.py'

$binDir    = Join-Path $env:LOCALAPPDATA 'Resonix\bin'
$exeFile   = Join-Path $binDir 'wasapi_capture.exe'

$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) {
    Write-Host ''
    Write-Host '  Compiler C# bawaan Windows tidak ditemukan.' -ForegroundColor Red
    Write-Host ''
    Read-Host '  Enter untuk kembali'
    exit 1
}

$python = 'C:\Python314\python.exe'
if (-not (Test-Path $python)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source } else { $python = $null }
}
if (-not $python) {
    Write-Host ''
    Write-Host '  Python tidak ditemukan.' -ForegroundColor Red
    Write-Host ''
    Read-Host '  Enter untuk kembali'
    exit 1
}

$needBuild = -not (Test-Path $exeFile)
if (-not $needBuild) {
    $needBuild = (Get-Item $csFile).LastWriteTimeUtc -gt (Get-Item $exeFile).LastWriteTimeUtc
}

if ($needBuild) {
    if (-not (Test-Path $binDir)) {
        New-Item -ItemType Directory -Path $binDir -Force | Out-Null
    }
    Write-Host ''
    Write-Host '  RESONIX' -NoNewline -ForegroundColor Cyan
    Write-Host '  menyiapkan audio capture...' -ForegroundColor DarkGray
    & $csc /nologo /target:exe /optimize+ /unsafe /out:"$exeFile" "$csFile"
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $exeFile)) {
        Write-Host ''
        Write-Host '  Gagal menyiapkan wasapi_capture.exe.' -ForegroundColor Red
        Write-Host ''
        Read-Host '  Enter untuk kembali'
        exit 1
    }
    cls
}

& $python -u "$serverPy" --capture "$exeFile"
Write-Host ''
Read-Host '  Enter untuk kembali'
