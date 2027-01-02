#!/usr/bin/env python3
"""Resonix shared core controller (paths, prerequisites, Transmitter/Receiver/Multi-Output)."""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import cast_server  # noqa: E402

APP_VERSION = "7.1"
APP_ROOT = os.path.dirname(SCRIPT_DIR)
ASSETS_DIR = os.path.join(APP_ROOT, "assets")
STATE_DIR = os.path.join(os.environ.get("LOCALAPPDATA", APP_ROOT), "Resonix")
LAST_IP_FILE = os.path.join(STATE_DIR, "last_ip.txt")
SETUP_STATE_FILE = os.path.join(STATE_DIR, "setup_v6.json")

CAPTURE_CPP = os.path.join(APP_ROOT, "native", "wasapi_capture.cpp")
BUNDLED_CAPTURE_BIN = os.path.join(APP_ROOT, "bin", "wasapi_capture.exe")
BUNDLED_ENGINE_BIN = os.path.join(APP_ROOT, "bin", "resonix_engine.exe")
LOCAL_CAPTURE_BIN = os.path.join(STATE_DIR, "bin", "wasapi_capture.exe")
CLEANUP_PS1 = os.path.join(SCRIPT_DIR, "cleanup.ps1")

GPP_PATH = shutil.which("g++") or r"D:\Programs\WinLibs\mingw64\bin\g++.exe"
WINDRES_PATH = shutil.which("windres") or r"D:\Programs\WinLibs\mingw64\bin\windres.exe"
VM_DIR = r"C:\Program Files (x86)\VB\Voicemeeter"
VM_DLL = os.path.join(VM_DIR, "VoicemeeterRemote64.dll")
BT_APP_ID = r"55746MarkSmirnov.BluetoothAudioReveicer_xwrbx6997tsfc!App"
BT_STORE_URI = "ms-windows-store://pdp/?productid=9N9WCLWDQS5J"

STORE_APPS: Dict[str, Dict[str, str]] = {
    "vban": {
        "name": "VBAN Receptor",
        "android_label": "VBAN Receptor Lite (Gratis)",
        "ios_label": "VBAN Receptor Lite (Gratis)",
        "android_url": "https://play.google.com/store/apps/details?id=vbaudio.vbanreceptorlite",
        "ios_url": "https://apps.apple.com/app/vban-receptor-lite/id1220009303",
        "android_full": "https://play.google.com/store/apps/details?id=vbaudio.vbanreceptor",
        "ios_full": "https://apps.apple.com/app/vban-receptor/id1094354001",
    },
    "sonobus": {
        "name": "SonoBus",
        "android_label": "SonoBus (Gratis)",
        "ios_label": "SonoBus (Gratis)",
        "android_url": "https://play.google.com/store/apps/details?id=com.sonosaurus.sonobus",
        "ios_url": "https://apps.apple.com/app/sonobus/id1523236365",
    },
}


def render_qr_svg(url: str, quiet: int = 2) -> str:
    """Render a compact, razor-sharp pure SVG QR code with white quiet zone."""
    matrix = cast_server.encode_qr(url)
    n = len(matrix)
    total = n + quiet * 2
    parts: List[str] = []
    for r in range(n):
        row = matrix[r]
        c = 0
        y = r + quiet
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                parts.append(f"M{start + quiet},{y}h{c - start}v1h-{c - start}z")
            else:
                c += 1
    d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR Code">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<path d="{d}" fill="#120d0a"/></svg>'
    )


def _no_window_flag() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_winget_tool(name: str) -> Optional[str]:
    hit = shutil.which(name)
    if hit and os.path.isfile(hit):
        return hit
    pkg_root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if not os.path.isdir(pkg_root):
        return None
    low = name.lower()
    for root, _, files in os.walk(pkg_root):
        for fn in files:
            if fn.lower() == low:
                return os.path.join(root, fn)
    return None


def find_sonobus() -> Optional[str]:
    hit = shutil.which("SonoBus.exe") or shutil.which("sonobus")
    if hit and os.path.isfile(hit):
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


def find_voicemeeter_exe() -> Optional[Tuple[str, str]]:
    candidates = [
        (os.path.join(VM_DIR, "voicemeeter8x64.exe"), "Voicemeeter Potato (A1-A5)"),
        (os.path.join(VM_DIR, "voicemeeter8.exe"), "Voicemeeter Potato (A1-A5)"),
        (os.path.join(VM_DIR, "voicemeeterpro_x64.exe"), "Voicemeeter Banana (A1-A3)"),
    ]
    return next(((p, n) for p, n in candidates if os.path.isfile(p)), None)


def is_voicemeeter_running() -> bool:
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq voicemeeter8x64.exe", "/NH"],
            capture_output=True, text=True, timeout=3, creationflags=_no_window_flag(),
        )
        if "voicemeeter8x64.exe" in r.stdout.lower():
            return True
        r2 = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq voicemeeter8.exe", "/NH"],
            capture_output=True, text=True, timeout=3, creationflags=_no_window_flag(),
        )
        return "voicemeeter8.exe" in r2.stdout.lower()
    except Exception:
        return False


