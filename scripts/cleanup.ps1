param(
    [switch]$Restore
)

$ErrorActionPreference = 'Continue'

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    if ($Restore) { $argList += ' -Restore' }
    Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -Verb RunAs
    exit
}

Write-Host ''
Write-Host '  RESONIX' -NoNewline -ForegroundColor Cyan
if ($Restore) {
    Write-Host '  pulihkan output & input' -ForegroundColor DarkGray
} else {
    Write-Host '  rapikan output & input' -ForegroundColor DarkGray
}
Write-Host ''

# Simpan hanya 1 jalur utama Output (out1) & 1 jalur utama Input (in1).
# Jalur tambahan out2..out8 dan in2..in8 dinonaktifkan (aman dipulihkan lewat -Restore).
$groups = @(
    @{
        Flow     = 'Render'
        Prefix   = '{0.0.0.00000000}'
        Label    = 'Output'
        PinRegex = 'vbvoicemeetervaio2023_out([2-8])_'
        KeepNote = 'out1 (Voicemeeter Input)'
    },
    @{
        Flow     = 'Capture'
        Prefix   = '{0.0.1.00000000}'
        Label    = 'Input'
        PinRegex = 'vbvoicemeetervaio2023_in([2-8])_'
        KeepNote = 'in1 (Voicemeeter Out 1)'
    }
)

$totalChanged = 0

foreach ($grp in $groups) {
    Write-Host "  $($grp.Label)  " -NoNewline -ForegroundColor White
    Write-Host "(sisakan $($grp.KeepNote))" -ForegroundColor DarkGray

    $basePath = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\$($grp.Flow)"
    $items = Get-ChildItem $basePath -ErrorAction SilentlyContinue | ForEach-Object {
        $pPath = Join-Path $_.PSPath 'Properties'
        if (-not (Test-Path $pPath)) { return }
        $p = Get-ItemProperty $pPath -ErrorAction SilentlyContinue
        $drv = $p.'{b3f8fa53-0004-438e-9003-51a46e139bfc},6'
        $pin = "$($p.'{233164c8-1b2c-4c7d-bc68-b671687a2567},1')"
        if ($drv -eq 'VB-Audio Voicemeeter VAIO' -and $pin -match $grp.PinRegex) {
            [PSCustomObject]@{
                Ch         = [int]$Matches[1]
                Name       = $p.'{a45c254e-df1c-4efd-8020-67d146a850e0},2'
                Guid       = $_.PSChildName
                InstanceId = "SWD\MMDEVAPI\$($grp.Prefix).$($_.PSChildName)"
            }
        }
    } | Sort-Object Ch

    foreach ($it in $items) {
        try {
            if ($Restore) {
                Enable-PnpDevice -InstanceId $it.InstanceId -Confirm:$false -ErrorAction Stop
                Write-Host "    + $($grp.Label) $($it.Ch)  $($it.Name)" -ForegroundColor Green
            } else {
                Disable-PnpDevice -InstanceId $it.InstanceId -Confirm:$false -ErrorAction Stop
                Write-Host "    - $($grp.Label) $($it.Ch)  $($it.Name)" -ForegroundColor Yellow
            }
            $totalChanged++
        } catch {
            Write-Host "    ! $($grp.Label) $($it.Ch)  $($_.Exception.Message)" -ForegroundColor Red
        }
    }

    if (-not $items) {
        Write-Host '    (tidak ditemukan)' -ForegroundColor DarkGray
    }
    Write-Host ''
}

if ($totalChanged -eq 0) {
    Write-Host '  Tidak ada jalur tambahan yang diubah.' -ForegroundColor DarkGray
} else {
    Write-Host "  Selesai ($totalChanged jalur diperbarui)." -ForegroundColor Green
    Write-Host '  Tutup lalu buka ulang Settings > Sound untuk melihat daftar tunggal.' -ForegroundColor DarkGray
}
Write-Host ''
Read-Host '  Enter untuk tutup'
