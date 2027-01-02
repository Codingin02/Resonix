#!/usr/bin/env python3
"""Resonix - Scrolling interactive CLI (no cls, non-blocking background audio)."""

from __future__ import annotations

import ctypes
import os
import re
import socket
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import cast_server  # noqa: E402

BT_APP_ID = r"55746MarkSmirnov.BluetoothAudioReveicer_xwrbx6997tsfc!App"
CSC_PATH = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
VM_DIR = r"C:\Program Files (x86)\VB\Voicemeeter"
VM_DLL = os.path.join(VM_DIR, "VoicemeeterRemote64.dll")
STATE_DIR = os.path.join(os.environ.get("LOCALAPPDATA", SCRIPT_DIR), "Resonix")
LAST_IP_FILE = os.path.join(STATE_DIR, "last_ip.txt")
CAPTURE_BIN = os.path.join(STATE_DIR, "bin", "wasapi_capture.exe")
CAPTURE_CS = os.path.join(SCRIPT_DIR, "wasapi_capture.cs")
CLEANUP_PS1 = os.path.join(SCRIPT_DIR, "cleanup.ps1")

# ANSI colors (classic walnut / brushed silver / warm bronze palette)
C_RST = "\x1b[0m"
C_CYAN = "\x1b[33m"     # warm bronze / amber accent
C_GREEN = "\x1b[32m"    # muted sage live status
C_YELLOW = "\x1b[33m"   # warm amber notice
C_RED = "\x1b[31m"
C_MAGENTA = "\x1b[37m"  # brushed silver
C_DCYAN = "\x1b[90m"    # pewter slate
C_WHITE = "\x1b[97m"    # bright silver
C_GRAY = "\x1b[37m"
C_DIM = "\x1b[90m"


def init_console() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="ignore")
    except Exception:
        pass
    cast_server.enable_windows_vt()


def find_winget_tool(name: str) -> Optional[str]:
    import shutil
    hit = shutil.which(name)
    if hit:
        return hit
    pkg_root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if not os.path.isdir(pkg_root):
        return None
    for root, _, files in os.walk(pkg_root):
        if name in files:
            return os.path.join(root, name)
    return None


def get_wifi_band() -> str:
    try:
        r = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=4)
        out = r.stdout
        if re.search(r"Band\s*:\s*5\s*GHz", out, re.I):
            return "5GHz"
        if re.search(r"Band\s*:\s*2\.4\s*GHz", out, re.I):
            return "2.4GHz"
    except Exception:
        pass
    return "unknown"


def get_tuning(ip: str) -> Tuple[int, int, str]:
    band = get_wifi_band()
    is_hotspot = ip.startswith(("192.168.137.", "192.168.43.", "192.168.132."))
    if band == "5GHz":
        return 75, 15, "5 GHz"
    if is_hotspot:
        return 120, 20, "Hotspot 2.4 GHz"
    return 250, 30, "Wi-Fi 2.4 GHz"