def is_bt_receiver_installed() -> bool:
    try:
        r = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "if (Get-AppxPackage '*BluetoothAudio*' -ErrorAction SilentlyContinue) { 'YES' }",
            ],
            capture_output=True, text=True, timeout=5, creationflags=_no_window_flag(),
        )
        return "YES" in r.stdout
    except Exception:
        return False


def resolve_capture_exe() -> Optional[str]:
    if os.path.isfile(BUNDLED_CAPTURE_BIN):
        return BUNDLED_CAPTURE_BIN
    if os.path.isfile(LOCAL_CAPTURE_BIN):
        return LOCAL_CAPTURE_BIN
    return None


def resolve_engine_exe() -> Optional[str]:
    if os.path.isfile(BUNDLED_ENGINE_BIN):
        return BUNDLED_ENGINE_BIN
    return None


def ensure_capture_exe(log_cb: Optional[Callable[[str], None]] = None) -> Tuple[bool, str]:
    existing = resolve_capture_exe()
    if existing:
        return True, existing
    if not os.path.isfile(CAPTURE_CPP):
        return False, f"File sumber {CAPTURE_CPP} tidak ditemukan."
    if not os.path.isfile(GPP_PATH):
        return False, "Compiler C++20 (g++.exe) tidak ditemukan."
    os.makedirs(os.path.dirname(LOCAL_CAPTURE_BIN), exist_ok=True)
    if log_cb:
        log_cb("Mengompilasi wasapi_capture.exe (C++20 MMCSS)...")
    r = subprocess.run(
        [
            GPP_PATH, "-O3", "-std=c++20", "-static", "-static-libgcc", "-static-libstdc++",
            CAPTURE_CPP, "-o", LOCAL_CAPTURE_BIN,
            "-lole32", "-luuid", "-lavrt", "-lwinmm", "-lksuser",
        ],
        capture_output=True, text=True, creationflags=_no_window_flag(),
    )
    if r.returncode != 0 or not os.path.isfile(LOCAL_CAPTURE_BIN):
        msg = (r.stderr or r.stdout or "unknown error").strip()
        if log_cb:
            log_cb(f"Gagal compile wasapi_capture.cpp: {msg}")
        return False, f"Gagal compile wasapi_capture.cpp: {msg}"
    if log_cb:
        log_cb(f"Berhasil menyiapkan {LOCAL_CAPTURE_BIN}")
    return True, LOCAL_CAPTURE_BIN


def check_prerequisites() -> List[Dict[str, object]]:
    cast_server.refresh_external_tools()
    cap_path = resolve_capture_exe()
    eng_path = resolve_engine_exe()
    ff_path = cast_server.FFMPEG_EXE
    mtx_path = cast_server.MEDIAMTX_EXE
    scrcpy_path = find_winget_tool("scrcpy.exe")
    adb_path = find_winget_tool("adb.exe")
    vm_hit = find_voicemeeter_exe()
    sb_path = find_sonobus()
    bt_ok = is_bt_receiver_installed()

    return [
        {
            "id": "wasapi_capture",
            "name": "Mesin Tangkap Audio",
            "category": "Inti",
            "required": True,
            "needs_uac": False,
            "installed": bool(cap_path),
            "path_or_note": cap_path or "Belum terpasang",
            "winget_id": "",
            "desc": "Menangkap audio sistem & per-aplikasi Windows dengan prioritas audio tinggi.",
        },
        {
            "id": "resonix_engine",
            "name": "Server Audio Inti",
            "category": "Inti",
            "required": True,
            "needs_uac": False,
            "installed": bool(eng_path),
            "path_or_note": eng_path or "Belum terpasang",
            "winget_id": "",
            "desc": "Server siaran lokal, pemrosesan Surround 3D, VBAN UDP, Stream FLAC/ALAC & WebRTC.",
        },
        {
            "id": "ffmpeg",
            "name": "FFmpeg",
            "category": "Transmitter",
            "required": True,
            "needs_uac": False,
            "installed": bool(ff_path),
            "path_or_note": ff_path or "Belum terpasang",
            "winget_id": "Gyan.FFmpeg",
            "desc": "Encoder Stream FLAC 24-bit, ALAC iOS, AAC, dan Opus WebRTC.",
        },
        {
            "id": "mediamtx",
            "name": "MediaMTX",
            "category": "Transmitter",
            "required": True,
            "needs_uac": False,
            "installed": bool(mtx_path),
            "path_or_note": mtx_path or "Belum terpasang",
            "winget_id": "bluenviron.mediamtx",
            "desc": "Server WebRTC UDP latensi rendah (WHEP) ke HP.",
        },
        {
            "id": "scrcpy",
            "name": "ADB & scrcpy",
            "category": "Receiver / USB",
            "required": True,
            "needs_uac": False,
            "installed": bool(scrcpy_path and adb_path),
            "path_or_note": scrcpy_path or "Belum terpasang",
            "winget_id": "Genymobile.scrcpy",
            "desc": "Menerima audio HP lewat Hotspot/Wi-Fi & jalur kabel USB ADB Reverse.",
        },
        {
            "id": "voicemeeter",
            "name": "Voicemeeter Potato",
            "category": "Multi-Output",
            "required": False,
            "needs_uac": True,
            "installed": bool(vm_hit),
            "path_or_note": vm_hit[0] if vm_hit else "Belum terpasang",
            "winget_id": "VB-Audio.Voicemeeter.Potato",
            "desc": "Mixer multi-output A1-A5 untuk TWS + headset kabel bersamaan.",
        },
        {
            "id": "sonobus",
            "name": "SonoBus",
            "category": "Transmitter",
            "required": False,
            "needs_uac": True,
            "installed": bool(sb_path),
            "path_or_note": sb_path or "Belum terpasang",
            "winget_id": "Sonosaurus.SonoBus",
            "desc": "Transmitter P2P Lossless UDP ultra-rendah latensi antar laptop & HP.",
        },
        {
            "id": "bt_receiver",
            "name": "Bluetooth Audio Receiver",
            "category": "Receiver",
            "required": False,
            "needs_uac": False,
            "installed": bt_ok,
            "path_or_note": "Terpasang (Microsoft Store)" if bt_ok else "Buka Microsoft Store untuk memasang",
            "winget_id": "",
            "store_uri": BT_STORE_URI,
            "desc": "Menerima audio HP langsung ke laptop lewat Bluetooth native.",
        },
    ]


