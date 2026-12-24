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

$targets = @(
    'Voicemeeter AUX Input',
    'Voicemeeter In 1',
    'Voicemeeter In 2',
    'Voicemeeter In 3',
    'Voicemeeter In 4',
    'Voicemeeter In 5',
    'Voicemeeter VAIO3 Input'
)

Write-Host ''
Write-Host '  RESONIX' -NoNewline -ForegroundColor Cyan
if ($Restore) {
    Write-Host '  pulihkan output' -ForegroundColor DarkGray
} else {
    Write-Host '  rapikan output' -ForegroundColor DarkGray
}
Write-Host ''

$renderPath = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render'
$count = 0
Get-ChildItem $renderPath | ForEach-Object {
    $propsPath = Join-Path $_.PSPath 'Properties'
    if (-not (Test-Path $propsPath)) { return }
    $p = Get-ItemProperty $propsPath -ErrorAction SilentlyContinue
    $name = $p.'{a45c254e-df1c-4efd-8020-67d146a850e0},2'
    $drv  = $p.'{b3f8fa53-0004-438e-9003-51a46e139bfc},6'

    if ($drv -eq 'VB-Audio Voicemeeter VAIO' -and $targets -contains $name -and $name -ne 'Voicemeeter Input') {
        $instanceId = "SWD\MMDEVAPI\{0.0.0.00000000}.$($_.PSChildName)"
        try {
            if ($Restore) {
                Enable-PnpDevice -InstanceId $instanceId -Confirm:$false -ErrorAction Stop
                Write-Host "  + $name" -ForegroundColor Green
            } else {
                Disable-PnpDevice -InstanceId $instanceId -Confirm:$false -ErrorAction Stop
                Write-Host "  - $name" -ForegroundColor Yellow
            }
            $count++
        } catch {
            Write-Host "  ! $name ($($_.Exception.Message))" -ForegroundColor Red
        }
    }
}

Write-Host ''
if ($count -eq 0) {
    Write-Host '  Belum ada jalur virtual aktif (restart laptop dulu jika baru install).' -ForegroundColor DarkGray
} else {
    Write-Host "  Selesai ($count jalur). Buka ulang Settings > Sound." -ForegroundColor Green
}
Write-Host ''
Read-Host '  Enter untuk tutup'
