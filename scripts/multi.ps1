$ErrorActionPreference = 'SilentlyContinue'

$vmDir = 'C:\Program Files (x86)\VB\Voicemeeter'
$candidates = @(
    @{ Path = Join-Path $vmDir 'voicemeeter8x64.exe';     Name = 'Voicemeeter Potato (A1-A5)' },
    @{ Path = Join-Path $vmDir 'voicemeeter8.exe';        Name = 'Voicemeeter Potato (A1-A5)' },
    @{ Path = Join-Path $vmDir 'voicemeeterpro_x64.exe';  Name = 'Voicemeeter Banana (A1-A3)' },
    @{ Path = Join-Path $vmDir 'voicemeeterpro.exe';      Name = 'Voicemeeter Banana (A1-A3)' }
)

$vm = $candidates | Where-Object { Test-Path $_.Path } | Select-Object -First 1

Write-Host ''
Write-Host '  RESONIX' -NoNewline -ForegroundColor Cyan
Write-Host '  multi-output' -ForegroundColor DarkGray
Write-Host ''

if (-not $vm) {
    Write-Host '  Voicemeeter belum terpasang.' -ForegroundColor Yellow
    Write-Host ''
    Read-Host '  Enter untuk kembali'
    exit 1
}

Start-Process -FilePath $vm.Path
Write-Host "  Membuka $($vm.Name)" -ForegroundColor Green
Write-Host ''
Write-Host '  Windows Output  ›  Voicemeeter Input' -ForegroundColor DarkGray
Write-Host '  A1              ›  TWS Bluetooth (mode MME)' -ForegroundColor DarkGray
Write-Host '  A2-A5           ›  Headset kabel / speaker lain' -ForegroundColor DarkGray
Write-Host '  Kolom VAIO      ›  nyalakan hijau A1, A2, dst' -ForegroundColor DarkGray
Write-Host '  Sinkron delay   ›  System Settings > Delay kabel 120-200 ms' -ForegroundColor DarkGray
Write-Host ''
Read-Host '  Enter untuk kembali'
