param(
    [switch]$Restore
)

$ErrorActionPreference = 'Continue'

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

# Simpan hanya 1 jalur utama Output (out1) & 1 jalur utama Input (in1).
# Jalur tambahan out2..out8 dan in2..in8 disembunyikan secara permanen lewat
# Windows Audio Policy (IPolicyConfig::SetEndpointVisibility), sama seperti
# klik kanan -> Disable di mmsys.cpl (langsung hilang & bertahan setelah restart).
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

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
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
                EndpointId = "$($grp.Prefix).$($_.PSChildName)"
                InstanceId = "SWD\MMDEVAPI\$($grp.Prefix).$($_.PSChildName)"
            }
        }
    } | Sort-Object Ch

    foreach ($it in $items) {
        if ($isAdmin) {
            $dev = Get-PnpDevice -InstanceId $it.InstanceId -ErrorAction SilentlyContinue
            if ($dev -and $dev.Status -eq 'Error') {
                Enable-PnpDevice -InstanceId $it.InstanceId -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
            }
        }

        $hr = [ResonixAudio.EndpointManager]::SetVisibility($it.EndpointId, [bool]$Restore)
        if ($hr -eq 0) {
            if ($Restore) {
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

if ($totalChanged -eq 0) {
    Write-Host '  Tidak ada jalur tambahan yang diubah.' -ForegroundColor DarkGray
} else {
    Write-Host "  Selesai ($totalChanged jalur diperbarui secara permanen)." -ForegroundColor Green
    Write-Host '  Quick Settings & Settings > Sound sekarang langsung bersih.' -ForegroundColor DarkGray
}
Write-Host ''
Read-Host '  Enter untuk tutup'