def is_setup_gate_needed(items: Optional[List[Dict[str, object]]] = None) -> bool:
    if items is None:
        items = check_prerequisites()
    if any(bool(it["required"]) and not bool(it["installed"]) for it in items):
        return True
    return not os.path.isfile(SETUP_STATE_FILE)


def mark_setup_acknowledged() -> None:
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(SETUP_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": APP_VERSION, "acknowledged": True, "ts": int(time.time())}, f, indent=2)
    except OSError:
        pass


def install_prerequisite(comp_id: str, log_cb: Optional[Callable[[str], None]] = None) -> Tuple[bool, str]:
    def _log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    if comp_id == "wasapi_capture":
        ok, info = ensure_capture_exe(log_cb=log_cb)
        return ok, ("wasapi_capture.exe siap." if ok else info)

    if comp_id == "bt_receiver":
        try:
            os.startfile(BT_STORE_URI)
            _log("Membuka Microsoft Store untuk Bluetooth Audio Receiver...")
            return True, "Microsoft Store dibuka. Klik Get / Install lalu tekan Cek Ulang."
        except Exception as exc:
            return False, f"Gagal membuka Microsoft Store: {exc}"

    items = {str(it["id"]): it for it in check_prerequisites()}
    meta = items.get(comp_id)
    if not meta:
        return False, f"Komponen tidak dikenal: {comp_id}"
    wid = str(meta.get("winget_id", ""))
    if not wid:
        return False, f"Tidak ada installer otomatis untuk {meta['name']}."

    if bool(meta.get("needs_uac")):
        ps_cmd = (
            f"winget install --id {wid} -e --accept-package-agreements --accept-source-agreements; "
            "Write-Host ''; Read-Host 'Proses selesai. Tekan Enter untuk menutup'"
        )
        _log(f"Meminta izin Administrator (UAC) untuk memasang {meta['name']}...")
        try:
            rc = ctypes.windll.shell32.ShellExecuteW(
                None,
                "runas",
                "powershell.exe",
                f'-NoProfile -ExecutionPolicy Bypass -Command "{ps_cmd}"',
                None,
                1,
            )
            if int(rc) <= 32:
                return False, f"UAC dibatalkan atau gagal menjalankan installer (kode {rc})."
            return True, f"Installer {meta['name']} dijalankan dengan UAC. Tekan Cek Ulang setelah selesai."
        except Exception as exc:
            return False, f"Gagal menjalankan UAC: {exc}"

    winget = shutil.which("winget")
    if not winget:
        return False, "winget tidak ditemukan di Windows ini."

    _log(f"Memasang {meta['name']} ({wid}) via winget...")
    try:
        proc = subprocess.Popen(
            [
                winget, "install", "--id", wid, "-e",
                "--accept-package-agreements", "--accept-source-agreements", "--silent",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=_no_window_flag(),
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            s = line.strip()
            if s:
                _log(s)
        rc = proc.wait(timeout=300)
        cast_server.refresh_external_tools()
        if rc == 0:
            _log(f"{meta['name']} berhasil dipasang.")
            return True, f"{meta['name']} berhasil dipasang."
        return False, f"winget keluar dengan kode {rc} untuk {meta['name']}."
    except Exception as exc:
        return False, f"Gagal memasang {meta['name']}: {exc}"


def get_wifi_band() -> str:
    try:
        r = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True, text=True, timeout=4, creationflags=_no_window_flag(),
        )
        if re.search(r"Band\s*:\s*5\s*GHz", r.stdout, re.I):
            return "5GHz"
        if re.search(r"Band\s*:\s*2\.4\s*GHz", r.stdout, re.I):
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


def load_last_ip() -> str:
    if os.path.isfile(LAST_IP_FILE):
        try:
            return open(LAST_IP_FILE, "r", encoding="utf-8").read().strip()
        except OSError:
            pass
    return ""


def save_last_ip(ip: str) -> None:
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(LAST_IP_FILE, "w", encoding="utf-8") as f:
            f.write(ip.strip())
    except OSError:
        pass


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
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=5, creationflags=_no_window_flag(),
        )
        for line in r.stdout.splitlines():
            ip = line.strip()
            if ip and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    saved = load_last_ip()
    if saved and saved not in ips:
        ips.append(saved)
    return ips


def get_active_wired_headphones() -> List[str]:
    try:
        ps = (
            "Get-PnpDevice -Class AudioEndpoint -Status OK -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -like 'SWD\\MMDEVAPI\\{0.0.0.00000000}*' -and $_.FriendlyName -match 'Headphones' } | "
            "Select-Object -ExpandProperty FriendlyName"
        )
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=4, creationflags=_no_window_flag(),
        )
        return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    except Exception:
        return []