def test_tcp_port(ip: str, port: int, timeout_s: float = 0.35) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout_s)
    try:
        s.connect((ip, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def get_candidate_ips() -> List[str]:
    ips: List[str] = []
    try:
        ps = (
            "$gw = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InterfaceAlias -match 'Wi-Fi|WLAN' -and $_.NextHop -ne '0.0.0.0' } | "
            "Sort-Object RouteMetric | Select-Object -First 1 -ExpandProperty NextHop; "
            "if ($gw) { $gw }; "
            "Get-NetNeighbor -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
            "Where-Object { $_.IPAddress -like '192.168.137.*' -and $_.IPAddress -ne '192.168.137.1' "
            "-and $_.IPAddress -ne '192.168.137.255' -and $_.State -in @('Reachable','Stale','Delay','Probe') } | "
            "Select-Object -ExpandProperty IPAddress"
        )
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=5)
        for line in r.stdout.splitlines():
            ip = line.strip()
            if ip and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    if os.path.isfile(LAST_IP_FILE):
        try:
            saved = open(LAST_IP_FILE, "r", encoding="utf-8").read().strip()
            if saved and saved not in ips:
                ips.append(saved)
        except Exception:
            pass
    return ips


def save_last_ip(ip: str) -> None:
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(LAST_IP_FILE, "w", encoding="utf-8") as f:
            f.write(ip.strip())
    except Exception:
        pass


def ensure_capture_exe() -> bool:
    need_build = not os.path.isfile(CAPTURE_BIN)
    if not need_build:
        need_build = os.path.getmtime(CAPTURE_CS) > os.path.getmtime(CAPTURE_BIN)
    if not need_build:
        return True
    if not os.path.isfile(CSC_PATH):
        print(f"  {C_RED}Compiler C# bawaan Windows tidak ditemukan.{C_RST}")
        return False
    os.makedirs(os.path.dirname(CAPTURE_BIN), exist_ok=True)
    print(f"  {C_DIM}Menyiapkan wasapi_capture.exe...{C_RST}")
    r = subprocess.run(
        [CSC_PATH, "/nologo", "/target:exe", "/optimize+", "/unsafe", f"/out:{CAPTURE_BIN}", CAPTURE_CS],
        capture_output=True, text=True,
    )
    if r.returncode != 0 or not os.path.isfile(CAPTURE_BIN):
        print(f"  {C_RED}Gagal compile wasapi_capture.cs:{C_RST} {r.stdout or r.stderr}")
        return False
    return True


def is_voicemeeter_running() -> bool:
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq voicemeeter8x64.exe", "/NH"],
            capture_output=True, text=True, timeout=3,
        )
        return "voicemeeter8x64.exe" in r.stdout.lower()
    except Exception:
        return False


def get_active_wired_headphones() -> List[str]:
    try:
        ps = (
            "Get-PnpDevice -Class AudioEndpoint -Status OK -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -like 'SWD\\MMDEVAPI\\{0.0.0.00000000}*' -and $_.FriendlyName -match 'Headphones' } | "
            "Select-Object -ExpandProperty FriendlyName"
        )
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=4)
        return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    except Exception:
        return []


def check_voicemeeter_a1() -> Optional[str]:
    """Returns current A1 device name via VoicemeeterRemote64.dll, or None if unavailable."""
    if not os.path.isfile(VM_DLL):
        return None
    try:
        vm = ctypes.WinDLL(VM_DLL)
        vm.VBVMR_Login.restype = ctypes.c_long
        rc = vm.VBVMR_Login()
        if rc not in (0, 1):
            return None
        try:
            vm.VBVMR_IsParametersDirty()
            buf = ctypes.create_unicode_buffer(512)
            for key in ("Bus[0].device.name", "Bus[0].device.wdm", "Bus[0].device.mme"):
                if vm.VBVMR_GetParameterStringW(ctypes.c_wchar_p(key), buf) == 0 and buf.value.strip():
                    return buf.value.strip()
            return ""
        finally:
            vm.VBVMR_Logout()
    except Exception:
        return None


def find_sonobus() -> Optional[str]:
    import shutil
    hit = shutil.which("SonoBus.exe") or shutil.which("sonobus")
    if hit:
        return hit
    cands = [
        os.path.join(os.environ.get("ProgramFiles", ""), "SonoBus", "SonoBus.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "SonoBus", "SonoBus.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "SonoBus", "SonoBus.exe"),
    ]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return None


