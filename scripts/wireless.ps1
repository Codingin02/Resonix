param(
    [ValidateSet('connect','pair')]
    [string]$Mode = 'connect',
    [switch]$MutePhone
)

$ErrorActionPreference = 'SilentlyContinue'

function Find-Tool([string]$Name) {
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $pkgRoot = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    return (Get-ChildItem -Path $pkgRoot -Filter $Name -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName)
}

$adb    = Find-Tool 'adb.exe'
$scrcpy = Find-Tool 'scrcpy.exe'

if (-not $adb -or -not $scrcpy) {
    Write-Host ''
    Write-Host '  Komponen audio nirkabel belum terpasang.' -ForegroundColor Red
    Write-Host ''
    Read-Host '  Enter untuk kembali'
    exit 1
}

$stateDir   = Join-Path $env:LOCALAPPDATA 'Resonix'
if (-not (Test-Path $stateDir)) { New-Item -ItemType Directory -Path $stateDir -Force | Out-Null }
$lastIpFile = Join-Path $stateDir 'last_ip.txt'
$lastIp     = if (Test-Path $lastIpFile) { (Get-Content $lastIpFile -Raw).Trim() } else { $null }

function Get-WifiBand {
    $info = netsh wlan show interfaces 2>&1 | Out-String
    if ($info -match 'Band\s*:\s*5\s*GHz') { return '5GHz' }
    if ($info -match 'Band\s*:\s*2\.4\s*GHz') { return '2.4GHz' }
    return 'unknown'
}

function Get-Tuning([string]$Ip) {
    $band = Get-WifiBand
    $isHotspot = ($Ip -like '192.168.137.*' -or $Ip -like '192.168.43.*' -or $Ip -like '192.168.132.*')
    if ($band -eq '5GHz') {
        return @{ Buffer = 75; OutBuffer = 15; Label = '5 GHz' }
    } elseif ($isHotspot) {
        return @{ Buffer = 120; OutBuffer = 20; Label = 'Hotspot 2.4 GHz' }
    } else {
        return @{ Buffer = 250; OutBuffer = 30; Label = 'Wi-Fi 2.4 GHz' }
    }
}

function Start-AudioStream([string]$Serial) {
    $ipOnly = ($Serial -split ':')[0]
    $tune = Get-Tuning -Ip $ipOnly
    $dupArgs = if ($MutePhone) { @('--audio-source=output') } else { @('--audio-source=playback', '--audio-dup') }
    $spkLabel = if ($MutePhone) { 'speaker HP mati' } else { 'speaker HP tetap nyala' }
    Write-Host ''
    Write-Host '  LIVE  ' -NoNewline -ForegroundColor Green
    Write-Host "$Serial  ·  $($tune.Label)  ·  $($tune.Buffer) ms  ·  $spkLabel" -ForegroundColor Gray
    Write-Host '        Ctrl+C untuk berhenti' -ForegroundColor DarkGray
    Write-Host ''
    $env:SDL_AUDIODRIVER = 'directsound'
    & $scrcpy -s $Serial --no-window --verbosity=error @dupArgs --audio-codec=opus --audio-bit-rate=128K --audio-buffer=$($tune.Buffer) --audio-output-buffer=$($tune.OutBuffer)
}

function Get-MdnsEndpoint {
    $mdns = & $adb mdns services 2>&1 | Out-String
    foreach ($line in ($mdns -split "`r?`n")) {
        if ($line -match '_adb-tls-connect\._tcp\.?\s+(\d+\.\d+\.\d+\.\d+:\d+)') {
            return $Matches[1]
        }
    }
    return $null
}

function Test-Port([string]$Ip, [int]$Port, [int]$TimeoutMs = 350) {
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $ar = $c.BeginConnect($Ip, $Port, $null, $null)
        $ok = $ar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if ($ok -and $c.Connected) { $c.EndConnect($ar) | Out-Null; $c.Close(); return $true }
        $c.Close()
    } catch {}
    return $false
}

function Get-CandidateIps {
    $ips = New-Object System.Collections.Generic.List[string]
    $gw = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
          Where-Object { $_.InterfaceAlias -match 'Wi-Fi|WLAN' -and $_.NextHop -ne '0.0.0.0' } |
          Sort-Object RouteMetric | Select-Object -First 1 -ExpandProperty NextHop
    if ($gw -and -not $ips.Contains($gw)) { $ips.Add($gw) }

    $clients = Get-NetNeighbor -AddressFamily IPv4 -ErrorAction SilentlyContinue |
               Where-Object { $_.IPAddress -like '192.168.137.*' -and $_.IPAddress -ne '192.168.137.1' -and $_.IPAddress -ne '192.168.137.255' -and $_.State -in @('Reachable','Stale','Delay','Probe') } |
               Select-Object -ExpandProperty IPAddress
    foreach ($c in $clients) { if (-not $ips.Contains($c)) { $ips.Add($c) } }

    if ($lastIp -and -not $ips.Contains($lastIp)) { $ips.Add($lastIp) }
    return $ips
}