def check_voicemeeter_a1() -> Optional[str]:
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


def configure_voicemeeter_vban(target_ip: str, stream_name: str = "Resonix", port: int = 6980) -> bool:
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


class NativeEngineService:
    """Process wrapper around native Rust zero-GC bin/resonix_engine.exe."""

    def __init__(self, engine_exe: str, capture_exe: str, preferred_port: int = 8765) -> None:
        self.engine_exe = engine_exe
        self.capture_exe = capture_exe
        self.preferred_port = preferred_port
        self.proc: Optional[subprocess.Popen] = None
        self.port: int = 0
        self.url: str = ""
        self.ips: List[Tuple[str, str]] = []
        self._last_stats: Dict[str, object] = {}

    def is_running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def start(self) -> Dict[str, object]:
        if self.is_running():
            return self.stats()
        cmd = [
            self.engine_exe,
            "--capture", self.capture_exe,
            "--assets", ASSETS_DIR,
            "--port", str(self.preferred_port),
            "--no-qr",
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=_no_window_flag(),
        )
        self.proc = proc
        line = ""
        if proc.stdout:
            try:
                line = proc.stdout.readline().strip()
            except Exception:
                line = ""
        if not line.startswith("LISTENING "):
            self.stop()
            raise RuntimeError(f"Rust engine gagal mulai: {line or 'no output'}")
        m = re.search(r"http://([^:\s]+):(\d+)", line)
        if not m:
            self.stop()
            raise RuntimeError(f"Output LISTENING tidak valid: {line}")
        self.url = f"http://{m.group(1)}:{m.group(2)}"
        self.port = int(m.group(2))
        st = self.stats()
        self.ips = st.get("ips", [(m.group(1), "LAN")])  # type: ignore[assignment]
        return st

    def _http_json(self, method: str, path: str, payload: Optional[Dict[str, object]] = None, timeout: float = 1.5) -> Dict[str, object]:
        if not self.port:
            return {}
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def stats(self) -> Dict[str, object]:
        if not self.is_running():
            return {"running": False, "url": "", "ips": [], "port": 0, "device": "-", "sampleRate": 48000, "channels": 2, "mode": "stereo", "listeners": 0, "ffmpeg": bool(cast_server.FFMPEG_EXE), "webrtc": bool(cast_server.WEBRTC_READY), "vban": {"active": False}, "engine": "rust+cpp20"}
        try:
            h = self._http_json("GET", "/health", timeout=0.8)
            raw_ips = h.get("ips") or []
            ips = [(str(pair[0]), str(pair[1])) for pair in raw_ips if isinstance(pair, list) and len(pair) >= 2]
            st = {
                "running": True,
                "url": str(h.get("url", self.url)),
                "ips": ips or self.ips,
                "port": int(h.get("port", self.port)),
                "device": str(h.get("device", "-")),
                "sampleRate": int(h.get("sampleRate", 48000)),
                "channels": int(h.get("channels", 2)),
                "mode": str(h.get("mode", "stereo")),
                "listeners": int(h.get("listeners", 0)),
                "ffmpeg": bool(h.get("ffmpeg", False)),
                "webrtc": bool(h.get("webrtc", False)),
                "vban": dict(h.get("vban", {"active": False})) if isinstance(h.get("vban"), dict) else {"active": False},
                "engine": str(h.get("engine", "rust+cpp20")),
            }
            self._last_stats = st
            return st
        except Exception:
            if self._last_stats:
                return dict(self._last_stats)
            return {"running": True, "url": self.url, "ips": self.ips, "port": self.port, "device": "-", "sampleRate": 48000, "channels": 2, "mode": "stereo", "listeners": 0, "ffmpeg": bool(cast_server.FFMPEG_EXE), "webrtc": bool(cast_server.WEBRTC_READY), "vban": {"active": False}, "engine": "rust+cpp20"}

    def start_vban(self, target_ip: str, port: int = 6980, stream_name: str = "Resonix", bits: int = 24) -> bool:
        try:
            r = self._http_json("POST", "/api/vban/start", {"target": target_ip, "port": port, "stream": stream_name, "bits": bits}, timeout=2.0)
            return bool(r.get("ok", False))
        except Exception:
            return False

    def stop_vban(self) -> None:
        try:
            self._http_json("POST", "/api/vban/stop", {}, timeout=1.5)
        except Exception:
            pass

    def vban_status(self) -> Dict[str, object]:
        st = self.stats()
        vb = st.get("vban")
        return dict(vb) if isinstance(vb, dict) else {"active": False}

    def meter(self) -> Dict[str, object]:
        if not self.is_running() or not self.port:
            z = [0.0] * 64
            return {"active": False, "rmsL": 0.0, "rmsR": 0.0, "peakL": 0.0, "peakR": 0.0, "waveL": z, "waveR": z}
        try:
            return self._http_json("GET", "/api/meter", timeout=0.4)
        except Exception:
            z = [0.0] * 64
            return {"active": False, "rmsL": 0.0, "rmsR": 0.0, "peakL": 0.0, "peakR": 0.0, "waveL": z, "waveR": z}

    def stop(self) -> None:
        proc = self.proc
        if proc and proc.poll() is None:
            try:
                self._http_json("POST", "/api/shutdown", {}, timeout=1.0)
            except Exception:
                pass
            try:
                proc.wait(timeout=2.5)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        self.proc = None
        self.port = 0
        self.url = ""
        self._last_stats = {}


