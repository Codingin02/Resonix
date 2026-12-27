param(
    [switch]$Restore,
    [switch]$NoPause,
    [switch]$EnablePnpOnly,
    [switch]$SkipElevation
)

$ErrorActionPreference = 'Continue'
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

# Mode khusus (elevated) untuk memulihkan perangkat PnP Voicemeeter yang Error / CM_PROB_DISABLED
if ($EnablePnpOnly) {
    $errDevs = Get-PnpDevice -Class AudioEndpoint -ErrorAction SilentlyContinue |
        Where-Object { $_.FriendlyName -match 'Voicemeeter|VB-Audio' -and $_.Status -eq 'Error' }
    foreach ($d in $errDevs) {
        try {
            Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false -ErrorAction Stop | Out-Null
            Write-Host "    + PnP OK  $($d.FriendlyName)" -ForegroundColor Green
        } catch {
            Write-Host "    ! PnP gagal  $($d.FriendlyName): $($_.Exception.Message)" -ForegroundColor Red
        }
    }
    if (-not $NoPause) {
        Read-Host '  Enter untuk tutup'
    }
    exit 0
}

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

namespace ResonixAudio {
    [ComImport, Guid("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")]
    internal class PolicyConfigClient {}

    [ComImport, Guid("F8679F50-850A-41CF-9C72-430F290290C8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IPolicyConfig {
        [PreserveSig] int GetMixFormat(string pszDeviceName, IntPtr ppFormat);
        [PreserveSig] int GetDeviceFormat(string pszDeviceName, bool bDefault, IntPtr ppFormat);
        [PreserveSig] int ResetDeviceFormat(string pszDeviceName);
        [PreserveSig] int SetDeviceFormat(string pszDeviceName, IntPtr pEndpointFormat, IntPtr MixFormat);
        [PreserveSig] int GetProcessingPeriod(string pszDeviceName, bool bDefault, IntPtr pmftDefaultPeriod, IntPtr pmftMinimumPeriod);
        [PreserveSig] int SetProcessingPeriod(string pszDeviceName, IntPtr pmftPeriod);
        [PreserveSig] int GetShareMode(string pszDeviceName, IntPtr pMode);
        [PreserveSig] int SetShareMode(string pszDeviceName, IntPtr mode);
        [PreserveSig] int GetPropertyValue(string pszDeviceName, bool bFxStore, IntPtr key, IntPtr pv);
        [PreserveSig] int SetPropertyValue(string pszDeviceName, bool bFxStore, IntPtr key, IntPtr pv);
        [PreserveSig] int SetDefaultEndpoint(string pszDeviceName, int role);
        [PreserveSig] int SetEndpointVisibility(string pszDeviceName, int bVisible);
    }

    public static class EndpointManager {
        public static int SetVisibility(string endpointId, bool visible) {
            var client = (IPolicyConfig)new PolicyConfigClient();
            return client.SetEndpointVisibility(endpointId, visible ? 1 : 0);
        }
    }
}
"@ -ErrorAction Stop

Write-Host ''
Write-Host '  RESONIX' -NoNewline -ForegroundColor Cyan
if ($Restore) {
    Write-Host '  pulihkan output & input' -ForegroundColor DarkGray
} else {
    Write-Host '  rapikan output & input' -ForegroundColor DarkGray
}
Write-Host ''

# Pada driver unified 8-kanal VB-Audio Voicemeeter VAIO (Potato/Banana):
#   Pin 6 (out6) = Voicemeeter Input utama (VAIO Strip 5)
#   Pin 6 (in6)  = Voicemeeter Out B1 utama (Bus B1)
#   Pin 1..5     = slot VAIO Extension (diam jika ekstensi tidak dipakai)
#   Pin 7..8     = AUX & VAIO3
$groups = @(
    @{
        Flow     = 'Render'
        Prefix   = '{0.0.0.00000000}'
        Label    = 'Output'
        PinRegex = 'vbvoicemeetervaio2023_out([1-8])_'
        KeepCh   = 6
        KeepNote = 'out6 (Voicemeeter Input utama)'
    },
    @{
        Flow     = 'Capture'
        Prefix   = '{0.0.1.00000000}'
        Label    = 'Input'
        PinRegex = 'vbvoicemeetervaio2023_in([1-8])_'
        KeepCh   = 6
        KeepNote = 'in6 (Voicemeeter Out B1 utama)'
    }
)

$totalChanged = 0

foreach ($grp in $groups) {
    Write-Host "  $($grp.Label)  " -NoNewline -ForegroundColor White
    Write-Host "(simpan $($grp.KeepNote))" -ForegroundColor DarkGray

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
                EndpointId = "$($grp.Prefix).$($_.PSChildName)"
                InstanceId = "SWD\MMDEVAPI\$($grp.Prefix).$($_.PSChildName)"
            }
        }
    } | Sort-Object Ch

    foreach ($it in $items) {
        $visible = [bool]($Restore -or ($it.Ch -eq $grp.KeepCh))
        $hr = [ResonixAudio.EndpointManager]::SetVisibility($it.EndpointId, $visible)
        if ($hr -eq 0) {
            if ($it.Ch -eq $grp.KeepCh -and -not $Restore) {
                Write-Host "    = $($grp.Label) $($it.Ch)  $($it.Name) (AKTIF)" -ForegroundColor Cyan
            } elseif ($visible) {
                Write-Host "    + $($grp.Label) $($it.Ch)  $($it.Name)" -ForegroundColor Green
            } else {
                Write-Host "    - $($grp.Label) $($it.Ch)  $($it.Name)" -ForegroundColor Yellow
            }
            $totalChanged++
        } else {
            Write-Host "    ! $($grp.Label) $($it.Ch)  HRESULT=0x$('{0:X8}' -f $hr)" -ForegroundColor Red
        }
    }

    if (-not $items) {
        Write-Host '    (tidak ditemukan)' -ForegroundColor DarkGray
    }
    Write-Host ''
}

