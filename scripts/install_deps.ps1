param(
    [switch]$FFmpeg,
    [switch]$MediaMTX,
    [switch]$Scrcpy,
    [switch]$Voicemeeter,
    [switch]$SonoBus,
    [switch]$NoPause
)

$ErrorActionPreference = 'Continue'

function Find-InWinGet {
    param([string]$FileName)
    $cmd = Get-Command $FileName -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $pkgRoot = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (-not (Test-Path $pkgRoot)) { return $null }
    $hit = Get-ChildItem -Path $pkgRoot -Filter $FileName -Recurse -File -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { return $hit.FullName }
    return $null
}

function Test-SonoBus {
    $cands = @(
        (Join-Path $env:ProgramFiles 'SonoBus\SonoBus.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'SonoBus\SonoBus.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\SonoBus\SonoBus.exe')
    )
    foreach ($c in $cands) {
        if ($c -and (Test-Path $c)) { return $true }
    }
    return [bool](Get-Command 'SonoBus.exe' -ErrorAction SilentlyContinue)
}

function Test-Voicemeeter {
    return (Test-Path 'C:\Program Files (x86)\VB\Voicemeeter\voicemeeter8x64.exe') -or (Test-Path 'C:\Program Files (x86)\VB\Voicemeeter\voicemeeter8.exe')
}

function Install-WingetPkg {
    param([string]$Label, [string]$Id)
    $winget = Get-Command 'winget' -ErrorAction SilentlyContinue
    if (-not $winget) {
        Write-Host "  [!] winget tidak tersedia; lewati $Label" -ForegroundColor Yellow
        return
    }
    Write-Host "  [+] Memasang $Label ($Id)..." -ForegroundColor Cyan
    & winget install --id $Id -e --accept-package-agreements --accept-source-agreements --silent
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  [OK] $Label selesai dipasang." -ForegroundColor Green
    } else {
        Write-Host "  [!] $Label selesai dengan kode $LASTEXITCODE (bisa dipasang ulang dari menu Setup)." -ForegroundColor Yellow
    }
}

Write-Host ''
Write-Host '  RESONIX Setup - Memeriksa komponen yang dipilih...' -ForegroundColor White
Write-Host ''

if ($FFmpeg) {
    if (Find-InWinGet 'ffmpeg.exe') {
        Write-Host '  [OK] FFmpeg sudah terpasang.' -ForegroundColor Green
    } else {
        Install-WingetPkg 'FFmpeg' 'Gyan.FFmpeg'
    }
}

if ($MediaMTX) {
    if (Find-InWinGet 'mediamtx.exe') {
        Write-Host '  [OK] MediaMTX sudah terpasang.' -ForegroundColor Green
    } else {
        Install-WingetPkg 'MediaMTX' 'bluenviron.mediamtx'
    }
}

if ($Scrcpy) {
    if ((Find-InWinGet 'scrcpy.exe') -and (Find-InWinGet 'adb.exe')) {
        Write-Host '  [OK] ADB & scrcpy sudah terpasang.' -ForegroundColor Green
    } else {
        Install-WingetPkg 'ADB & scrcpy' 'Genymobile.scrcpy'
    }
}

if ($Voicemeeter) {
    if (Test-Voicemeeter) {
        Write-Host '  [OK] Voicemeeter Potato sudah terpasang.' -ForegroundColor Green
    } else {
        Install-WingetPkg 'Voicemeeter Potato' 'VB-Audio.Voicemeeter.Potato'
    }
}

if ($SonoBus) {
    if (Test-SonoBus) {
        Write-Host '  [OK] SonoBus sudah terpasang.' -ForegroundColor Green
    } else {
        Install-WingetPkg 'SonoBus' 'Sonosaurus.SonoBus'
    }
}

Write-Host ''
Write-Host '  Pemeriksaan komponen selesai.' -ForegroundColor Green
if (-not $NoPause) {
    Start-Sleep -Seconds 2
}
exit 0