class ResonixController:
    """Shared backend controller for Resonix Desktop GUI and CLI."""

    def __init__(self, preferred_port: int = 8765) -> None:
        self.adb: Optional[str] = find_winget_tool("adb.exe")
        self.scrcpy: Optional[str] = find_winget_tool("scrcpy.exe")
        self.capture_exe: str = resolve_capture_exe() or LOCAL_CAPTURE_BIN
        self.engine_exe: Optional[str] = resolve_engine_exe()
        self.preferred_port = preferred_port
        self.use_native = bool(self.engine_exe)
        self.cast_svc = (
            NativeEngineService(self.engine_exe, self.capture_exe, preferred_port=preferred_port)
            if self.engine_exe
            else cast_server.CastService(self.capture_exe, preferred_port=preferred_port)
        )
        self.scrcpy_proc: Optional[subprocess.Popen] = None
        self.scrcpy_info: Dict[str, str] = {}

    def refresh_tools(self) -> None:
        cast_server.refresh_external_tools()
        self.adb = find_winget_tool("adb.exe")
        self.scrcpy = find_winget_tool("scrcpy.exe")
        cap = resolve_capture_exe()
        if cap:
            self.capture_exe = cap
            self.cast_svc.capture_exe = cap
        if not self.cast_svc.is_running():
            eng = resolve_engine_exe()
            if eng and not isinstance(self.cast_svc, NativeEngineService):
                self.engine_exe = eng
                self.use_native = True
                self.cast_svc = NativeEngineService(eng, self.capture_exe, preferred_port=self.preferred_port)

    # ---- Transmitter (Laptop -> HP) ----
    def start_web_cast(self) -> Tuple[bool, str, Dict[str, object]]:
        if self.cast_svc.is_running():
            st = self.web_cast_status()
            return True, "Transmitter Web sudah aktif.", st
        ok, info = ensure_capture_exe()
        if not ok:
            return False, info, {}
        self.capture_exe = info
        self.cast_svc.capture_exe = info
        try:
            self.cast_svc.start()
            st = self.web_cast_status()
            return True, f"Aktif di {st['url']}", st
        except Exception as exc:
            return False, f"Gagal menyalakan server web: {exc}", {}

    def stop_web_cast(self) -> Tuple[bool, str, Dict[str, object]]:
        if self.cast_svc.is_running():
            self.cast_svc.stop()
            return True, "Transmitter Web & VBAN dihentikan.", {}
        return True, "Transmitter Web sudah mati.", {}

    def setup_usb_reverse(self, port: Optional[int] = None) -> Tuple[bool, str, Dict[str, object]]:
        self.refresh_tools()
        if not self.adb:
            return False, "adb.exe belum terpasang.", {}
        target_port = port or int(self.cast_svc.port or 8765)
        try:
            r = subprocess.run(
                [self.adb, "devices"],
                capture_output=True, text=True, timeout=3, creationflags=_no_window_flag(),
            )
            usb_ser = None
            for line in r.stdout.splitlines():
                m = re.match(r"^([^\s]+)\s+device$", line.strip())
                if m and ":" not in m.group(1):
                    usb_ser = m.group(1)
                    break
            if not usb_ser:
                return False, "Belum ada HP terhubung lewat kabel USB (USB Debugging aktif).", {}
            rv = subprocess.run(
                [self.adb, "-s", usb_ser, "reverse", f"tcp:{target_port}", f"tcp:{target_port}"],
                capture_output=True, text=True, timeout=3, creationflags=_no_window_flag(),
            )
            if rv.returncode != 0:
                return False, (rv.stderr or rv.stdout or "adb reverse gagal").strip(), {}
            usb_url = f"http://127.0.0.1:{target_port}"
            return True, f"USB aktif ({usb_ser}) -> {usb_url}", {"serial": usb_ser, "url": usb_url}
        except Exception as exc:
            return False, f"Error ADB: {exc}", {}

    def web_cast_status(self) -> Dict[str, object]:
        cast_server.refresh_external_tools()
        if not self.cast_svc.is_running():
            return {
                "running": False,
                "url": "",
                "ips": [],
                "port": 0,
                "device": "-",
                "sampleRate": 48000,
                "channels": 2,
                "mode": "stereo",
                "listeners": 0,
                "ffmpeg": bool(cast_server.FFMPEG_EXE),
                "webrtc": bool(cast_server.WEBRTC_READY),
            }
        st = dict(self.cast_svc.stats())
        st["ffmpeg"] = bool(cast_server.FFMPEG_EXE)
        st["webrtc"] = bool(cast_server.WEBRTC_READY)
        return st

    def start_vban(
        self,
        target_ip: str,
        bits: int = 24,
        port: int = 6980,
        stream_name: str = "Resonix",
    ) -> Tuple[bool, str, Dict[str, object]]:
        ip = target_ip.strip()
        if not ip:
            return False, "Masukkan IP HP tujuan VBAN terlebih dahulu.", {}
        if not re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", ip):
            return False, f"Format IP tidak valid: {ip}", {}
        save_last_ip(ip)
        if not self.cast_svc.is_running():
            ok, msg, _ = self.start_web_cast()
            if not ok:
                return False, msg, {}
        b = 16 if int(bits) == 16 else 24
        if isinstance(self.cast_svc, NativeEngineService):
            ok_v = self.cast_svc.start_vban(ip, port=int(port), stream_name=stream_name, bits=b)
            sr = int(self.cast_svc.stats().get("sampleRate", 48000))
        else:
            hub = self.cast_svc.hub
            if not hub:
                return False, "Capture audio belum siap.", {}
            ok_v = hub.vban.start(ip, port=int(port), stream_name=stream_name, bits=b)
            sr = int(hub.sample_rate)
        if ok_v:
            vm_synced = configure_voicemeeter_vban(ip, stream_name, int(port))
            data = {
                "active": True,
                "target": ip,
                "port": int(port),
                "stream": stream_name,
                "bits": b,
                "sampleRate": sr,
                "vmSynced": vm_synced,
            }
            note = " (Voicemeeter OutStream[0] ikut disinkronkan)" if vm_synced else ""
            return True, f"VBAN aktif -> {ip}:{port} ({b}-bit, {sr / 1000:.1f} kHz){note}", data
        return False, f"Gagal memulai VBAN ke {ip}:{port}.", {}

    def stop_vban(self) -> Tuple[bool, str, Dict[str, object]]:
        if isinstance(self.cast_svc, NativeEngineService):
            if self.cast_svc.is_running() and self.cast_svc.vban_status().get("active"):
                self.cast_svc.stop_vban()
                return True, "VBAN dihentikan.", {"active": False}
            return True, "VBAN sudah mati.", {"active": False}
        if self.cast_svc.hub and self.cast_svc.hub.vban.active:
            self.cast_svc.hub.vban.stop()
            return True, "VBAN dihentikan.", {"active": False}
        return True, "VBAN sudah mati.", {"active": False}

    def vban_status(self) -> Dict[str, object]:
        if isinstance(self.cast_svc, NativeEngineService):
            return self.cast_svc.vban_status() if self.cast_svc.is_running() else {"active": False}
        if self.cast_svc.hub:
            return dict(self.cast_svc.hub.vban.status())
        return {"active": False}

    def audio_meter(self) -> Dict[str, object]:
        if isinstance(self.cast_svc, NativeEngineService):
            return self.cast_svc.meter()
        z = [0.0] * 64
        return {"active": False, "rmsL": 0.0, "rmsR": 0.0, "peakL": 0.0, "peakR": 0.0, "waveL": z, "waveR": z}

    def sonobus_installed(self) -> bool:
        return bool(find_sonobus())

    def launch_sonobus(self) -> Tuple[bool, str, Dict[str, object]]:
        exe = find_sonobus()
        if not exe:
            return False, "SonoBus belum terpasang. Gunakan tombol Pasang SonoBus (UAC).", {"installed": False}
        try:
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "SonoBus dibuka. Pilih LAN / Private Group -> PCM 24-bit Lossless.", {"installed": True, "path": exe}
        except Exception as exc:
            return False, f"Gagal membuka SonoBus: {exc}", {"installed": True}

    # ---- Receiver (HP -> Laptop) ----
    def launch_bt_receiver(self) -> Tuple[bool, str, Dict[str, object]]:
        if not is_bt_receiver_installed():
            return False, "Bluetooth Audio Receiver belum terpasang. Buka Setup untuk memasang dari Microsoft Store.", {"installed": False}
        try:
            subprocess.Popen(
                ["cmd", "/c", "start", "", f"shell:AppsFolder\\{BT_APP_ID}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=_no_window_flag(),
            )
            return True, "Bluetooth Audio Receiver dibuka.", {"installed": True}
        except Exception as exc:
            return False, f"Gagal membuka Bluetooth Receiver: {exc}", {"installed": True}

    def _find_mdns_endpoint(self) -> Optional[str]:
        if not self.adb:
            return None
        try:
            r = subprocess.run(
                [self.adb, "mdns", "services"],
                capture_output=True, text=True, timeout=4, creationflags=_no_window_flag(),
            )
            for line in r.stdout.splitlines():
                m = re.search(r"_adb-tls-connect\._tcp\.?\s+(\d+\.\d+\.\d+\.\d+:\d+)", line)
                if m:
                    return m.group(1)
        except Exception:
            pass
        return None

    def _spawn_scrcpy(self, serial: str, mute_phone: bool) -> Tuple[bool, str, Dict[str, object]]:
        if not self.scrcpy:
            return False, "scrcpy.exe belum terpasang.", {}
        self.stop_wifi_receiver()
        ip_only = serial.split(":")[0]
        buf_ms, out_buf_ms, band_label = get_tuning(ip_only)
        env = os.environ.copy()
        env["SDL_AUDIODRIVER"] = "directsound"

        modes = [(mute_phone, False)]
        if not mute_phone:
            modes.append((True, True))

        last_err = ""
        for use_mute, is_fallback in modes:
            src_args = ["--audio-source=output"] if use_mute else ["--audio-source=playback", "--audio-dup"]
            cmd = [
                self.scrcpy, "-s", serial, "--no-window", "--verbosity=error",
                *src_args,
                "--audio-codec=opus", "--audio-bit-rate=128K",
                f"--audio-buffer={buf_ms}", f"--audio-output-buffer={out_buf_ms}",
            ]
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=_no_window_flag(),
            )
            time.sleep(1.3)
            if proc.poll() is None:
                self.scrcpy_proc = proc
                spk = "speaker HP mati" if use_mute else "speaker HP tetap nyala"
                self.scrcpy_info = {"serial": serial, "band": band_label, "buf": f"{buf_ms} ms", "spk": spk}
                note = " (fallback ke mode output biasa)" if is_fallback else ""
                return True, f"LIVE {serial} · {band_label} · {buf_ms} ms · {spk}{note}", dict(self.scrcpy_info)
            try:
                last_err = proc.stderr.read().decode("utf-8", errors="ignore").strip() if proc.stderr else ""
            except Exception:
                last_err = ""
        return False, f"Gagal memulai scrcpy. {last_err}".strip(), {}

    def wifi_receiver_status(self) -> Dict[str, object]:
        running = bool(self.scrcpy_proc and self.scrcpy_proc.poll() is None)
        return {"running": running, **(self.scrcpy_info if running else {})}

    def start_wifi_receiver(self, mute_phone: bool = False) -> Tuple[bool, str, Dict[str, object]]:
        self.refresh_tools()
        if not self.adb or not self.scrcpy:
            return False, "ADB / scrcpy belum terpasang.", {}
        try:
            r = subprocess.run(
                [self.adb, "devices"],
                capture_output=True, text=True, timeout=6, creationflags=_no_window_flag(),
            )
        except Exception as exc:
            return False, f"Gagal menjalankan adb: {exc}", {}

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
            ip_res = subprocess.run(
                [self.adb, "-s", usb_ser, "shell", "ip", "-f", "inet", "addr"],
                capture_output=True, text=True, timeout=5, creationflags=_no_window_flag(),
            )
            m = (re.search(r"wlan0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/", ip_res.stdout)
                 or re.search(r"swlan0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/", ip_res.stdout)
                 or re.search(r"ap0[\s\S]*?inet\s+(\d+\.\d+\.\d+\.\d+)/", ip_res.stdout))
            if m:
                phone_ip = m.group(1)
                save_last_ip(phone_ip)
                subprocess.run([self.adb, "-s", usb_ser, "tcpip", "5555"], capture_output=True, timeout=5, creationflags=_no_window_flag())
                time.sleep(2.0)
                target = f"{phone_ip}:5555"
                subprocess.run([self.adb, "connect", target], capture_output=True, timeout=5, creationflags=_no_window_flag())
                return self._spawn_scrcpy(target, mute_phone)

        if wifi_ser:
            return self._spawn_scrcpy(wifi_ser, mute_phone)

        mdns_ep = self._find_mdns_endpoint()
        if mdns_ep:
            subprocess.run([self.adb, "connect", mdns_ep], capture_output=True, timeout=5, creationflags=_no_window_flag())
            save_last_ip(mdns_ep.split(":")[0])
            return self._spawn_scrcpy(mdns_ep, mute_phone)

        for ip in get_candidate_ips():
            if test_tcp_port(ip, 5555):
                target = f"{ip}:5555"
                cr = subprocess.run([self.adb, "connect", target], capture_output=True, text=True, timeout=5, creationflags=_no_window_flag())
                if "connected to" in cr.stdout.lower() and "cannot connect" not in cr.stdout.lower():
                    save_last_ip(ip)
                    return self._spawn_scrcpy(target, mute_phone)

        return False, "Perangkat belum ditemukan. Aktifkan Hotspot 5 GHz + Wireless debugging, atau lakukan Pair Nirkabel.", {}

    def stop_wifi_receiver(self) -> Tuple[bool, str, Dict[str, object]]:
        if self.scrcpy_proc and self.scrcpy_proc.poll() is None:
            try:
                self.scrcpy_proc.terminate()
                self.scrcpy_proc.wait(timeout=2.5)
            except Exception:
                try:
                    self.scrcpy_proc.kill()
                except Exception:
                    pass
            self.scrcpy_proc = None
            self.scrcpy_info = {}
            return True, "Receiver Hotspot/Wi-Fi dihentikan.", {"running": False}
        self.scrcpy_proc = None
        self.scrcpy_info = {}
        return True, "Receiver Hotspot/Wi-Fi sudah mati.", {"running": False}

    def pair_wireless_adb(
        self,
        pair_addr: str,
        pair_code: str,
        connect_addr: str = "",
        mute_phone: bool = False,
    ) -> Tuple[bool, str, Dict[str, object]]:
        self.refresh_tools()
        if not self.adb:
            return False, "adb.exe belum terpasang.", {}
        pa = pair_addr.strip()
        pc = pair_code.strip()
        if not pa or not pc:
            return False, "Isi IP:Port pairing dan Kode 6 digit.", {}
        try:
            r = subprocess.run(
                [self.adb, "pair", pa, pc],
                capture_output=True, text=True, timeout=15, creationflags=_no_window_flag(),
            )
            out = (r.stdout + r.stderr).strip()
        except Exception as exc:
            return False, f"Gagal pair: {exc}", {}
        if "Successfully paired" not in out:
            return False, f"Pairing gagal: {out}", {}

        time.sleep(2.0)
        ep = connect_addr.strip() or self._find_mdns_endpoint() or ""
        if not ep:
            return True, "Berhasil dipasangkan! Endpoint koneksi tidak terdeteksi otomatis; isi IP:Port koneksi atau tekan Sambungkan Audio HP.", {"paired": True}
        save_last_ip(ep.split(":")[0])
        subprocess.run([self.adb, "connect", ep], capture_output=True, timeout=6, creationflags=_no_window_flag())
        ok, msg, data = self._spawn_scrcpy(ep, mute_phone=mute_phone)
        return ok, (f"Berhasil dipasangkan & {msg}" if ok else f"Berhasil dipasangkan, namun gagal mulai audio: {msg}"), {"paired": True, **data}

    # ---- Multi-Output & Utilitas ----
    def voicemeeter_status(self) -> Dict[str, object]:
        found = find_voicemeeter_exe()
        running = is_voicemeeter_running()
        a1 = check_voicemeeter_a1() if running else None
        wired = get_active_wired_headphones()
        return {
            "installed": bool(found),
            "name": found[1] if found else "Voicemeeter Potato",
            "path": found[0] if found else "",
            "running": running,
            "a1": a1 or "",
            "wiredTip": f"MME: {wired[0]}" if wired else "MME: Headphones / TWS",
        }

    def launch_voicemeeter(self) -> Tuple[bool, str, Dict[str, object]]:
        found = find_voicemeeter_exe()
        if not found:
            return False, "Voicemeeter Potato belum terpasang. Buka Setup untuk memasang (UAC).", {"installed": False}
        exe, name = found
        already = is_voicemeeter_running()
        if not already:
            try:
                subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1.8)
            except Exception as exc:
                return False, f"Gagal membuka {name}: {exc}", {}
        st = self.voicemeeter_status()
        if not already:
            msg = f"{name} dibuka."
        else:
            msg = f"{name} sudah berjalan."
        if st["a1"]:
            msg += f" A1 aktif: {st['a1']}"
        else:
            msg += f" Pilih A1 -> {st['wiredTip']}"
        return True, msg, st

    def run_sound_cleanup(self, restore: bool = False) -> Tuple[bool, str, Dict[str, object]]:
        if not os.path.isfile(CLEANUP_PS1):
            return False, f"Script cleanup tidak ditemukan: {CLEANUP_PS1}", {}
        args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", CLEANUP_PS1, "-NoPause"]
        if restore:
            args.append("-Restore")
        try:
            r = subprocess.run(
                args, capture_output=True, text=True, timeout=30,
                encoding="utf-8", errors="ignore", creationflags=_no_window_flag(),
            )
            out = (r.stdout or "").strip()
            if r.stderr:
                out = (out + "\n" + r.stderr.strip()).strip()
            # Strip ANSI codes if any
            out = re.sub(r"\x1b\[[0-9;]*m", "", out)
            label = "Pemulihan jalur VAIO selesai." if restore else "Perapihan jalur VAIO selesai."
            return r.returncode == 0, label, {"output": out}
        except Exception as exc:
            return False, f"Gagal menjalankan cleanup: {exc}", {}

    def stop_all(self) -> None:
        self.stop_wifi_receiver()
        self.stop_vban()
        self.stop_web_cast()

    def shutdown(self) -> None:
        self.stop_all()