def configure_voicemeeter_vban(target_ip: str, stream_name: str = "Resonix", port: int = 6980) -> bool:
    """Enable VBAN OutStream 0 in running Voicemeeter Potato via VoicemeeterRemote64.dll."""
    if not os.path.isfile(VM_DLL) or not is_voicemeeter_running():
        return False
    try:
        vm = ctypes.WinDLL(VM_DLL)
        vm.VBVMR_Login.restype = ctypes.c_long
        rc = vm.VBVMR_Login()
        if rc not in (0, 1):
            return False
        try:
            script = (
                "vban.Enable=1;\n"
                f'vban.outstream[0].name="{stream_name}";\n'
                f'vban.outstream[0].ip="{target_ip}";\n'
                f"vban.outstream[0].port={port};\n"
                "vban.outstream[0].sr=48000;\n"
                "vban.outstream[0].ch=2;\n"
                "vban.outstream[0].format=1;\n"
                "vban.outstream[0].on=1;\n"
            )
            vm.VBVMR_SetParameters(script.encode("ascii", errors="ignore"))
            return True
        finally:
            vm.VBVMR_Logout()
    except Exception:
        return False


class ResonixApp:
    def __init__(self) -> None:
        self.adb = find_winget_tool("adb.exe")
        self.scrcpy = find_winget_tool("scrcpy.exe")
        self.cast_svc = cast_server.CastService(CAPTURE_BIN, preferred_port=8765)
        self.scrcpy_proc: Optional[subprocess.Popen] = None
        self.scrcpy_info: Dict[str, str] = {}

    def print_menu(self) -> None:
        print()
        print(f"  {C_CYAN}RESONIX{C_RST} {C_DIM}v5.0 · all-in-one audio suite · interactive CLI{C_RST}")
        print()
        print(f"  {C_CYAN}[1]{C_RST} {C_WHITE}Bluetooth         {C_DIM}HP ke laptop (native){C_RST}")
        print(f"  {C_CYAN}[2]{C_RST} {C_WHITE}Hotspot / Wi-Fi   {C_DIM}HP ke laptop (speaker HP tetap nyala; '2 mute' utk senyap){C_RST}")
        print(f"  {C_CYAN}[3]{C_RST} {C_WHITE}Pair nirkabel     {C_DIM}kode 6 digit tanpa kabel{C_RST}")
        print(f"  {C_GREEN}[4]{C_RST} {C_WHITE}Laptop -> HP (QR) {C_DIM}WebRTC UDP + Native Lossless + Sync 3D{C_RST}")
        print(f"  {C_MAGENTA}[5]{C_RST} {C_WHITE}Multi-output      {C_DIM}Voicemeeter Potato (TWS + kabel){C_RST}")
        print(f"  {C_DCYAN}[6]{C_RST} {C_GRAY}Rapikan sound     {C_DIM}sisakan 1 jalur utama VAIO (out6/in6){C_RST}")
        print(f"  {C_DCYAN}[7]{C_RST} {C_GRAY}Pulihkan sound    {C_DIM}aktifkan lagi semua jalur VAIO{C_RST}")
        print(f"  {C_GREEN}[8]{C_RST} {C_WHITE}VBAN UDP (6980)   {C_DIM}PCM 24/16-bit tanpa kompresi ke VBAN Receptor{C_RST}")
        print(f"  {C_GREEN}[9]{C_RST} {C_WHITE}SonoBus UDP       {C_DIM}P2P Lossless ultra-rendah latensi (on-demand){C_RST}")
        print(f"  {C_DIM}    status · qr · vban <IP> [24|16] · stop [2|4|8|all] · menu · 0 keluar{C_RST}")
        print()

    def _scrcpy_running(self) -> bool:
        return bool(self.scrcpy_proc and self.scrcpy_proc.poll() is None)

    def _stop_scrcpy(self, quiet: bool = False) -> None:
        if self.scrcpy_proc and self.scrcpy_proc.poll() is None:
            try:
                self.scrcpy_proc.terminate()
                self.scrcpy_proc.wait(timeout=2.5)
            except Exception:
                try:
                    self.scrcpy_proc.kill()
                except Exception:
                    pass
            if not quiet:
                print(f"  {C_YELLOW}[2] Dihentikan.{C_RST}")
        self.scrcpy_proc = None
        self.scrcpy_info = {}

    def _stop_cast(self, quiet: bool = False) -> None:
        if self.cast_svc.is_running():
            self.cast_svc.stop()
            if not quiet:
                print(f"  {C_YELLOW}[4] Dihentikan.{C_RST}")

    def cmd_bt(self) -> None:
        subprocess.Popen(["cmd", "/c", "start", "", f"shell:AppsFolder\\{BT_APP_ID}"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"  {C_GREEN}[1]{C_RST} Membuka Bluetooth Audio Receiver.")

    def _find_mdns_endpoint(self) -> Optional[str]:
        if not self.adb:
            return None
        try:
            r = subprocess.run([self.adb, "mdns", "services"], capture_output=True, text=True, timeout=4)
            for line in r.stdout.splitlines():
                m = re.search(r"_adb-tls-connect\._tcp\.?\s+(\d+\.\d+\.\d+\.\d+:\d+)", line)
                if m:
                    return m.group(1)
        except Exception:
            pass
        return None

    def _spawn_scrcpy(self, serial: str, mute_phone: bool) -> bool:
        if not self.scrcpy:
            print(f"  {C_RED}scrcpy.exe tidak ditemukan.{C_RST}")
            return False
        self._stop_scrcpy(quiet=True)
        ip_only = serial.split(":")[0]
        buf_ms, out_buf_ms, band_label = get_tuning(ip_only)
        env = os.environ.copy()
        env["SDL_AUDIODRIVER"] = "directsound"

        modes = [(mute_phone, False)]
        if not mute_phone:
            modes.append((True, True))  # auto-fallback if --audio-dup rejected immediately

        for use_mute, is_fallback in modes:
            src_args = ["--audio-source=output"] if use_mute else ["--audio-source=playback", "--audio-dup"]
            cmd = [
                self.scrcpy, "-s", serial, "--no-window", "--verbosity=error",
                *src_args,
                "--audio-codec=opus", "--audio-bit-rate=128K",
                f"--audio-buffer={buf_ms}", f"--audio-output-buffer={out_buf_ms}",
            ]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=flags)
            time.sleep(1.3)
            if proc.poll() is None:
                self.scrcpy_proc = proc
                spk = "speaker HP mati" if use_mute else "speaker HP tetap nyala"
                self.scrcpy_info = {"serial": serial, "band": band_label, "buf": f"{buf_ms} ms", "spk": spk}
                if is_fallback:
                    print(f"  {C_YELLOW}[2] Info:{C_RST} --audio-dup tidak didukung di sesi ini, fallback ke mode output biasa.")
                print(f"  {C_GREEN}[2] LIVE{C_RST}  {serial} · {band_label} · {buf_ms} ms · {spk}")
                if self.cast_svc.is_running():
                    print(f"  {C_YELLOW}    Catatan:{C_RST} [2] & [4] aktif bersamaan dapat memicu gema. Ketik 'stop 2' atau 'stop 4' jika perlu.")
                return True
            try:
                err = (proc.stderr.read().decode("utf-8", errors="ignore").strip() if proc.stderr else "")
            except Exception:
                err = ""
            if is_fallback or use_mute:
                print(f"  {C_RED}[2] Gagal mulai scrcpy.{C_RST} {err}")
        return False

    def cmd_wifi(self, mute_phone: bool = False) -> None:
        if not self.adb or not self.scrcpy:
            print(f"  {C_RED}Komponen adb/scrcpy belum terpasang.{C_RST}")
            return
        print(f"  {C_DIM}Mencari perangkat Android...{C_RST}")
        try:
            r = subprocess.run([self.adb, "devices"], capture_output=True, text=True, timeout=6)
        except Exception as exc:
            print(f"  {C_RED}Gagal menjalankan adb:{C_RST} {exc}")
            return

        usb_ser = None
        wifi_ser = None
        for line in r.stdout.splitlines():
            m = re.match(r"^([^\s]+)\s+device$", line.strip())
            if m:
                ser = m.group(1)
                if re.search(r":\d+$", ser):
                    wifi_ser = ser
                else:
                    usb_ser = ser

        if usb_ser:
            ip_res = subprocess.run([self.adb, "-s", usb_ser, "shell", "ip", "-f", "inet", "addr"],
                                    capture_output=True, text=True, timeout=5)
            m = (re.search(r"wlan0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/", ip_res.stdout)
                 or re.search(r"swlan0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/", ip_res.stdout)
                 or re.search(r"ap0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/", ip_res.stdout))
            if m:
                phone_ip = m.group(1)
                save_last_ip(phone_ip)
                subprocess.run([self.adb, "-s", usb_ser, "tcpip", "5555"], capture_output=True, timeout=5)
                time.sleep(2.0)
                target = f"{phone_ip}:5555"
                subprocess.run([self.adb, "connect", target], capture_output=True, timeout=5)
                self._spawn_scrcpy(target, mute_phone)
                return

        if wifi_ser:
            self._spawn_scrcpy(wifi_ser, mute_phone)
            return

        mdns_ep = self._find_mdns_endpoint()
        if mdns_ep:
            subprocess.run([self.adb, "connect", mdns_ep], capture_output=True, timeout=5)
            save_last_ip(mdns_ep.split(":")[0])
            self._spawn_scrcpy(mdns_ep, mute_phone)
            return

        for ip in get_candidate_ips():
            if test_tcp_port(ip, 5555):
                target = f"{ip}:5555"
                cr = subprocess.run([self.adb, "connect", target], capture_output=True, text=True, timeout=5)
                if "connected to" in cr.stdout.lower() and "cannot connect" not in cr.stdout.lower():
                    save_last_ip(ip)
                    self._spawn_scrcpy(target, mute_phone)
                    return

        print(f"  {C_YELLOW}[2] Perangkat belum ditemukan.{C_RST} Aktifkan Hotspot 5 GHz + Wireless debugging, atau ketik '3' untuk pair.")

    def cmd_pair(self) -> None:
        if not self.adb:
            print(f"  {C_RED}adb.exe tidak ditemukan.{C_RST}")
            return
        print(f"  {C_DIM}Di HP: Developer options > Wireless debugging > Pair with code{C_RST}")
        try:
            pair_addr = input("  IP:Port pairing > ").strip()
            pair_code = input("  Kode 6 digit    > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not pair_addr or not pair_code:
            print(f"  {C_DIM}Dibatalkan.{C_RST}")
            return
        r = subprocess.run([self.adb, "pair", pair_addr, pair_code], capture_output=True, text=True, timeout=15)
        out = (r.stdout + r.stderr).strip()
        if "Successfully paired" in out:
            print(f"  {C_GREEN}Terpasang.{C_RST}")
        else:
            print(f"  {C_YELLOW}{out}{C_RST}")

        time.sleep(2.0)
        ep = self._find_mdns_endpoint()
        if not ep:
            try:
                ep = input("  IP:Port koneksi > ").strip()
            except (EOFError, KeyboardInterrupt):
                return
        if ep:
            save_last_ip(ep.split(":")[0])
            subprocess.run([self.adb, "connect", ep], capture_output=True, timeout=6)
            self._spawn_scrcpy(ep, mute_phone=False)

    def _setup_usb_reverse(self, port: int) -> Optional[str]:
        if not self.adb:
            return None
        try:
            r = subprocess.run([self.adb, "devices"], capture_output=True, text=True, timeout=2)
            usb_ser = None
            for line in r.stdout.splitlines():
                m = re.match(r"^([^\s]+)\s+device$", line.strip())
                if m and ":" not in m.group(1):
                    usb_ser = m.group(1)
                    break
            if not usb_ser:
                return None
            rv = subprocess.run(
                [self.adb, "-s", usb_ser, "reverse", f"tcp:{port}", f"tcp:{port}"],
                capture_output=True, text=True, timeout=2,
            )
            return usb_ser if rv.returncode == 0 else None
        except Exception:
            return None

    def _print_qr_block(self, st: Dict[str, object]) -> None:
        url = str(st["url"])
        ips: List[Tuple[str, str]] = st["ips"]  # type: ignore[assignment]
        port = int(st["port"])  # type: ignore[arg-type]
        usb_ser = self._setup_usb_reverse(port)
        qr = cast_server.encode_qr(url)
        print()
        print(f"  {C_GREEN}RESONIX CAST{C_RST} {C_DIM}v5.0{C_RST}")
        print()
        print(cast_server.render_qr_terminal(qr))
        print()
        label0 = ips[0][1] if ips else "LAN"
        print(f"  {C_WHITE}{url}{C_RST}  {C_DIM}({label0}){C_RST}")
        if usb_ser:
            print(f"  {C_GREEN}USB Kabel  {C_RST}http://127.0.0.1:{port}  {C_DIM}(ADB Reverse · {usb_ser}){C_RST}")
        for alt_ip, alt_label in ips[1:]:
            print(f"  {C_DIM}alt  http://{alt_ip}:{port}  ({alt_label}){C_RST}")
        rate_khz = int(st["sampleRate"]) / 1000.0  # type: ignore[arg-type]
        print(f"  {C_DIM}Sumber     {C_RST}{st['device']} · {rate_khz:.1f} kHz")
        engines = ["Sync (PCM 3D)"]
        if cast_server.FFMPEG_EXE:
            engines.append("Native (FLAC/ALAC)")
        if cast_server.WEBRTC_READY:
            engines.append("WebRTC (Opus UDP)")
        print(f"  {C_DIM}Mesin      {C_RST}{' · '.join(engines)}")
        print(f"  {C_DIM}Pendengar  {C_RST}{st['listeners']} · {st.get('mode', 'stereo')} · 'qr' / 'status' / 'stop 4'")
        print()

    def cmd_cast(self, reprint_only: bool = False) -> None:
        if reprint_only and not self.cast_svc.is_running():
            print(f"  {C_DIM}Server [4] belum aktif. Ketik '4' untuk menyalakan.{C_RST}")
            return
        if not self.cast_svc.is_running():
            if not ensure_capture_exe():
                return
            try:
                st = self.cast_svc.start()
            except Exception as exc:
                print(f"  {C_RED}[4] Gagal menyalakan server QR:{C_RST} {exc}")
                return
        else:
            st = self.cast_svc.stats()

        self._print_qr_block(st)
        if self._scrcpy_running():
            print(f"  {C_YELLOW}  Catatan:{C_RST} [2] & [4] aktif bersamaan dapat memicu gema karena Android juga menangkap suara browser.")
            print()

    def cmd_multi(self) -> None:
        candidates = [
            (os.path.join(VM_DIR, "voicemeeter8x64.exe"), "Voicemeeter Potato (A1-A5)"),
            (os.path.join(VM_DIR, "voicemeeter8.exe"), "Voicemeeter Potato (A1-A5)"),
            (os.path.join(VM_DIR, "voicemeeterpro_x64.exe"), "Voicemeeter Banana (A1-A3)"),
        ]
        found = next(((p, n) for p, n in candidates if os.path.isfile(p)), None)
        if not found:
            print(f"  {C_YELLOW}Voicemeeter belum terpasang.{C_RST}")
            return
        exe, name = found
        already = is_voicemeeter_running()
        if not already:
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print(f"  {C_GREEN}[5]{C_RST} Membuka {name}...")
            time.sleep(2.0)
        else:
            print(f"  {C_GREEN}[5]{C_RST} {name} sudah berjalan.")

        a1 = check_voicemeeter_a1()
        wired = get_active_wired_headphones()
        if a1 == "":
            tip = f"MME: {wired[0]}" if wired else "MME: Headphones / TWS"
            print(f"  {C_YELLOW}    A1 belum dipilih.{C_RST} Klik A1 di pojok kanan atas -> pilih {C_WHITE}{tip}{C_RST}.")
        elif a1:
            print(f"  {C_DIM}    A1 aktif: {a1}{C_RST}")
        print(f"  {C_DIM}    Windows Output > Speakers (VB-Audio Voicemeeter VAIO) [pin 6]{C_RST}")
        print(f"  {C_DIM}    Kolom VAIO     > nyalakan hijau A1, A2, dst{C_RST}")

    def cmd_cleanup(self, restore: bool = False) -> None:
        args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", CLEANUP_PS1, "-NoPause"]
        if restore:
            args.append("-Restore")
        subprocess.run(args)

    def cmd_vban(self, args_str: str = "") -> None:
        parts = args_str.strip().split()
        target_ip = parts[0] if parts else ""
        bits = 16 if (len(parts) > 1 and parts[1] == "16") else 24
        if not target_ip:
            default_ip = ""
            if os.path.isfile(LAST_IP_FILE):
                try:
                    default_ip = open(LAST_IP_FILE, "r", encoding="utf-8").read().strip()
                except Exception:
                    pass
            prompt = f"  IP HP tujuan VBAN [{default_ip}] > " if default_ip else "  IP HP tujuan VBAN > "
            try:
                target_ip = input(prompt).strip() or default_ip
            except (EOFError, KeyboardInterrupt):
                print()
                return
        if not target_ip:
            print(f"  {C_DIM}Dibatalkan.{C_RST}")
            return
        save_last_ip(target_ip)
        if not self.cast_svc.is_running():
            if not ensure_capture_exe():
                return
            try:
                self.cast_svc.start()
            except Exception as exc:
                print(f"  {C_RED}[8] Gagal menyalakan capture audio:{C_RST} {exc}")
                return
        hub = self.cast_svc.hub
        if not hub:
            return
        if hub.vban.start(target_ip, port=6980, stream_name="Resonix", bits=bits):
            print(f"  {C_GREEN}[8] VBAN UDP aktif{C_RST} -> {target_ip}:6980 · Stream 'Resonix' · {hub.sample_rate/1000:.1f} kHz · {bits}-bit PCM (128f/pkt)")
            print(f"  {C_DIM}    Di HP (VBAN Receptor): pastikan Stream='Resonix', Port=6980, SR={hub.sample_rate}{C_RST}")
            if configure_voicemeeter_vban(target_ip, "Resonix", 6980):
                print(f"  {C_DIM}    Voicemeeter Potato VBAN OutStream[0] juga ikut disinkronkan.{C_RST}")
        else:
            print(f"  {C_RED}[8] Gagal memulai VBAN ke {target_ip}.{C_RST}")

    def cmd_sonobus(self) -> None:
        exe = find_sonobus()
        if not exe:
            print(f"  {C_YELLOW}[9] SonoBus belum terpasang di laptop.{C_RST}")
            print(f"  {C_DIM}    Installer memerlukan izin Administrator Windows (UAC).{C_RST}")
            print(f"  {C_DIM}    Jalankan di PowerShell Admin:{C_RST} winget install --id Sonosaurus.SonoBus")
            return
        subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"  {C_GREEN}[9] Membuka SonoBus...{C_RST}")
        print(f"  {C_DIM}    Tip: pilih mode LAN / Private Group -> Send Quality: PCM 24-bit (lossless, ~15-40ms){C_RST}")

    def cmd_status(self) -> None:
        print()
        if self._scrcpy_running():
            i = self.scrcpy_info
            print(f"  {C_GREEN}[2] AKTIF{C_RST}  {i.get('serial')} · {i.get('band')} · {i.get('buf')} · {i.get('spk')}")
        else:
            print(f"  {C_DIM}[2] Mati{C_RST}")
        if self.cast_svc.is_running():
            st = self.cast_svc.stats()
            wrtc = " · WebRTC OK" if cast_server.WEBRTC_READY else ""
            print(f"  {C_GREEN}[4] AKTIF{C_RST}  {st['url']} · pendengar {st['listeners']} · {st['device']}{wrtc}")
            vb = self.cast_svc.hub.vban.status() if self.cast_svc.hub else {"active": False}
            if vb.get("active"):
                print(f"  {C_GREEN}[8] AKTIF{C_RST}  VBAN -> {vb['target']}:{vb['port']} ({vb['stream']}, {vb['bits']}-bit)")
            else:
                print(f"  {C_DIM}[8] Mati{C_RST}")
        else:
            print(f"  {C_DIM}[4] Mati{C_RST}")
            print(f"  {C_DIM}[8] Mati{C_RST}")
        vm_on = is_voicemeeter_running()
        print(f"  {C_GREEN}[5] AKTIF{C_RST}  Voicemeeter Potato berjalan" if vm_on else f"  {C_DIM}[5] Mati{C_RST}")
        sb_ok = "terpasang" if find_sonobus() else "belum terpasang"
        print(f"  {C_DIM}[9] SonoBus {sb_ok}{C_RST}")
        print()

    def cmd_stop(self, target: str) -> None:
        t = target.strip().lower()
        if t in ("", "all"):
            if not self._scrcpy_running() and not self.cast_svc.is_running():
                print(f"  {C_DIM}Tidak ada proses [2]/[4]/[8] yang aktif.{C_RST}")
                return
            self._stop_scrcpy()
            self._stop_cast()
        elif t == "2":
            if self._scrcpy_running():
                self._stop_scrcpy()
            else:
                print(f"  {C_DIM}[2] sudah mati.{C_RST}")
        elif t == "4":
            if self.cast_svc.is_running():
                self._stop_cast()
            else:
                print(f"  {C_DIM}[4] sudah mati.{C_RST}")
        elif t in ("8", "vban"):
            if self.cast_svc.hub and self.cast_svc.hub.vban.active:
                self.cast_svc.hub.vban.stop()
                print(f"  {C_YELLOW}[8] VBAN dihentikan.{C_RST}")
            else:
                print(f"  {C_DIM}[8] VBAN sudah mati.{C_RST}")
        else:
            print(f"  {C_DIM}Pakai: stop, stop 2, stop 4, stop 8, atau stop all{C_RST}")

    def shutdown(self) -> None:
        self._stop_scrcpy(quiet=True)
        self._stop_cast(quiet=True)

    def run(self) -> int:
        self.print_menu()
        try:
            while True:
                try:
                    raw = input(f"  {C_CYAN}resonix{C_RST} {C_DIM}>{C_RST} ")
                except EOFError:
                    print()
                    break
                cmd = raw.strip().lower()
                if not cmd:
                    continue
                if cmd in ("0", "exit", "quit", "q"):
                    break
                elif cmd in ("menu", "help", "?"):
                    self.print_menu()
                elif cmd == "1":
                    self.cmd_bt()
                elif cmd in ("2", "2 dup"):
                    self.cmd_wifi(mute_phone=False)
                elif cmd == "2 mute":
                    self.cmd_wifi(mute_phone=True)
                elif cmd == "3":
                    self.cmd_pair()
                elif cmd == "4":
                    self.cmd_cast(reprint_only=False)
                elif cmd == "qr":
                    self.cmd_cast(reprint_only=True)
                elif cmd == "5":
                    self.cmd_multi()
                elif cmd == "6":
                    self.cmd_cleanup(restore=False)
                elif cmd == "7":
                    self.cmd_cleanup(restore=True)
                elif cmd == "8":
                    self.cmd_vban("")
                elif cmd.startswith("vban "):
                    self.cmd_vban(cmd[5:])
                elif cmd in ("9", "sonobus"):
                    self.cmd_sonobus()
                elif cmd == "status":
                    self.cmd_status()
                elif cmd == "stop" or cmd.startswith("stop "):
                    self.cmd_stop(cmd[4:])
                else:
                    print(f"  {C_DIM}Perintah tidak dikenal. Ketik 'menu' untuk daftar perintah.{C_RST}")
        except KeyboardInterrupt:
            print()
        finally:
            self.shutdown()
        return 0


def main() -> int:
    init_console()
    return ResonixApp().run()


if __name__ == "__main__":
    raise SystemExit(main())