# Cek & pulihkan perangkat PnP Voicemeeter yang masih Error / CM_PROB_DISABLED (sisa skrip lama)
$errPnp = @(Get-PnpDevice -Class AudioEndpoint -ErrorAction SilentlyContinue |
    Where-Object { $_.FriendlyName -match 'Voicemeeter|VB-Audio' -and $_.Status -eq 'Error' })

if ($errPnp.Count -gt 0) {
    if ($isAdmin) {
        Write-Host '  Memulihkan perangkat PnP yang sebelumnya dinonaktifkan...' -ForegroundColor Cyan
        foreach ($d in $errPnp) {
            try {
                Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false -ErrorAction Stop | Out-Null
                Write-Host "    + PnP OK  $($d.FriendlyName)" -ForegroundColor Green
            } catch {
                Write-Host "    ! PnP gagal  $($d.FriendlyName): $($_.Exception.Message)" -ForegroundColor Red
            }
        }
        Write-Host ''
    } elseif ($SkipElevation) {
        Write-Host "  Perlu pemulihan PnP 1x ($($errPnp.Count) perangkat masih Error / CM_PROB_DISABLED)." -ForegroundColor Yellow
        foreach ($d in $errPnp) {
            Write-Host "    ! $($d.FriendlyName) ($($d.InstanceId))" -ForegroundColor Yellow
        }
        Write-Host ''
    } else {
        Write-Host "  Memulihkan perangkat PnP yang sebelumnya dinonaktifkan ($($errPnp.Count) perangkat, butuh UAC 1x)..." -ForegroundColor Yellow
        try {
            Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -EnablePnpOnly -NoPause"
            $remaining = @(Get-PnpDevice -Class AudioEndpoint -ErrorAction SilentlyContinue |
                Where-Object { $_.FriendlyName -match 'Voicemeeter|VB-Audio' -and $_.Status -eq 'Error' })
            if ($remaining.Count -eq 0) {
                Write-Host '    + Semua perangkat PnP Voicemeeter sudah pulih (OK).' -ForegroundColor Green
            } else {
                Write-Host "    ! Masih ada $($remaining.Count) perangkat PnP Error." -ForegroundColor Red
            }
        } catch {
            Write-Host "    ! UAC dibatalkan atau gagal: $($_.Exception.Message)" -ForegroundColor Red
        }
        Write-Host ''
    }
}

if ($totalChanged -eq 0) {
    Write-Host '  Tidak ada jalur Voicemeeter VAIO yang ditemukan.' -ForegroundColor DarkGray
} else {
    Write-Host "  Selesai ($totalChanged jalur diperbarui secara permanen)." -ForegroundColor Green
    Write-Host '  Quick Settings & Settings > Sound hanya menampilkan 1 jalur utama.' -ForegroundColor DarkGray
}
Write-Host ''
if (-not $NoPause) {
    Read-Host '  Enter untuk tutup'
}