if ($Mode -eq 'pair') {
    Write-Host ''
    Write-Host '  RESONIX' -NoNewline -ForegroundColor Cyan
    Write-Host '  pair nirkabel' -ForegroundColor DarkGray
    Write-Host ''
    Write-Host '  Developer options > Wireless debugging > Pair with code' -ForegroundColor DarkGray
    Write-Host ''
    $pairAddr = (Read-Host '  IP:Port pairing').Trim()
    $pairCode = (Read-Host '  Kode 6 digit').Trim()
    if (-not $pairAddr -or -not $pairCode) { return }

    Write-Host ''
    $out = (& $adb pair $pairAddr $pairCode 2>&1 | Out-String).Trim()
    if ($out -match 'Successfully paired') {
        Write-Host '  Terpasang.' -ForegroundColor Green
    } else {
        Write-Host "  $out" -ForegroundColor Yellow
    }

    Start-Sleep -Seconds 2
    $ep = Get-MdnsEndpoint
    if (-not $ep) {
        $ep = (Read-Host '  IP:Port koneksi').Trim()
    }
    if ($ep) {
        Set-Content -Path $lastIpFile -Value (($ep -split ':')[0]) -NoNewline
        & $adb connect $ep | Out-Null
        Start-AudioStream -Serial $ep
    }
    Write-Host ''
    Read-Host '  Enter untuk kembali'
    exit 0
}

# Mode: connect
Write-Host ''
Write-Host '  RESONIX' -NoNewline -ForegroundColor Cyan
Write-Host '  hotspot / wi-fi' -ForegroundColor DarkGray
Write-Host ''
Write-Host '  Mencari perangkat...' -ForegroundColor DarkGray

$devLines = (& $adb devices 2>&1 | Out-String) -split "`r?`n"
$usbSerial  = $null
$wifiSerial = $null
foreach ($line in $devLines) {
    if ($line -match '^([^\s]+)\s+device$') {
        $ser = $Matches[1]
        if ($ser -match ':\d+$') { $wifiSerial = $ser } else { $usbSerial = $ser }
    }
}

# 1. USB tercolok -> aktifkan port 5555 otomatis
if ($usbSerial) {
    $ipOut = (& $adb -s $usbSerial shell ip -f inet addr 2>&1 | Out-String)
    $phoneIp = $null
    if ($ipOut -match 'wlan0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/') { $phoneIp = $Matches[1] }
    elseif ($ipOut -match 'swlan0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/') { $phoneIp = $Matches[1] }
    elseif ($ipOut -match 'ap0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/') { $phoneIp = $Matches[1] }
    if ($phoneIp) {
        Set-Content -Path $lastIpFile -Value $phoneIp -NoNewline
        & $adb -s $usbSerial tcpip 5555 | Out-Null
        Start-Sleep -Seconds 2
        $target = "${phoneIp}:5555"
        & $adb connect $target | Out-Null
        Start-AudioStream -Serial $target
        Read-Host '  Enter untuk kembali'
        exit 0
    }
}

# 2. Sudah tersambung
if ($wifiSerial) {
    Start-AudioStream -Serial $wifiSerial
    Read-Host '  Enter untuk kembali'
    exit 0
}

# 3. mDNS Wireless Debugging
$mdnsEp = Get-MdnsEndpoint
if ($mdnsEp) {
    & $adb connect $mdnsEp | Out-Null
    Set-Content -Path $lastIpFile -Value (($mdnsEp -split ':')[0]) -NoNewline
    Start-AudioStream -Serial $mdnsEp
    Read-Host '  Enter untuk kembali'
    exit 0
}

# 4. Pindai kandidat Hotspot / IP terakhir (port 5555)
foreach ($ip in (Get-CandidateIps)) {
    if (Test-Port -Ip $ip -Port 5555) {
        $target = "${ip}:5555"
        $connOut = (& $adb connect $target 2>&1 | Out-String)
        if ($connOut -match 'connected to' -and $connOut -notmatch 'cannot connect') {
            Set-Content -Path $lastIpFile -Value $ip -NoNewline
            Start-AudioStream -Serial $target
            Read-Host '  Enter untuk kembali'
            exit 0
        }
    }
}

Write-Host ''
Write-Host '  Perangkat belum ditemukan.' -ForegroundColor Yellow
Write-Host '  Aktifkan Hotspot 5 GHz + Wireless debugging di HP, atau pilih [3] untuk pair.' -ForegroundColor DarkGray
Write-Host ''
Read-Host '  Enter untuk kembali'
exit 1
