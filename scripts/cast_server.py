#!/usr/bin/env python3
"""Resonix - Laptop to HP live audio bridge via QR code (100% Python stdlib)."""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import http.client
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from typing import Dict, List, Optional, Tuple

WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
BUILD_TAG = "v7.1"
EXIT_DEVICE_CHANGED = 42

# ---------------------------------------------------------------------------
# Pure-Python ISO/IEC 18004 QR Code Encoder (Byte Mode, ECC Level L, V1-V5)
# ---------------------------------------------------------------------------
# (version, total_codewords, data_codewords, ec_codewords, alignment_centers)
_QR_SPECS = {
    1: (26, 19, 7, []),
    2: (44, 34, 10, [6, 18]),
    3: (70, 55, 15, [6, 22]),
    4: (100, 80, 20, [6, 26]),
    5: (134, 108, 26, [6, 30]),
}

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_encode(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = rem[i]
        if factor != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], factor)
    return rem[len(data):]


def _format_bits_ecc_l(mask: int) -> int:
    # ECC L = 01 (binary)
    data = (0b01 << 3) | mask
    rem = data << 10
    for i in range(14, 9, -1):
        if rem & (1 << i):
            rem ^= 0x537 << (i - 10)
    return ((data << 10) | rem) ^ 0x5412


def _make_qr_codewords(payload: bytes) -> Tuple[int, List[int]]:
    ver = None
    for v in sorted(_QR_SPECS):
        _, data_cw, _, _ = _QR_SPECS[v]
        # 4 bits mode + 8 bits count (V1-V9) + 8*len payload + up to 4 bits terminator
        if len(payload) <= data_cw - 2:
            ver = v
            break
    if ver is None:
        raise ValueError(f"URL too long for QR V1-V5 ({len(payload)} bytes)")

    _, data_cw, ec_cw, _ = _QR_SPECS[ver]
    bits: List[int] = []

    def push(val: int, nbits: int) -> None:
        for i in range(nbits - 1, -1, -1):
            bits.append((val >> i) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload), 8)
    for b in payload:
        push(b, 8)
    max_bits = data_cw * 8
    term_len = min(4, max_bits - len(bits))
    push(0, term_len)
    while len(bits) % 8 != 0:
        bits.append(0)

    data: List[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i:i + 8]:
            byte = (byte << 1) | b
        data.append(byte)

    pad_bytes = (0xEC, 0x11)
    pidx = 0
    while len(data) < data_cw:
        data.append(pad_bytes[pidx & 1])
        pidx += 1

    ec = _rs_encode(data, ec_cw)
    return ver, data + ec


def _place_finder(grid: List[List[int]], func: List[List[bool]], top: int, left: int) -> None:
    size = len(grid)
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = top + dr, left + dc
            if not (0 <= r < size and 0 <= c < size):
                continue
            func[r][c] = True
            if 0 <= dr <= 6 and 0 <= dc <= 6:
                if dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    grid[r][c] = 1
                else:
                    grid[r][c] = 0
            else:
                grid[r][c] = 0


def _place_alignment(grid: List[List[int]], func: List[List[bool]], cr: int, cc: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = cr + dr, cc + dc
            func[r][c] = True
            dist = max(abs(dr), abs(dc))
            grid[r][c] = 1 if dist in (0, 2) else 0


def _apply_format_bits(grid: List[List[int]], func: List[List[bool]], mask: int) -> None:
    size = len(grid)
    bits = _format_bits_ecc_l(mask)
    coords1 = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    coords2 = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for i in range(15):
        bit = (bits >> (14 - i)) & 1
        r1, c1 = coords1[i]
        r2, c2 = coords2[i]
        grid[r1][c1] = bit
        grid[r2][c2] = bit
        func[r1][c1] = True
        func[r2][c2] = True


def _mask_cond(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _penalty(grid: List[List[int]]) -> int:
    size = len(grid)
    score = 0

    # Rule 1: consecutive modules in row/col
    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2

    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3

    # Rule 3: finder-like pattern
    pat1 = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
    pat2 = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
    for r in range(size):
        row = grid[r]
        for c in range(size - 10):
            seg = tuple(row[c:c + 11])
            if seg == pat1 or seg == pat2:
                score += 40
    for c in range(size):
        for r in range(size - 10):
            seg = tuple(grid[r + k][c] for k in range(11))
            if seg == pat1 or seg == pat2:
                score += 40

    # Rule 4: dark ratio
    dark = sum(sum(row) for row in grid)
    total = size * size
    percent = (dark * 100) / total
    score += int(abs(percent - 50) // 5) * 10
    return score


def encode_qr(text: str) -> List[List[int]]:
    ver, codewords = _make_qr_codewords(text.encode("utf-8"))
    size = 17 + 4 * ver
    grid = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    # Finder patterns + separators
    _place_finder(grid, func, 0, 0)
    _place_finder(grid, func, 0, size - 7)
    _place_finder(grid, func, size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        bit = 1 if i % 2 == 0 else 0
        grid[6][i] = bit
        func[6][i] = True
        grid[i][6] = bit
        func[i][6] = True

    # Alignment patterns
    centers = _QR_SPECS[ver][3]
    for cr in centers:
        for cc in centers:
            if (cr <= 8 and cc <= 8) or (cr <= 8 and cc >= size - 9) or (cr >= size - 9 and cc <= 8):
                continue
            _place_alignment(grid, func, cr, cc)

    # Dark module
    grid[size - 8][8] = 1
    func[size - 8][8] = True

    # Reserve format info modules
    _apply_format_bits(grid, func, 0)

    # Zig-zag data placement
    bit_stream: List[int] = []
    for cw in codewords:
        for i in range(7, -1, -1):
            bit_stream.append((cw >> i) & 1)

    bidx = 0
    upward = True
    c = size - 1
    while c > 0:
        if c == 6:
            c -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                col = c + dc
                if not func[r][col]:
                    grid[r][col] = bit_stream[bidx] if bidx < len(bit_stream) else 0
                    bidx += 1
        upward = not upward
        c -= 2

    # Choose best mask 0..7
    best_grid = None
    best_score = 10**9
    for mask in range(8):
        cand = [row[:] for row in grid]
        for r in range(size):
            for col in range(size):
                if not func[r][col] and _mask_cond(mask, r, col):
                    cand[r][col] ^= 1
        _apply_format_bits(cand, [[False] * size for _ in range(size)], mask)
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand

    return best_grid  # type: ignore[return-value]


def enable_windows_vt() -> None:
    if os.name != "nt":
        return
    try:
        k32 = ctypes.windll.kernel32
        handle = k32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if k32.GetConsoleMode(handle, ctypes.byref(mode)):
            k32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass


def render_qr_terminal(matrix: List[List[int]], quiet: int = 2) -> str:
    size = len(matrix)
    total = size + quiet * 2
    padded = [[0] * total for _ in range(total)]
    for r in range(size):
        for c in range(size):
            padded[r + quiet][c + quiet] = matrix[r][c]

    lines: List[str] = []
    # Foreground black (30), bright white background (107)
    # 1 = black module, 0 = white module
    for r in range(0, total, 2):
        row_chars: List[str] = []
        for c in range(total):
            top = padded[r][c]
            bot = padded[r + 1][c] if (r + 1) < total else 0
            if top == 1 and bot == 1:
                row_chars.append("\u2588")  # █
            elif top == 1 and bot == 0:
                row_chars.append("\u2580")  # ▀
            elif top == 0 and bot == 1:
                row_chars.append("\u2584")  # ▄
            else:
                row_chars.append(" ")
        lines.append("  \x1b[30;107m" + "".join(row_chars) + "\x1b[0m")
    return "\n".join(lines)


def write_qr_png(matrix: List[List[int]], out_path: str, scale: int = 8, quiet: int = 4) -> None:
    size = len(matrix)
    total = (size + quiet * 2) * scale
    raw = bytearray()
    for py in range(total):
        raw.append(0)  # filter type 0
        mr = py // scale - quiet
        for px in range(total):
            mc = px // scale - quiet
            dark = (0 <= mr < size and 0 <= mc < size and matrix[mr][mc] == 1)
            raw.append(0 if dark else 255)

    def chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", total, total, 8, 0, 0, 0, 0)  # 8-bit grayscale
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(png)


# ---------------------------------------------------------------------------
# Local Network IP Auto-Detection
# ---------------------------------------------------------------------------
def detect_local_ips() -> List[Tuple[str, str]]:
    """Returns prioritized list of (ip, label) excluding loopback/virtual NICs."""
    virtual_re = re.compile(
        r"virtualbox|hyper-v|wsl|vethernet|docker|vmware|tailscale|zerotier|loopback|bluetooth",
        re.IGNORECASE,
    )
    results: List[Tuple[int, str, str]] = []

    try:
        ps_cmd = (
            "Get-NetAdapter | Where-Object { $_.Status -eq 'Up' } | ForEach-Object { "
            "$ad = $_; "
            "Get-NetIPAddress -InterfaceIndex $ad.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object { "
            "[PSCustomObject]@{ IP=$_.IPAddress; Name=$ad.Name; Desc=$ad.InterfaceDescription } "
            "} } | ConvertTo-Json -Compress"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True, text=True, timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict):
                parsed = [parsed]
            for entry in parsed:
                ip = str(entry.get("IP", "")).strip()
                name = str(entry.get("Name", "")).strip()
                desc = str(entry.get("Desc", "")).strip()
                if not ip or ip.startswith("127.") or ip.startswith("169.254.") or ip.startswith("192.168.56."):
                    continue
                if virtual_re.search(name) or virtual_re.search(desc):
                    continue
                if ip == "192.168.137.1":
                    prio, label = 0, "Hotspot Laptop"
                elif re.search(r"wi-?fi|wlan|wireless", name + " " + desc, re.IGNORECASE):
                    prio, label = 1, name
                else:
                    prio, label = 2, name
                results.append((prio, ip, label))
    except Exception:
        pass

    if not results:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127.") and not ip.startswith("192.168.56."):
                results.append((2, ip, "LAN"))
        except Exception:
            pass

    results.sort(key=lambda item: (item[0], item[1]))
    seen = set()
    unique: List[Tuple[str, str]] = []
    for _, ip, label in results:
        if ip not in seen:
            seen.add(ip)
            unique.append((ip, label))
    if not unique:
        unique.append(("127.0.0.1", "Local"))
    return unique


# ---------------------------------------------------------------------------
# Mobile Web Audio Player (Plain HTTP + WS, Zero External Dependencies)
# ---------------------------------------------------------------------------
def _load_player_html() -> str:
    _p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "player.html")
    if os.path.isfile(_p):
        with open(_p, "r", encoding="utf-8") as _f:
            return _f.read()
    return ""


PLAYER_HTML = _load_player_html()


# ---------------------------------------------------------------------------
# RFC 6455 Framing, Surround Spatializer & NTP-Synced Multi-Client Broadcaster
# ---------------------------------------------------------------------------
ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
    '<image href="/icon.png" x="0" y="0" width="200" height="200" preserveAspectRatio="xMidYMid meet"/></svg>'
)


def ws_frame(opcode: int, payload: bytes) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + payload


def ws_recv_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except OSError:
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def ws_read_frame(sock: socket.socket) -> Optional[Tuple[int, bytes]]:
    hdr = ws_recv_exact(sock, 2)
    if not hdr:
        return None
    opcode = hdr[0] & 0x0F
    masked = (hdr[1] & 0x80) != 0
    length = hdr[1] & 0x7F
    if length == 126:
        ext = ws_recv_exact(sock, 2)
        if not ext:
            return None
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = ws_recv_exact(sock, 8)
        if not ext:
            return None
        length = struct.unpack("!Q", ext)[0]
    if length > 1024 * 1024:
        return None
    mask_key = ws_recv_exact(sock, 4) if masked else None
    if masked and not mask_key:
        return None
    payload = ws_recv_exact(sock, length) if length > 0 else b""
    if payload is None:
        return None
    if masked and mask_key:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return opcode, payload


ASSETS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
ICON_PNG_PATH = os.path.join(ASSETS_DIR, "resonix_256.png")
LOGO_PNG_PATH = os.path.join(ASSETS_DIR, "resonix_logo_512.png")


def find_ffmpeg() -> Optional[str]:
    hit = shutil.which("ffmpeg")
    if hit and os.path.isfile(hit):
        return hit
    pkg_root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if os.path.isdir(pkg_root):
        try:
            for entry in os.listdir(pkg_root):
                if "ffmpeg" not in entry.lower():
                    continue
                for r, _, files in os.walk(os.path.join(pkg_root, entry)):
                    if "ffmpeg.exe" in files:
                        return os.path.join(r, "ffmpeg.exe")
        except OSError:
            pass
    return None


FFMPEG_EXE: Optional[str] = find_ffmpeg()


def find_mediamtx() -> Optional[str]:
    hit = shutil.which("mediamtx")
    if hit and os.path.isfile(hit):
        return hit
    local_bin = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Resonix", "bin", "mediamtx.exe")
    if os.path.isfile(local_bin):
        return local_bin
    pkg_root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if os.path.isdir(pkg_root):
        try:
            for entry in os.listdir(pkg_root):
                if "mediamtx" not in entry.lower():
                    continue
                for r, _, files in os.walk(os.path.join(pkg_root, entry)):
                    if "mediamtx.exe" in files:
                        return os.path.join(r, "mediamtx.exe")
        except OSError:
            pass
    return None


MEDIAMTX_EXE: Optional[str] = find_mediamtx()
WEBRTC_READY: bool = bool(FFMPEG_EXE and MEDIAMTX_EXE)


def refresh_external_tools() -> Tuple[bool, bool]:
    """Re-detect FFmpeg & MediaMTX after in-app installation without restarting."""
    global FFMPEG_EXE, MEDIAMTX_EXE, WEBRTC_READY
    FFMPEG_EXE = find_ffmpeg()
    MEDIAMTX_EXE = find_mediamtx()
    WEBRTC_READY = bool(FFMPEG_EXE and MEDIAMTX_EXE)
    return bool(FFMPEG_EXE), bool(MEDIAMTX_EXE)

_VBAN_SR_TABLE = [
    6000, 12000, 24000, 48000, 96000, 192000, 384000,
    8000, 16000, 32000, 64000, 128000, 256000, 512000,
    11025, 22050, 44100, 88200, 176400, 352800, 705600,
]


def _pick_free_tcp_port(start: int, host: str = "127.0.0.1") -> int:
    for p in range(start, start + 40):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind((host, p))
            return p
        except OSError:
            pass
        finally:
            s.close()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind((host, 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _pick_free_udp_pair(ext_start: int = 8189, mtx_start: int = 8190) -> Tuple[int, int]:
    for off in range(0, 60, 2):
        ep, mp = ext_start + off, mtx_start + off
        s1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s1.bind(("0.0.0.0", ep))
            s2.bind(("127.0.0.1", mp))
            return ep, mp
        except OSError:
            pass
        finally:
            s1.close()
            s2.close()
    return ext_start, mtx_start


class UdpRelay:
    """Firewall-safe UDP relay using python.exe's existing Public/Private Allow rule -> loopback MediaMTX."""

    def __init__(self, ext_port: int, target_port: int) -> None:
        self.ext_port = ext_port
        self.target_port = target_port
        self.last_activity = time.monotonic()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._peers: Dict[Tuple[str, int], Tuple[socket.socket, List[float]]] = {}
        self.ext_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.ext_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
        self.ext_sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
        self.ext_sock.bind(("0.0.0.0", ext_port))
        self.ext_sock.settimeout(0.5)
        threading.Thread(target=self._rx_loop, daemon=True).start()

    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self.ext_sock.recvfrom(65535)
            except socket.timeout:
                self._prune_idle()
                continue
            except OSError:
                break
            now = time.monotonic()
            self.last_activity = now
            with self._lock:
                entry = self._peers.get(addr)
                if entry is None:
                    if len(self._peers) >= 32:
                        oldest_k = min(self._peers.keys(), key=lambda k: self._peers[k][1][0])
                        old_s, _ = self._peers.pop(oldest_k)
                        try:
                            old_s.close()
                        except OSError:
                            pass
                    ps = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    ps.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
                    ps.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
                    ps.settimeout(1.0)
                    ts_box = [now]
                    self._peers[addr] = (ps, ts_box)
                    threading.Thread(target=self._peer_loop, args=(addr, ps, ts_box), daemon=True).start()
                else:
                    ps, ts_box = entry
                    ts_box[0] = now
            try:
                ps.sendto(data, ("127.0.0.1", self.target_port))
            except OSError:
                pass

    def _peer_loop(self, addr: Tuple[str, int], ps: socket.socket, ts_box: List[float]) -> None:
        while not self._stop.is_set():
            try:
                data, _ = ps.recvfrom(65535)
            except socket.timeout:
                if time.monotonic() - ts_box[0] > 45.0:
                    break
                continue
            except OSError:
                break
            now = time.monotonic()
            ts_box[0] = now
            self.last_activity = now
            try:
                self.ext_sock.sendto(data, addr)
            except OSError:
                break
        with self._lock:
            cur = self._peers.get(addr)
            if cur and cur[0] is ps:
                self._peers.pop(addr, None)
        try:
            ps.close()
        except OSError:
            pass

    def _prune_idle(self) -> None:
        now = time.monotonic()
        with self._lock:
            dead = [k for k, (_, ts_box) in self._peers.items() if now - ts_box[0] > 45.0]
            for k in dead:
                ps, _ = self._peers.pop(k)
                try:
                    ps.close()
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        try:
            self.ext_sock.close()
        except OSError:
            pass
        with self._lock:
            peers = list(self._peers.values())
            self._peers.clear()
        for ps, _ in peers:
            try:
                ps.close()
            except OSError:
                pass


class WebRtcHub:
    """On-demand MediaMTX + ffmpeg Opus 510k RTSP publisher + firewall-safe UDP relay (WHEP)."""

    def __init__(self, hub: "AudioBroadcaster") -> None:
        self.hub = hub
        self.lock = threading.Lock()
        self.mtx_proc: Optional[subprocess.Popen] = None
        self.ff_proc: Optional[subprocess.Popen] = None
        self.relay: Optional[UdpRelay] = None
        self.sub_q: Optional[queue.Queue] = None
        self.tmp_dir: str = ""
        self.rtsp_port: int = 8554
        self.whep_port: int = 8889
        self.ext_udp_port: int = 8189
        self.mtx_udp_port: int = 8190
        self.last_hit: float = 0.0
        self._stop_ev = threading.Event()
        self._watcher_running = False

    def ensure_running(self, host_ips: List[str]) -> bool:
        if not WEBRTC_READY:
            return False
        with self.lock:
            now = time.monotonic()
            self.last_hit = now
            if self.mtx_proc and self.mtx_proc.poll() is None and self.ff_proc and self.ff_proc.poll() is None and self.relay:
                return True
            self._stop_locked()
            self._stop_ev.clear()
            self.rtsp_port = _pick_free_tcp_port(8554)
            self.whep_port = _pick_free_tcp_port(8889)
            self.ext_udp_port, self.mtx_udp_port = _pick_free_udp_pair(8189, 8190)

            hosts: List[str] = []
            for ip in list(host_ips) + ["127.0.0.1"]:
                if ip and ip not in hosts:
                    hosts.append(ip)
            self.tmp_dir = tempfile.mkdtemp(prefix="resonix_mtx_")
            cfg_path = os.path.join(self.tmp_dir, "mediamtx.yml")
            hosts_yaml = "\n".join(f"  - {h}" for h in hosts)
            cfg_txt = (
                "logLevel: error\n"
                "rtsp: yes\n"
                f"rtspAddress: 127.0.0.1:{self.rtsp_port}\n"
                "rtmp: no\n"
                "hls: no\n"
                "srt: no\n"
                "webrtc: yes\n"
                f"webrtcAddress: 127.0.0.1:{self.whep_port}\n"
                "webrtcEncryption: no\n"
                f"webrtcLocalUDPAddress: 127.0.0.1:{self.mtx_udp_port}\n"
                'webrtcLocalTCPAddress: ""\n'
                "webrtcIPsFromInterfaces: no\n"
                "webrtcAdditionalHosts:\n"
                f"{hosts_yaml}\n"
                "paths:\n"
                "  resonix: {}\n"
            )
            with open(cfg_path, "w", encoding="ascii") as f:
                f.write(cfg_txt)

            try:
                self.relay = UdpRelay(self.ext_udp_port, self.mtx_udp_port)
                self.mtx_proc = subprocess.Popen(
                    [str(MEDIAMTX_EXE), cfg_path],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    cwd=self.tmp_dir,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                self._stop_locked()
                return False

            # Wait up to 2.5s for MediaMTX RTSP TCP port
            ready = False
            dl = time.monotonic() + 2.5
            while time.monotonic() < dl:
                if self.mtx_proc.poll() is not None:
                    break
                try:
                    ts = socket.create_connection(("127.0.0.1", self.rtsp_port), timeout=0.2)
                    ts.close()
                    ready = True
                    break
                except OSError:
                    time.sleep(0.05)
            if not ready:
                self._stop_locked()
                return False

            sr = int(self.hub.sample_rate or 48000)
            ff_cmd = [
                str(FFMPEG_EXE), "-hide_banner", "-loglevel", "error",
                "-fflags", "+nobuffer", "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "pipe:0",
                "-c:a", "libopus", "-b:a", "510k", "-vbr", "off", "-frame_duration", "20",
                "-application", "audio", "-ar", "48000",
                "-f", "rtsp", "-rtsp_transport", "tcp",
                f"rtsp://127.0.0.1:{self.rtsp_port}/resonix",
            ]
            try:
                ff = subprocess.Popen(
                    ff_cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                self._stop_locked()
                return False
            self.ff_proc = ff
            sub_q = self.hub.add_pcm_sub()
            self.sub_q = sub_q

            def _feed() -> None:
                try:
                    stdin = ff.stdin
                    while not self._stop_ev.is_set() and ff.poll() is None:
                        try:
                            item = sub_q.get(timeout=0.4)
                        except queue.Empty:
                            continue
                        if item is None:
                            break
                        if stdin:
                            stdin.write(item)
                            stdin.flush()
                except Exception:
                    pass
                finally:
                    if ff.stdin:
                        try:
                            ff.stdin.close()
                        except Exception:
                            pass

            threading.Thread(target=_feed, daemon=True).start()

            if not self._watcher_running:
                self._watcher_running = True

                def _watch() -> None:
                    while True:
                        time.sleep(2.5)
                        with self.lock:
                            if not self.mtx_proc and not self.ff_proc:
                                self._watcher_running = False
                                return
                            idle_hit = time.monotonic() - self.last_hit
                            idle_udp = (time.monotonic() - self.relay.last_activity) if self.relay else idle_hit
                            if self.hub.stop_event.is_set() or (idle_hit > 25.0 and idle_udp > 25.0):
                                self._stop_locked()
                                self._watcher_running = False
                                return

                threading.Thread(target=_watch, daemon=True).start()
            return True

    def proxy_whep(self, offer_sdp: bytes, host_ips: List[str]) -> Tuple[int, bytes, str]:
        if not self.ensure_running(host_ips):
            return 503, b"WebRTC unavailable", ""
        status = 502
        body = b""
        loc = ""
        for _ in range(10):
            with self.lock:
                self.last_hit = time.monotonic()
                wp = self.whep_port
                mp = self.mtx_udp_port
                ep = self.ext_udp_port
            try:
                hc = http.client.HTTPConnection("127.0.0.1", wp, timeout=3.0)
                hc.request("POST", "/resonix/whep", body=offer_sdp, headers={"Content-Type": "application/sdp"})
                resp = hc.getresponse()
                status = resp.status
                body = resp.read()
                loc = resp.getheader("Location", "") or ""
                hc.close()
            except Exception:
                status = 502
                body = b"WHEP proxy error"
            if status in (200, 201):
                txt = body.decode("utf-8", errors="ignore")
                # Rewrite MediaMTX loopback UDP candidate port to Python's firewall-allowed relay port
                txt = re.sub(
                    rf"(a=candidate:\S+\s+\d+\s+udp\s+\d+\s+\S+\s+){mp}\b",
                    rf"\g<1>{ep}",
                    txt,
                    flags=re.I,
                )
                # Force full stereo 510 kbps Opus decoding hints on Safari & Chrome
                if "maxaveragebitrate=" not in txt:
                    txt = re.sub(
                        r"(a=fmtp:\d+\s+[^\r\n]*minptime=\d+[^\r\n]*)",
                        lambda m: m.group(1) if "stereo=" in m.group(1) else (m.group(1) + ";stereo=1;sprop-stereo=1;maxaveragebitrate=510000;cbr=1"),
                        txt,
                        flags=re.I,
                    )
                    if "maxaveragebitrate=" not in txt:
                        txt = re.sub(
                            r"(a=fmtp:\d+\s+[^\r\n]+)",
                            r"\1;stereo=1;sprop-stereo=1;maxaveragebitrate=510000;cbr=1",
                            txt,
                            count=1,
                            flags=re.I,
                        )
                return status, txt.encode("utf-8"), loc
            if status == 404:
                time.sleep(0.25)
                continue
            break
        return status, body, loc

    def _stop_locked(self) -> None:
        self._stop_ev.set()
        if self.sub_q is not None:
            self.hub.remove_pcm_sub(self.sub_q)
            self.sub_q = None
        for p in (self.ff_proc, self.mtx_proc):
            if p and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=1.5)
                except Exception:
                    try:
                        p.kill()
                        p.wait(timeout=1.0)
                    except Exception:
                        pass
        self.ff_proc = None
        self.mtx_proc = None
        if self.relay:
            self.relay.stop()
            self.relay = None
        if self.tmp_dir:
            shutil.rmtree(self.tmp_dir, ignore_errors=True)
            self.tmp_dir = ""

    def stop(self) -> None:
        with self.lock:
            self._stop_locked()


class VbanUdpSender:
    """Built-in pure-Python VBAN UDP sender (port 6980, 128f/pkt zero-fragmentation MTU)."""

    def __init__(self, hub: "AudioBroadcaster") -> None:
        self.hub = hub
        self.lock = threading.Lock()
        self.active = False
        self.target = ""
        self.port = 6980
        self.stream_name = "Resonix"
        self.bits = 24
        self._stop_ev = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._sub_q: Optional[queue.Queue] = None

    def start(self, target_ip: str, port: int = 6980, stream_name: str = "Resonix", bits: int = 24) -> bool:
        ip = (target_ip or "").strip()
        if not ip:
            return False
        self.stop()
        with self.lock:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
                # Quick address validation
                addr = socket.gethostbyname(ip)
            except OSError:
                return False
            self.target = addr
            self.port = int(port)
            self.stream_name = (stream_name or "Resonix")[:16]
            self.bits = 16 if bits == 16 else 24
            self._sock = sock
            self._stop_ev.clear()
            sub_q = self.hub.add_pcm_sub()
            self._sub_q = sub_q
            self.active = True

            def _loop() -> None:
                pkt_frames = 128  # 796B @ 24-bit, 540B @ 16-bit -> zero IP fragmentation!
                pkt_bytes_f32 = pkt_frames * 2 * 4
                name16 = self.stream_name.encode("ascii", errors="ignore").ljust(16, b"\x00")[:16]
                fmt_byte = 1 if self.bits == 16 else 2  # VBAN_DATATYPE_INT16 / INT24
                frame_cnt = 0
                rem = bytearray()
                while not self._stop_ev.is_set() and not self.hub.stop_event.is_set():
                    try:
                        chunk = sub_q.get(timeout=0.4)
                    except queue.Empty:
                        continue
                    if chunk is None:
                        break
                    sr = int(self.hub.sample_rate or 48000)
                    sr_idx = _VBAN_SR_TABLE.index(sr) if sr in _VBAN_SR_TABLE else 3
                    rem.extend(chunk)
                    while len(rem) >= pkt_bytes_f32 and not self._stop_ev.is_set():
                        raw = bytes(rem[:pkt_bytes_f32])
                        del rem[:pkt_bytes_f32]
                        if _np is not None:
                            arr = _np.frombuffer(raw, dtype="<f4")
                            if self.bits == 16:
                                pcm = (_np.clip(arr, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                            else:
                                i32 = (_np.clip(arr, -1.0, 1.0) * 8388607.0).astype("<i4")
                                pcm = i32.view("<u1").reshape(-1, 4)[:, :3].tobytes()
                        else:
                            vals = struct.unpack("<" + "f" * (len(raw) // 4), raw)
                            if self.bits == 16:
                                pcm = struct.pack("<" + "h" * len(vals), *(int(max(-1.0, min(1.0, v)) * 32767.0) for v in vals))
                            else:
                                b = bytearray()
                                for v in vals:
                                    iv = int(max(-1.0, min(1.0, v)) * 8388607.0)
                                    b.extend(struct.pack("<i", iv)[:3])
                                pcm = bytes(b)
                        hdr = struct.pack("<4sBBBB16sI", b"VBAN", sr_idx & 0x1F, pkt_frames - 1, 1, fmt_byte, name16, frame_cnt & 0xFFFFFFFF)
                        try:
                            sock.sendto(hdr + pcm, (addr, self.port))
                        except OSError:
                            return
                        frame_cnt = (frame_cnt + 1) & 0xFFFFFFFF

            threading.Thread(target=_loop, daemon=True).start()
            return True

    def stop(self) -> None:
        with self.lock:
            self._stop_ev.set()
            self.active = False
            if self._sub_q is not None:
                self.hub.remove_pcm_sub(self._sub_q)
                self._sub_q = None
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None

    def status(self) -> Dict[str, object]:
        with self.lock:
            return {
                "active": self.active,
                "target": self.target,
                "port": self.port,
                "stream": self.stream_name,
                "bits": self.bits,
            }


def build_streaming_wav_header(sample_rate: int, channels: int, bits: int) -> bytes:
    """Infinite live IEEE Float WAV header (format=3, 32-bit or 64-bit float)."""
    block_align = channels * (bits // 8)
    byte_rate = sample_rate * block_align
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 0xFFFFFFFF, b"WAVE",
        b"fmt ", 16, 3, channels, sample_rate, byte_rate, block_align, bits,
        b"data", 0xFFFFFFFF,
    )


def _build_keepalive_wav() -> bytes:
    # 8s 48kHz stereo 20Hz subsonic carrier (~-42.7 dBFS, 160 exact cycles -> zero loop click).
    # Satisfies Chromium's >=5s MediaSession duration & audible power threshold and iOS AVAudioSession
    # while remaining >35 dB below human hearing threshold at 20 Hz.
    import math
    sr = 48000
    channels = 2
    duration_s = 8
    frames = sr * duration_s
    freq = 20.0
    amp = 240.0
    try:
        import numpy as np
        t = np.arange(frames, dtype=np.float64) / float(sr)
        mono = np.round(np.sin(2.0 * math.pi * freq * t) * amp).astype("<i2")
        stereo = np.empty(frames * 2, dtype="<i2")
        stereo[0::2] = mono
        stereo[1::2] = mono
        pcm_bytes = stereo.tobytes()
    except Exception:
        buf = bytearray(frames * channels * 2)
        two_pi_f = 2.0 * math.pi * freq / float(sr)
        for i in range(frames):
            s = int(round(math.sin(two_pi_f * i) * amp))
            struct.pack_into("<hh", buf, i * 4, s, s)
        pcm_bytes = bytes(buf)
    data_len = len(pcm_bytes)
    hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_len, b"WAVE",
        b"fmt ", 16, 1, channels, sr, sr * channels * 2, channels * 2, 16,
        b"data", data_len,
    )
    return hdr + pcm_bytes


KEEPALIVE_WAV = _build_keepalive_wav()


class HlsAlacProducer:
    """On-demand shared Apple Lossless (ALAC 24-bit) HLS generator for iOS Safari Native playback."""

    def __init__(self, hub: "AudioBroadcaster") -> None:
        self.hub = hub
        self.lock = threading.Lock()
        self.proc: Optional[subprocess.Popen] = None
        self.sub_q: Optional[queue.Queue] = None
        self.hls_dir: str = ""
        self.last_hit: float = 0.0
        self._stop_ev = threading.Event()
        self._watcher_running = False

    def ensure_running(self) -> bool:
        if not FFMPEG_EXE:
            return False
        with self.lock:
            self.last_hit = time.monotonic()
            if self.proc and self.proc.poll() is None and self.hls_dir and os.path.isdir(self.hls_dir):
                return True
            self._stop_locked()
            self._stop_ev.clear()
            self.hls_dir = tempfile.mkdtemp(prefix="resonix_hls_")
            sr = int(self.hub.sample_rate or 48000)
            cmd = [
                FFMPEG_EXE, "-hide_banner", "-loglevel", "error", "-fflags", "+nobuffer",
                "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "pipe:0",
                "-af", "highpass=f=68,volume=1.55,alimiter=limit=0.96:attack=3:release=80",
                "-c:a", "alac", "-sample_fmt", "s32p",
                "-f", "hls", "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
                "-hls_time", "0.5", "-hls_list_size", "5",
                "-hls_flags", "delete_segments+independent_segments+omit_endlist",
                "live.m3u8",
            ]
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    cwd=self.hls_dir,
                    bufsize=0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                shutil.rmtree(self.hls_dir, ignore_errors=True)
                self.hls_dir = ""
                return False
            self.proc = proc
            sub_q = self.hub.add_pcm_sub()
            self.sub_q = sub_q

            def _feed() -> None:
                try:
                    stdin = proc.stdin
                    while not self._stop_ev.is_set() and proc.poll() is None:
                        try:
                            item = sub_q.get(timeout=0.4)
                        except queue.Empty:
                            continue
                        if item is None:
                            break
                        if stdin:
                            stdin.write(item)
                            stdin.flush()
                except Exception:
                    pass
                finally:
                    if proc.stdin:
                        try:
                            proc.stdin.close()
                        except Exception:
                            pass

            threading.Thread(target=_feed, daemon=True).start()

            if not self._watcher_running:
                self._watcher_running = True

                def _watch() -> None:
                    while True:
                        time.sleep(2.0)
                        with self.lock:
                            if not self.proc:
                                self._watcher_running = False
                                return
                            if self.hub.stop_event.is_set() or (time.monotonic() - self.last_hit > 15.0):
                                self._stop_locked()
                                self._watcher_running = False
                                return

                threading.Thread(target=_watch, daemon=True).start()
            return True

    def wait_ready(self, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                d = self.hls_dir
                p = self.proc
            if not d or not p or p.poll() is not None:
                return False
            m3u8 = os.path.join(d, "live.m3u8")
            init_mp4 = os.path.join(d, "init.mp4")
            if os.path.isfile(init_mp4) and os.path.isfile(m3u8):
                try:
                    txt = open(m3u8, "r", encoding="utf-8", errors="ignore").read()
                    if ".m4s" in txt:
                        return True
                except OSError:
                    pass
            time.sleep(0.05)
        return False

    def _stop_locked(self) -> None:
        self._stop_ev.set()
        if self.sub_q is not None:
            self.hub.remove_pcm_sub(self.sub_q)
            self.sub_q = None
        proc = self.proc
        self.proc = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1)
                except Exception:
                    pass
        if self.hls_dir:
            shutil.rmtree(self.hls_dir, ignore_errors=True)
            self.hls_dir = ""

    def stop(self) -> None:
        with self.lock:
            self._stop_locked()

try:
    import numpy as _np
except Exception:
    _np = None

_TAPS_LOW = (0.10, 0.25, 0.30, 0.25, 0.10)
_TAPS_STD = (0.125, 0.25, 0.25, 0.25, 0.125)
_LEGACY_QUALITY = {"sd": "std", "hd": "hires"}
_TAG_MAP = {"low": 0x14, "std": 0x12, "cd": 0x11, "hires": 0x13}
_MONO_TAG_MAP = {"low": 0x24, "std": 0x22, "cd": 0x21, "hires": 0x23}


def _fir_decimate_np(stereo, taps, step: int):
    pad = _np.pad(stereo, ((2, 2), (0, 0)), mode="edge")
    filt = (
        taps[0] * pad[:-4]
        + taps[1] * pad[1:-3]
        + taps[2] * pad[2:-2]
        + taps[3] * pad[3:-1]
        + taps[4] * pad[4:]
    )
    usable = (filt.shape[0] // step) * step
    return filt[:usable:step]


def _fir_decimate_py(stereo_l: List[float], stereo_r: List[float], taps: Tuple[float, ...], step: int) -> bytearray:
    n = len(stereo_l)
    usable = (n // step) * step
    out = bytearray()
    if usable <= 0:
        return out
    t0, t1, t2, t3, t4 = taps
    for i in range(0, usable, step):
        l_acc = 0.0
        r_acc = 0.0
        for t_idx, w in ((i - 2, t0), (i - 1, t1), (i, t2), (i + 1, t3), (i + 2, t4)):
            k = 0 if t_idx < 0 else (n - 1 if t_idx >= n else t_idx)
            l_acc += w * stereo_l[k]
            r_acc += w * stereo_r[k]
        l_acc = -1.0 if l_acc < -1.0 else (1.0 if l_acc > 1.0 else l_acc)
        r_acc = -1.0 if r_acc < -1.0 else (1.0 if r_acc > 1.0 else r_acc)
        out += struct.pack("<hh", int(l_acc * 32767.0), int(r_acc * 32767.0))
    return out


def encode_stamped_stereo(raw_stereo_f32: bytes, quality: str, seq: int, srv_ms: float) -> bytes:
    """16-byte aligned header (<BBHId: tag, flags, 0, seq, srv_ms) + stereo payload.
    Hi-Res (0x13) uses flags=1 planar float32 [L0..Ln-1, R0..Rn-1] for zero-loop decode on phone.
    """
    q = _LEGACY_QUALITY.get(quality, quality)
    if q not in _TAG_MAP:
        q = "hires"
    tag = _TAG_MAP[q]

    if q == "hires":
        if _np is not None:
            arr = _np.frombuffer(raw_stereo_f32, dtype="<f4")
            frames = (arr.size // 2) * 2
            planar = _np.ascontiguousarray(arr[:frames].reshape(-1, 2).T)
            hdr = struct.pack("<BBHId", tag, 1, 0, seq & 0xFFFFFFFF, float(srv_ms))
            return hdr + planar.tobytes()
        hdr = struct.pack("<BBHId", tag, 0, 0, seq & 0xFFFFFFFF, float(srv_ms))
        return hdr + raw_stereo_f32

    hdr = struct.pack("<BBHId", tag, 0, 0, seq & 0xFFFFFFFF, float(srv_ms))
    if _np is not None:
        arr = _np.frombuffer(raw_stereo_f32, dtype="<f4")
        frames = (arr.size // 2) * 2
        stereo = arr[:frames].reshape(-1, 2)
        if q == "low":
            dec = _fir_decimate_np(stereo, _TAPS_LOW, 3)
            i16 = (_np.clip(dec, -1.0, 1.0) * 32767.0).astype("<i2")
            return hdr + i16.tobytes()
        if q == "std":
            dec = _fir_decimate_np(stereo, _TAPS_STD, 2)
            i16 = (_np.clip(dec, -1.0, 1.0) * 32767.0).astype("<i2")
            return hdr + i16.tobytes()
        i16 = (_np.clip(stereo, -1.0, 1.0) * 32767.0).astype("<i2")
        return hdr + i16.tobytes()

    floats = struct.unpack("<" + "f" * (len(raw_stereo_f32) // 4), raw_stereo_f32)
    n_frames = len(floats) // 2
    if q == "low":
        return hdr + bytes(_fir_decimate_py(list(floats[0:n_frames * 2:2]), list(floats[1:n_frames * 2:2]), _TAPS_LOW, 3))
    if q == "std":
        return hdr + bytes(_fir_decimate_py(list(floats[0:n_frames * 2:2]), list(floats[1:n_frames * 2:2]), _TAPS_STD, 2))
    out = bytearray()
    for i in range(0, n_frames * 2, 2):
        l = max(-1.0, min(1.0, floats[i]))
        r = max(-1.0, min(1.0, floats[i + 1]))
        out += struct.pack("<hh", int(l * 32767.0), int(r * 32767.0))
    return hdr + bytes(out)


def encode_spatial_mono(mono_samples, quality: str, seq: int, srv_ms: float) -> bytes:
    """16-byte aligned header (<BBHId: mono tag 0x21..0x24, 0, 0, seq, srv_ms) + 1ch payload."""
    q = _LEGACY_QUALITY.get(quality, quality)
    if q not in _MONO_TAG_MAP:
        q = "hires"
    hdr = struct.pack("<BBHId", _MONO_TAG_MAP[q], 0, 0, seq & 0xFFFFFFFF, float(srv_ms))

    if _np is not None:
        arr = _np.asarray(mono_samples, dtype="<f4")
        if q == "hires":
            return hdr + arr.tobytes()
        col = arr.reshape(-1, 1)
        if q == "low":
            dec = _fir_decimate_np(col, _TAPS_LOW, 3).reshape(-1)
            i16 = (_np.clip(dec, -1.0, 1.0) * 32767.0).astype("<i2")
            return hdr + i16.tobytes()
        if q == "std":
            dec = _fir_decimate_np(col, _TAPS_STD, 2).reshape(-1)
            i16 = (_np.clip(dec, -1.0, 1.0) * 32767.0).astype("<i2")
            return hdr + i16.tobytes()
        i16 = (_np.clip(arr, -1.0, 1.0) * 32767.0).astype("<i2")
        return hdr + i16.tobytes()

    samps = list(mono_samples)
    if q == "hires":
        return hdr + struct.pack("<" + "f" * len(samps), *samps)
    step = 3 if q == "low" else (2 if q == "std" else 1)
    taps = _TAPS_LOW if q == "low" else (_TAPS_STD if q == "std" else None)
    if taps is None:
        return hdr + struct.pack("<" + "h" * len(samps), *(int(max(-1.0, min(1.0, v)) * 32767.0) for v in samps))
    n = len(samps)
    usable = (n // step) * step
    out = bytearray()
    t0, t1, t2, t3, t4 = taps
    for i in range(0, usable, step):
        acc = 0.0
        for idx, w in ((i - 2, t0), (i - 1, t1), (i, t2), (i + 1, t3), (i + 2, t4)):
            k = 0 if idx < 0 else (n - 1 if idx >= n else idx)
            acc += w * samps[k]
        acc = max(-1.0, min(1.0, acc))
        out += struct.pack("<h", int(acc * 32767.0))
    return hdr + bytes(out)


def encode_spatial_mono_pair(mono_samples, quality: str, seq: int, srv_ms: float) -> bytes:
    """Back-compat alias: packs true 1ch spatial mono frame (half bandwidth)."""
    return encode_spatial_mono(mono_samples, quality, seq, srv_ms)


_SPEC_WIN = _np.hanning(256).astype(_np.float32) / 128.0 if _np is not None else None
_SPEC_EDGES = [
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16, 18, 21, 24,
    27, 31, 35, 40, 45, 51, 57, 64, 72, 81, 90, 100, 110, 118, 124, 128, 129,
]


def _compute_spectrum_32(raw_stereo_f32: bytes) -> bytes:
    """Compute lightweight 32-bin perceptual FFT frame (tag 0x31 + 32 uint8 bytes = 33 bytes)."""
    import math
    if _np is not None and _SPEC_WIN is not None:
        arr = _np.frombuffer(raw_stereo_f32, dtype="<f4")
        frames = (arr.size // 2) * 2
        if frames < 2:
            return b"\x31" + (b"\x00" * 32)
        st = arr[:frames].reshape(-1, 2)
        mono = 0.5 * (st[:, 0] + st[:, 1])
        if mono.size >= 256:
            seg = mono[-256:]
        else:
            seg = _np.zeros(256, dtype=_np.float32)
            seg[-mono.size:] = mono
        mag = _np.abs(_np.fft.rfft(seg * _SPEC_WIN))
        out = bytearray(33)
        out[0] = 0x31
        for i in range(32):
            a = _SPEC_EDGES[i]
            b = max(a + 1, _SPEC_EDGES[i + 1])
            pk = float(_np.max(mag[a:b]))
            db = 20.0 * math.log10(pk + 1e-6)
            val = int(((db + 64.0) / 60.0) * 255.0)
            out[i + 1] = 0 if val < 0 else (255 if val > 255 else val)
        return bytes(out)
    # Pure-Python RMS fallback if numpy unavailable
    n_f = len(raw_stereo_f32) // 8
    if n_f <= 0:
        return b"\x31" + (b"\x00" * 32)
    step = max(1, n_f // 32)
    out = bytearray(33)
    out[0] = 0x31
    for i in range(32):
        off = min(n_f - 1, i * step) * 8
        lv, rv = struct.unpack_from("<ff", raw_stereo_f32, off)
        m = abs(0.5 * (lv + rv))
        db = 20.0 * math.log10(m + 1e-6)
        val = int(((db + 64.0) / 60.0) * 255.0)
        out[i + 1] = 0 if val < 0 else (255 if val > 255 else val)
    return bytes(out)


def parse_device_label(user_agent: str, idx: int) -> str:
    ua = user_agent or ""
    if re.search(r"iPhone", ua, re.I):
        base = "iPhone"
    elif re.search(r"iPad", ua, re.I):
        base = "iPad"
    elif re.search(r"SM-|Samsung", ua, re.I):
        base = "Samsung"
    elif re.search(r"HUAWEI|Harmony|HONOR|ELS-|NOH-", ua, re.I):
        base = "Huawei"
    elif re.search(r"Xiaomi|Redmi|POCO|Mi\s", ua, re.I):
        base = "Xiaomi"
    elif re.search(r"Pixel", ua, re.I):
        base = "Pixel"
    elif re.search(r"OPPO|CPH", ua, re.I):
        base = "OPPO"
    elif re.search(r"vivo", ua, re.I):
        base = "Vivo"
    elif re.search(r"Android", ua, re.I):
        base = "HP"
    else:
        base = "Device"
    return f"{base} {idx}"


def quad_vbap_weights(x: float, z: float, power: float = 3.2) -> Tuple[float, float, float, float]:
    """Ultra-sharp discrete Quad panning weights (FL, FR, RL, RR) normalized to unit power."""
    cx = max(-1.0, min(1.0, float(x)))
    cz = max(-1.0, min(1.0, float(z)))
    wf = ((cz + 1.0) * 0.5) ** power
    wr = ((1.0 - cz) * 0.5) ** power
    wl = ((1.0 - cx) * 0.5) ** power
    wrx = ((cx + 1.0) * 0.5) ** power
    fl, fr, rl, rr = wf * wl, wf * wrx, wr * wl, wr * wrx
    norm = (fl * fl + fr * fr + rl * rl + rr * rr) ** 0.5
    if norm < 1e-6:
        return (0.5, 0.5, 0.5, 0.5)
    return (fl / norm, fr / norm, rl / norm, rr / norm)


def distance_gain_factor(x: float, z: float) -> float:
    """Real post-limiter 16.5 dB 3D distance curve: on-head=1.00, L/R side=0.68, corner=0.27, far=0.15."""
    d = (float(x) * float(x) + float(z) * float(z)) ** 0.5
    if d <= 0.82:
        return max(0.68, min(1.00, 1.00 - 0.39 * d))
    t = min(1.0, (d - 0.82) / 0.68)
    return max(0.15, min(0.68, 0.68 * ((1.0 - t) ** 1.45)))


def layout_for_count(n: int) -> List[Tuple[float, float, float]]:
    if n <= 2:
        return [
            (-0.82, 0.00, 0.50),  # Pure Left
            ( 0.82, 0.00, 0.50),  # Pure Right
        ]
    if n == 3:
        return [
            (-0.78,  0.72, 0.50),  # FL
            ( 0.78,  0.72, 0.50),  # FR
            ( 0.00, -0.82, 0.50),  # BC (Rear Surround)
        ]
    base = [
        (-0.82,  0.78, 0.50),  # FL
        ( 0.82,  0.78, 0.50),  # FR
        (-0.82, -0.78, 0.50),  # RL
        ( 0.82, -0.78, 0.50),  # RR
        (-0.88,  0.00, 0.50),  # SL
        ( 0.88,  0.00, 0.50),  # SR
    ]
    return base


_TIER_RANK = {"lossy": 0, "cd_lossless": 1, "hires": 2}


def tier_rank(tier: str) -> int:
    return _TIER_RANK.get(str(tier or "lossy"), 0)


def classify_audio_source(proc: str, title: str, sample_rate: int) -> Dict[str, str]:
    """Honest classification of real laptop audio sources (zero fake Hi-Res claims on lossy apps)."""
    p = (proc or "").strip()
    pl = p.lower()
    t = (title or "").strip()
    tl = t.lower()
    sr = int(sample_rate or 48000)
    khz = f"{sr / 1000.0:.1f}"
    is_browser = pl in ("chrome", "msedge", "brave", "firefox", "opera", "vivaldi", "arc", "waterfox")

    # 1. Strictly lossy streaming apps/sites FIRST (never falsely unlocked by keywords like "FLAC Hi-Res" in titles)
    if pl == "spotify":
        return {"tier": "lossy", "codec": "Spotify · Ogg/AAC ≤320 kbps (Lossy)", "short": "Lossy ≤320k"}

    if is_browser:
        if "youtube music" in tl:
            return {"tier": "lossy", "codec": "YouTube Music · Opus/AAC ≤256k (Lossy)", "short": "Opus ≤256k"}
        if "youtube" in tl:
            return {"tier": "lossy", "codec": "YouTube · Opus/AAC ≤160k (Lossy)", "short": "Opus ≤160k"}
        if re.search(r"tiktok|instagram|reels|facebook|shorts|twitter|x\.com", tl):
            return {"tier": "lossy", "codec": "Sosmed · AAC ≤128–192k (Lossy)", "short": "AAC ≤192k"}
        if "spotify" in tl:
            return {"tier": "lossy", "codec": "Spotify Web · AAC ≤256k (Lossy)", "short": "AAC ≤256k"}
        if re.search(r"soundcloud|twitch|netflix|disney|prime video|bilibili", tl):
            return {"tier": "lossy", "codec": "Streaming Web · Audio Lossy", "short": "Web Lossy"}

    # 2. Explicit local file extensions in window title
    m_lossless = re.search(r"\.(flac|alac|wav|aiff|aif|wv|ape|dsf|dff)\b", tl)
    if m_lossless:
        ext = m_lossless.group(1).upper()
        return {"tier": "hires", "codec": f"File {ext} Asli (Lossless)", "short": f"{ext} Asli"}

    m_lossy = re.search(r"\.(mp3|aac|m4a|ogg|opus|wma|mp4|mkv|webm)\b", tl)
    if m_lossy:
        ext = m_lossy.group(1).upper()
        return {"tier": "lossy", "codec": f"File {ext} (Lossy)", "short": f"{ext} Lossy"}

    # 3. Genuine lossless / Hi-Res web sites or keywords (non-lossy sites only)
    if is_browser:
        if re.search(
            r"tidal|qobuz|apple music|deezer|bandcamp|amazon music|audio\.com|audiocheck|hdtracks|hiresaudio|soniqtools|archive\.org|freesound|lindberg|2l\.no|presto|\b(flac|alac|lossless|hi-?res|high[\s-]?res|24-?bit|dsd|wav)\b",
            tl,
        ):
            return {"tier": "hires", "codec": "Web Audio · Lossless / Hi-Res", "short": "Web Hi-Res"}
        return {"tier": "lossy", "codec": "Browser · Audio Web (Lossy)", "short": "Web Lossy"}

    if pl in (
        "audacity", "fl64", "fl", "ableton", "reaper", "cubase",
        "studio one", "audition", "protools", "bitwig", "obs64", "voicemeeter",
    ):
        return {"tier": "hires", "codec": f"Studio PCM Asli ({khz} kHz)", "short": "Studio PCM"}

    if pl in ("tidal", "qobuz", "applemusic", "deezer", "amazon music", "roon", "audirvana"):
        return {"tier": "hires", "codec": "Streaming Lossless / Hi-Res", "short": "Lossless"}

    if pl in ("foobar2000", "musicbee", "aimp", "winamp"):
        return {
            "tier": "hires" if sr >= 88200 else "cd_lossless",
            "codec": f"Pemutar Lokal · PCM {khz} kHz",
            "short": "PCM Lokal",
        }

    if pl in ("vlc", "mpv", "potplayer", "potplayermini64", "mpc-hc", "mpc-hc64", "mediaplayer", "wmplayer", "microsoft.media.player"):
        return {
            "tier": "hires" if sr >= 88200 else "cd_lossless",
            "codec": f"Media Player · {khz} kHz",
            "short": "Media Lokal",
        }

    return {"tier": "lossy", "codec": f"{p or 'App'} · Audio Sistem / Lossy", "short": "Lossy"}


class SurroundProcessor:
    """Vectorized real-time Quad [FL, FR, RL, RR] processor:
    - True discrete pass-through for 4ch/5.1/7.1 WASAPI input
    - Zero-loop vectorized Mid/Side + 18ms Haas decorrelated wide matrix upmixer for 2ch stereo
    """

    def __init__(self, sample_rate: int = 48000) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.delay_len = max(16, int(self.sample_rate * 0.018))
        self.ring_l = [0.0] * self.delay_len
        self.ring_r = [0.0] * self.delay_len
        self.ring_idx = 0
        self.hp_prev_l = 0.0
        self.hp_prev_r = 0.0
        self.fir_pad_l = [0.0] * 4
        self.fir_pad_r = [0.0] * 4
        if _np is not None:
            self.np_ring_l = _np.zeros(self.delay_len, dtype=_np.float32)
            self.np_ring_r = _np.zeros(self.delay_len, dtype=_np.float32)
            self.np_fir_l = _np.zeros(4, dtype=_np.float32)
            self.np_fir_r = _np.zeros(4, dtype=_np.float32)

    def set_sample_rate(self, sr: int) -> None:
        if sr != self.sample_rate and sr >= 8000:
            self.__init__(sr)

    def process_to_quad(self, raw_f32: bytes, in_channels: int, rear_gain: float = 1.15):
        """Return (fl, fr, rl, rr) as float32 arrays/lists."""
        rg = max(0.5, min(1.8, float(rear_gain)))
        if _np is not None:
            arr = _np.frombuffer(raw_f32, dtype="<f4")
            if in_channels >= 4:
                n = (arr.size // 4) * 4
                q = arr[:n].reshape(-1, 4)
                return q[:, 0], q[:, 1], _np.clip(q[:, 2] * rg, -1.0, 1.0), _np.clip(q[:, 3] * rg, -1.0, 1.0)

            n = (arr.size // 2) * 2
            st = arr[:n].reshape(-1, 2)
            L = st[:, 0]
            R = st[:, 1]
            frames = L.shape[0]
            # Active Pro Logic II style RMS panning steering: zero harmonic distortion + >35 dB L/R isolation
            eL = float(_np.sqrt(_np.mean(L * L) + 1e-10))
            eR = float(_np.sqrt(_np.mean(R * R) + 1e-10))
            bal = (eL - eR) / (eL + eR + 1e-6)  # +1 pure Left, -1 pure Right
            corr = float(_np.sum(L * R) / (_np.sqrt(_np.sum(L * L) * _np.sum(R * R)) + 1e-9))
            # Soft channel isolation weights (pure Left -> gateR=0.0, centered -> gateL=gateR=1.0)
            gate_l = max(0.0, min(1.0, 1.0 + bal * 1.4)) if bal < -0.15 else 1.0
            gate_r = max(0.0, min(1.0, 1.0 - bal * 1.4)) if bal > 0.15 else 1.0
            # Pure Left -> FL=L, FR=0; Stereo music -> crisp wide L/R
            fl = _np.clip(L * gate_l, -1.0, 1.0)
            fr = _np.clip(R * gate_r, -1.0, 1.0)

            # Rear feed: ambient anti-phase (1-corr) blooms wide; hard-panned footsteps trail cleanly on same side only
            side = 0.5 * (L - R)
            amb_amt = max(0.18, min(0.95, 0.55 - 0.45 * corr))
            src_rl = _np.clip((0.80 * L * gate_l * (0.28 + amb_amt)) + (0.65 * side * max(0.0, gate_l - 0.35) * (1.0 - max(0.0, corr))), -1.0, 1.0)
            src_rr = _np.clip((0.80 * R * gate_r * (0.28 + amb_amt)) - (0.65 * side * max(0.0, gate_r - 0.35) * (1.0 - max(0.0, corr))), -1.0, 1.0)

            # Continuous 18ms Haas delay ring (zero-loop vectorized)
            cat_l = _np.concatenate((self.np_ring_l, src_rl))
            cat_r = _np.concatenate((self.np_ring_r, src_rr))
            del_l = cat_l[:frames]
            del_r = cat_r[:frames]
            self.np_ring_l = cat_l[-self.delay_len:].copy()
            self.np_ring_r = cat_r[-self.delay_len:].copy()

            # Vectorized 5-tap smooth acoustic pinna FIR on rear (zero Python per-sample loop!)
            pl = _np.concatenate((self.np_fir_l, del_l))
            pr = _np.concatenate((self.np_fir_r, del_r))
            self.np_fir_l = pl[-4:].copy()
            self.np_fir_r = pr[-4:].copy()
            rl = 0.12 * pl[:-4] + 0.22 * pl[1:-3] + 0.32 * pl[2:-2] + 0.22 * pl[3:-1] + 0.12 * pl[4:]
            rr = 0.12 * pr[:-4] + 0.22 * pr[1:-3] + 0.32 * pr[2:-2] + 0.22 * pr[3:-1] + 0.12 * pr[4:]
            return fl, fr, _np.clip(rl * rg, -1.0, 1.0), _np.clip(rr * rg, -1.0, 1.0)

        # Pure-Python fallback
        floats = struct.unpack("<" + "f" * (len(raw_f32) // 4), raw_f32)
        if in_channels >= 4:
            nf = len(floats) // 4
            return (
                [floats[i * 4] for i in range(nf)],
                [floats[i * 4 + 1] for i in range(nf)],
                [max(-1.0, min(1.0, floats[i * 4 + 2] * rg)) for i in range(nf)],
                [max(-1.0, min(1.0, floats[i * 4 + 3] * rg)) for i in range(nf)],
            )

        nf = len(floats) // 2
        eL_s = sum(floats[i * 2] * floats[i * 2] for i in range(nf))
        eR_s = sum(floats[i * 2 + 1] * floats[i * 2 + 1] for i in range(nf))
        eL = (eL_s / max(1, nf) + 1e-10) ** 0.5
        eR = (eR_s / max(1, nf) + 1e-10) ** 0.5
        bal = (eL - eR) / (eL + eR + 1e-6)
        gate_l = max(0.0, min(1.0, 1.0 + bal * 1.4)) if bal < -0.15 else 1.0
        gate_r = max(0.0, min(1.0, 1.0 - bal * 1.4)) if bal > 0.15 else 1.0
        fl, fr, rl, rr = [], [], [], []
        for i in range(nf):
            lv, rv = floats[i * 2], floats[i * 2 + 1]
            dl = self.ring_l[self.ring_idx]
            dr = self.ring_r[self.ring_idx]
            self.ring_l[self.ring_idx] = max(-1.0, min(1.0, lv * gate_l * 0.72))
            self.ring_r[self.ring_idx] = max(-1.0, min(1.0, rv * gate_r * 0.72))
            self.ring_idx = (self.ring_idx + 1) % self.delay_len
            fl.append(max(-1.0, min(1.0, lv * gate_l)))
            fr.append(max(-1.0, min(1.0, rv * gate_r)))
            rl.append(max(-1.0, min(1.0, dl * rg)))
            rr.append(max(-1.0, min(1.0, dr * rg)))
        return fl, fr, rl, rr


DEFAULT_QUAD_SLOTS = [
    (-0.82,  0.78, 0.50),  # FL
    ( 0.82,  0.78, 0.50),  # FR
    (-0.82, -0.78, 0.50),  # RL
    ( 0.82, -0.78, 0.50),  # RR
    (-0.88,  0.00, 0.50),  # SL
    ( 0.88,  0.00, 0.50),  # SR
]


class ClientState:
    def __init__(self, cid: int, name: str, pos: Tuple[float, float, float]) -> None:
        self.id: int = cid
        self.name: str = name
        self.x: float = pos[0]
        self.z: float = pos[1]
        self.y: float = pos[2]
        self.quality: str = "hires"
        self.engine: str = "sync"
        self.ws_audio: bool = True
        self.buffer_ms: int = 140
        self.max_frames: int = 20
        self.rtt_ms: float = 0.0
        self.drift_ms: float = 0.0
        self.remote_ip: str = ""
        self.q: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=64)
        self.qlock = threading.Lock()
        self.direct_send = None

    def set_tune(self, buffer_ms: Optional[int], quality: Optional[str], engine: Optional[str] = None) -> None:
        if isinstance(engine, str):
            eng = engine.lower()
            if eng in ("webrtc", "native", "sync"):
                self.engine = eng
                self.ws_audio = (eng == "sync")
        if isinstance(quality, str):
            q = _LEGACY_QUALITY.get(quality.lower(), quality.lower())
            if q in ("low", "std", "cd", "hires"):
                self.quality = q
        if isinstance(buffer_ms, (int, float)):
            bm = max(20, min(240, int(buffer_ms)))
            self.buffer_ms = bm
            # Sized for 40ms packets (640-1600ms burst tolerance for Wi-Fi DTIM sleep)
            self.max_frames = max(16, min(40, int(bm / 40) + 14))
            with self.qlock:
                while self.q.qsize() > self.max_frames:
                    try:
                        self.q.get_nowait()
                    except queue.Empty:
                        break

    def role_label(self) -> str:
        if abs(self.x) < 0.25 and self.z > 0.25:
            return "FC"
        if abs(self.x) < 0.25 and self.z < -0.25:
            return "BC"
        if abs(self.z) < 0.25 and self.x < -0.25:
            return "SL"
        if abs(self.z) < 0.25 and self.x > 0.25:
            return "SR"
        return ("F" if self.z >= 0 else "R") + ("L" if self.x <= 0 else "R")

    def to_dict(self) -> Dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "x": round(self.x, 3),
            "z": round(self.z, 3),
            "y": round(self.y, 3),
            "rttMs": round(self.rtt_ms, 1),
            "driftMs": round(self.drift_ms, 1),
        }

    def push(self, frame: Optional[bytes]) -> None:
        with self.qlock:
            if frame is None:
                try:
                    self.q.put_nowait(None)
                except queue.Full:
                    pass
                return
            if self.q.qsize() >= self.max_frames:
                # Trim only stale overflow cleanly so lagging Wi-Fi recovers smoothly
                keep = max(10, int(self.max_frames * 0.65))
                while self.q.qsize() > keep:
                    try:
                        self.q.get_nowait()
                    except queue.Empty:
                        break
            try:
                self.q.put_nowait(frame)
            except queue.Full:
                pass


class AudioBroadcaster:
    def __init__(self, capture_exe: Optional[str]) -> None:
        self.capture_exe = capture_exe
        self.lock = threading.Lock()
        self.clients: List[ClientState] = []
        self.pcm_subs: List[queue.Queue] = []
        self._ffmpeg_procs: set = set()
        self._next_id = 1
        self.room_mode: str = "stereo"  # "mono" | "stereo" | "surround"
        self.rear_gain: float = 1.15
        self.stop_event = threading.Event()
        self.proc: Optional[subprocess.Popen] = None
        self.device_name = "Menunggu audio..."
        self.sample_rate = 48000
        self.capture_channels = 2
        self.ready = False
        self._seq = 0
        self._pts_ms = 0.0
        self._ws_coalesce = bytearray()
        self._ws_coalesce_n = 0
        self._last_spec_ts: float = 0.0
        self._http_tx_lock = threading.Lock()
        self._http_tx_hist: Dict[str, List[Tuple[float, int]]] = {}
        self.surround_dsp = SurroundProcessor(48000)
        self.hls_alac: Optional[HlsAlacProducer] = HlsAlacProducer(self) if FFMPEG_EXE else None
        self.webrtc: Optional[WebRtcHub] = WebRtcHub(self) if WEBRTC_READY else None
        self.vban: VbanUdpSender = VbanUdpSender(self)
        self.host_ips: List[str] = []
        self.focus_pid: int = 0
        self.focus_name: str = ""
        self.apps: List[Dict[str, object]] = []
        self._restart_capture = threading.Event()
        self._last_sources_sig: str = ""
        self._on_status = None

    def compute_active_source_locked(self) -> Dict[str, object]:
        sr = int(self.sample_rate or 48000)
        if self.focus_pid > 0:
            for app in self.apps:
                if int(app.get("pid", 0)) == self.focus_pid:
                    return {
                        "name": str(app.get("proc", "App")),
                        "title": str(app.get("title", "")),
                        "codec": str(app.get("codec", "Lossy")),
                        "short": str(app.get("short", "Lossy")),
                        "tier": str(app.get("tier", "lossy")),
                        "focused": True,
                        "pid": self.focus_pid,
                    }
            return {
                "name": self.focus_name or f"PID {self.focus_pid}",
                "title": "",
                "codec": "Menunggu suara aplikasi...",
                "short": "Fokus",
                "tier": "lossy",
                "focused": True,
                "pid": self.focus_pid,
            }
        active = [a for a in self.apps if bool(a.get("active")) or float(a.get("peak", 0.0)) > 0.002]
        pool = active if active else self.apps
        if not pool:
            return {
                "name": "Semua Aplikasi",
                "title": "",
                "codec": f"Mixer Windows · {sr / 1000.0:.1f} kHz (Standby)",
                "short": "Standby",
                "tier": "hires" if sr >= 88200 else "lossy",
                "focused": False,
                "pid": 0,
            }
        best = max(pool, key=lambda a: (tier_rank(str(a.get("tier", "lossy"))), 1 if a.get("active") else 0, float(a.get("peak", 0.0))))
        extra = f" (+{len(active) - 1} app)" if len(active) > 1 else ""
        return {
            "name": str(best.get("proc", "App")) + extra,
            "title": str(best.get("title", "")),
            "codec": str(best.get("codec", "Lossy")),
            "short": str(best.get("short", "Lossy")),
            "tier": str(best.get("tier", "lossy")),
            "focused": False,
            "pid": int(best.get("pid", 0)),
        }

    def sources_frame(self) -> bytes:
        with self.lock:
            payload = {
                "type": "sources",
                "focusPid": self.focus_pid,
                "sampleRate": int(self.sample_rate or 48000),
                "activeSource": self.compute_active_source_locked(),
                "apps": list(self.apps),
            }
        return ws_frame(0x1, json.dumps(payload).encode("utf-8"))

    def set_focus_pid(self, pid: int) -> None:
        want = int(pid or 0)
        with self.lock:
            if want > 0:
                hit = next((a for a in self.apps if int(a.get("pid", 0)) == want), None)
                if hit is None:
                    return
                self.focus_name = str(hit.get("proc", ""))
                self.focus_pid = want
            else:
                self.focus_pid = 0
                self.focus_name = ""
            self._restart_capture.set()
            proc = self.proc
            self._last_sources_sig = ""
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        self._broadcast_control(self.sources_frame())

    def add_pcm_sub(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=48)
        with self.lock:
            self.pcm_subs.append(q)
        return q

    def remove_pcm_sub(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.pcm_subs:
                self.pcm_subs.remove(q)

    def has_pcm_subs(self) -> bool:
        with self.lock:
            return bool(self.pcm_subs)

    def record_http_tx(self, client_ip: str, nbytes: int) -> None:
        if nbytes <= 0:
            return
        ip = client_ip or ""
        now = time.monotonic()
        cutoff = now - 3.0
        with self._http_tx_lock:
            hist = self._http_tx_hist.get(ip)
            if hist is None:
                hist = []
                self._http_tx_hist[ip] = hist
            hist.append((now, int(nbytes)))
            if len(hist) > 120 or (hist and hist[0][0] < cutoff):
                i = 0
                while i < len(hist) and hist[i][0] < cutoff:
                    i += 1
                if i > 0:
                    del hist[:i]

    def get_http_bps(self, client_ip: str, window_s: float = 1.6) -> int:
        now = time.monotonic()
        cutoff = now - window_s
        with self._http_tx_lock:
            hist = self._http_tx_hist.get(client_ip or "")
            total = sum(nb for ts, nb in hist if ts >= cutoff) if hist else 0
            if total == 0:
                active_ips = [k for k, h in self._http_tx_hist.items() if any(ts >= cutoff for ts, _ in h)]
                if len(active_ips) == 1:
                    total = sum(nb for ts, nb in self._http_tx_hist[active_ips[0]] if ts >= cutoff)
        return int((total * 8.0) / window_s) if total > 0 else 0

    def register_ffmpeg(self, proc: subprocess.Popen) -> None:
        with self.lock:
            self._ffmpeg_procs.add(proc)

    def unregister_ffmpeg(self, proc: subprocess.Popen) -> None:
        with self.lock:
            self._ffmpeg_procs.discard(proc)

    def set_status_callback(self, cb) -> None:
        self._on_status = cb

    def _notify(self) -> None:
        if self._on_status:
            try:
                self._on_status()
            except Exception:
                pass

    def listener_count(self) -> int:
        with self.lock:
            return len(self.clients)

    def min_client_buffer_ms(self) -> int:
        with self.lock:
            ws_clients = [c for c in self.clients if c.ws_audio]
            if not ws_clients:
                return 140
            return min(c.buffer_ms for c in ws_clients)

    def config_frame(self) -> bytes:
        msg = json.dumps({
            "type": "config",
            "device": self.device_name,
            "sampleRate": self.sample_rate,
            "channels": self.capture_channels,
            "bitsPerSample": 32,
            "format": "f32",
            "listeners": self.listener_count(),
        })
        return ws_frame(0x1, msg.encode("utf-8"))

    def room_frame(self) -> bytes:
        with self.lock:
            devs = [c.to_dict() for c in self.clients]
            mode = self.room_mode
            rg = self.rear_gain
            sc = self.capture_channels
        msg = json.dumps({
            "type": "room",
            "mode": mode,
            "rearGain": round(rg, 2),
            "sourceChannels": sc,
            "devices": devs,
        })
        return ws_frame(0x1, msg.encode("utf-8"))

    def broadcast_room(self) -> None:
        frm = self.room_frame()
        with self.lock:
            targets = list(self.clients)
        for cs in targets:
            if cs.direct_send:
                cs.direct_send(frm)
            else:
                cs.push(frm)
        self._notify()

    def add_client(self, user_agent: str = "") -> ClientState:
        with self.lock:
            cid = self._next_id
            self._next_id += 1
            n_new = len(self.clients) + 1
            lay = layout_for_count(n_new)
            slot_idx = len(self.clients)
            pos = lay[slot_idx] if slot_idx < len(lay) else (0.0, 0.0, 0.50)
            name = parse_device_label(user_agent, cid)
            cs = ClientState(cid, name, pos)
            self.clients.append(cs)
            # Snap 2-device setup to pure L/R, 3-device to FL/FR/BC, 4-device to wide Quad
            if n_new in (2, 3, 4):
                for idx, c in enumerate(self.clients):
                    if idx < len(lay):
                        c.x, c.z, c.y = lay[idx]
        self.broadcast_room()
        return cs

    def remove_client(self, cs: ClientState) -> None:
        with self.lock:
            if cs in self.clients:
                self.clients.remove(cs)
            # Enforce minimum 2-device Surround gate on disconnect
            if self.room_mode == "surround" and len(self.clients) < 2:
                self.room_mode = "stereo"
        self.broadcast_room()

    def set_room_mode(self, mode: str) -> Tuple[bool, str]:
        m = (mode or "").lower()
        if m not in ("mono", "stereo", "surround"):
            return False, "invalid_mode"
        with self.lock:
            if m == "surround" and len(self.clients) < 2:
                return False, "need_2_devices"
            self.room_mode = m
        self.broadcast_room()
        return True, m

    def set_client_pos(self, cid: int, x: float, z: float, y: float) -> None:
        with self.lock:
            for c in self.clients:
                if c.id == cid:
                    c.x = max(-0.98, min(0.98, float(x)))
                    c.z = max(-0.98, min(0.98, float(z)))
                    c.y = max(0.0, min(1.0, float(y)))
                    break
        self.broadcast_room()

    def set_rear_gain(self, gain: float) -> None:
        with self.lock:
            self.rear_gain = max(0.5, min(1.8, float(gain)))
        self.broadcast_room()

    def auto_layout(self) -> None:
        with self.lock:
            lay = layout_for_count(len(self.clients))
            for idx, c in enumerate(self.clients):
                pos = lay[idx] if idx < len(lay) else (0.0, 0.0, 0.50)
                c.x, c.z, c.y = pos
        self.broadcast_room()

    def send_chime(self, target_id: int) -> None:
        label = "FL"
        with self.lock:
            targets = list(self.clients)
            for c in targets:
                if c.id == target_id:
                    label = c.role_label()
                    break
        frm = ws_frame(0x1, json.dumps({"type": "chime", "targetId": target_id, "label": label}).encode("utf-8"))
        for c in targets:
            if c.direct_send:
                c.direct_send(frm)

    def start_sweep(self) -> None:
        def _run() -> None:
            order = {"FL": 0, "FC": 1, "FR": 2, "SR": 3, "RR": 4, "BC": 5, "RL": 6, "SL": 7}
            with self.lock:
                seq_devs = sorted(self.clients, key=lambda c: order.get(c.role_label(), 99))
                ids = [c.id for c in seq_devs[:6]]
            for cid in ids:
                if self.stop_event.is_set():
                    break
                self.send_chime(cid)
                time.sleep(0.46)
        threading.Thread(target=_run, daemon=True).start()

    def _broadcast_control(self, frame: bytes) -> None:
        with self.lock:
            targets = list(self.clients)
        for cs in targets:
            if cs.direct_send:
                cs.direct_send(frame)
            else:
                cs.push(frame)

    def _broadcast_audio(self, raw_f32: bytes, in_channels: int) -> None:
        with self.lock:
            targets = list(self.clients)
            pcm_subs = list(self.pcm_subs)
            mode = self.room_mode
            rg = self.rear_gain
        if not targets and not pcm_subs:
            self._ws_coalesce.clear()
            self._ws_coalesce_n = 0
            return

        ws_audio_targets = [cs for cs in targets if cs.ws_audio]
        non_ws_targets = [cs for cs in targets if not cs.ws_audio]
        raw_st_pcm: Optional[bytes] = None
        # 1. Immediate 20ms raw stereo float32 fan-out to live HTTP Native streams (FLAC/ALAC/AAC/WAV)
        if pcm_subs:
            raw_st_pcm = self._to_stereo_f32(raw_f32, in_channels, mode)
            for pq in pcm_subs:
                try:
                    if pq.full():
                        try:
                            pq.get_nowait()
                        except queue.Empty:
                            pass
                    pq.put_nowait(raw_st_pcm)
                except Exception:
                    pass

        # 1b. Lightweight 33-byte 32-bin FFT telemetry (~20 fps) for WebRTC/Native live radial spectrum
        if non_ws_targets:
            now_spec = time.monotonic()
            if now_spec - self._last_spec_ts >= 0.048:
                self._last_spec_ts = now_spec
                if raw_st_pcm is None:
                    raw_st_pcm = self._to_stereo_f32(raw_f32, in_channels, mode)
                spec_frm = ws_frame(0x2, _compute_spectrum_32(raw_st_pcm))
                for cs in non_ws_targets:
                    if cs.direct_send:
                        cs.direct_send(spec_frm)

        if not ws_audio_targets:
            self._ws_coalesce.clear()
            self._ws_coalesce_n = 0
            return

        # 2. Independent WS coalescing: 2x20ms=40ms (25 pps) unless any Sync client wants <65ms (20ms / 50 pps)
        want_blocks = 1 if self.min_client_buffer_ms() < 65 else 2
        self._ws_coalesce.extend(raw_f32)
        self._ws_coalesce_n += 1
        if self._ws_coalesce_n < want_blocks:
            return
        ws_raw = bytes(self._ws_coalesce)
        self._ws_coalesce.clear()
        self._ws_coalesce_n = 0

        self._seq = (self._seq + 1) & 0xFFFFFFFF
        seq = self._seq
        # Fixed sample-clock PTS (prevents cumulative drift vs wall clock!)
        frames_in = max(1, (len(ws_raw) // 4) // max(1, in_channels))
        chunk_ms = (frames_in * 1000.0) / max(8000.0, float(self.sample_rate))
        now_ms = time.monotonic() * 1000.0
        target_pts = self._pts_ms + chunk_ms
        if self._pts_ms <= 0.0 or abs(now_ms - target_pts) > 80.0:
            self._pts_ms = now_ms
        else:
            self._pts_ms = target_pts + 0.02 * (now_ms - target_pts)
        srv_ms = self._pts_ms

        # Mono or Stereo mode: shared stereo stream cached by quality
        if mode != "surround" or len(targets) < 2:
            raw_stereo = self._to_stereo_f32(ws_raw, in_channels, mode)
            cache: Dict[str, bytes] = {}
            for cs in ws_audio_targets:
                q_key = cs.quality
                frm = cache.get(q_key)
                if frm is None:
                    frm = ws_frame(0x2, encode_stamped_stereo(raw_stereo, q_key, seq, srv_ms))
                    cache[q_key] = frm
                cs.push(frm)
            return

        # True 3D Surround Mode (2+ phones connected):
        fl, fr, rl, rr = self.surround_dsp.process_to_quad(ws_raw, in_channels, rear_gain=rg)
        raw_l = raw_r = None
        if in_channels == 2 and _np is not None:
            arr2 = _np.frombuffer(ws_raw, dtype="<f4")
            st2 = arr2[:(arr2.size // 2) * 2].reshape(-1, 2)
            raw_l, raw_r = st2[:, 0], st2[:, 1]
        elif in_channels == 2:
            fl2 = struct.unpack("<" + "f" * (len(ws_raw) // 4), ws_raw)
            raw_l = list(fl2[0::2])
            raw_r = list(fl2[1::2])

        for cs in ws_audio_targets:
            if in_channels == 2 and abs(cs.z) <= 0.22 and raw_l is not None and raw_r is not None:
                wr = ((max(-1.0, min(1.0, cs.x)) + 1.0) * 0.5) ** 3.2
                wl = ((1.0 - max(-1.0, min(1.0, cs.x))) * 0.5) ** 3.2
                nm = (wl * wl + wr * wr) ** 0.5 or 1.0
                wl, wr = wl / nm, wr / nm
                if _np is not None:
                    sig = _np.clip(wl * raw_l + wr * raw_r, -1.0, 1.0)
                else:
                    sig = [max(-1.0, min(1.0, wl * raw_l[i] + wr * raw_r[i])) for i in range(len(raw_l))]
            else:
                wfl, wfr, wrl, wrr = quad_vbap_weights(cs.x, cs.z)
                if _np is not None:
                    sig = _np.clip(wfl * fl + wfr * fr + wrl * rl + wrr * rr, -1.0, 1.0)
                else:
                    sig = [max(-1.0, min(1.0, wfl * fl[i] + wfr * fr[i] + wrl * rl[i] + wrr * rr[i])) for i in range(len(fl))]
            frm = ws_frame(0x2, encode_spatial_mono(sig, cs.quality, seq, srv_ms))
            cs.push(frm)

    def _to_stereo_f32(self, raw_f32: bytes, in_channels: int, mode: str) -> bytes:
        if in_channels >= 4 and _np is not None:
            arr = _np.frombuffer(raw_f32, dtype="<f4")
            q = arr[:(arr.size // 4) * 4].reshape(-1, 4)
            st_l = _np.clip(q[:, 0] + 0.65 * q[:, 2], -1.0, 1.0)
            st_r = _np.clip(q[:, 1] + 0.65 * q[:, 3], -1.0, 1.0)
            if mode == "mono":
                m = 0.5 * (st_l + st_r)
                return _np.column_stack((m, m)).astype("<f4").tobytes()
            return _np.column_stack((st_l, st_r)).astype("<f4").tobytes()
        if in_channels >= 4:
            floats = struct.unpack("<" + "f" * (len(raw_f32) // 4), raw_f32)
            nf = len(floats) // 4
            buf = bytearray(nf * 8)
            for i in range(nf):
                lv = max(-1.0, min(1.0, floats[i * 4] + 0.65 * floats[i * 4 + 2]))
                rv = max(-1.0, min(1.0, floats[i * 4 + 1] + 0.65 * floats[i * 4 + 3]))
                if mode == "mono":
                    mv = 0.5 * (lv + rv)
                    lv = rv = mv
                struct.pack_into("<ff", buf, i * 8, lv, rv)
            return bytes(buf)
        if mode == "mono" and _np is not None:
            arr = _np.frombuffer(raw_f32, dtype="<f4")
            st = arr[:(arr.size // 2) * 2].reshape(-1, 2)
            m = 0.5 * (st[:, 0] + st[:, 1])
            return _np.column_stack((m, m)).astype("<f4").tobytes()
        return raw_f32

    def stop(self) -> None:
        self.stop_event.set()
        self.vban.stop()
        if self.webrtc:
            self.webrtc.stop()
        if self.hls_alac:
            self.hls_alac.stop()
        with self.lock:
            ff_list = list(self._ffmpeg_procs)
            self._ffmpeg_procs.clear()
            subs = list(self.pcm_subs)
            self.pcm_subs.clear()
        for fp in ff_list:
            if fp.poll() is None:
                try:
                    fp.terminate()
                    fp.wait(timeout=1.5)
                except Exception:
                    try:
                        fp.kill()
                    except Exception:
                        pass
        for pq in subs:
            try:
                pq.put_nowait(None)
            except Exception:
                pass
        proc = self.proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        with self.lock:
            for cs in self.clients:
                cs.push(None)

    def run_capture_loop(self) -> None:
        if not self.capture_exe or not os.path.isfile(self.capture_exe):
            return
        while not self.stop_event.is_set():
            try:
                with self.lock:
                    fp = self.focus_pid
                cmd = [self.capture_exe] + (["--pid", str(fp)] if fp > 0 else [])
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.proc = proc
                header_line = proc.stderr.readline().decode("utf-8", errors="ignore").strip() if proc.stderr else ""
                init_err = False
                if header_line:
                    try:
                        info = json.loads(header_line)
                        if "error" in info:
                            init_err = True
                        else:
                            self.device_name = str(info.get("device", "Default Audio"))
                            self.sample_rate = int(info.get("sampleRate", 48000))
                            self.capture_channels = 4 if int(info.get("channels", 2)) >= 4 else 2
                            self.surround_dsp.set_sample_rate(self.sample_rate)
                            self.ready = True
                            self._broadcast_control(self.config_frame())
                            self.broadcast_room()
                            self._broadcast_control(self.sources_frame())
                    except json.JSONDecodeError:
                        pass

                if init_err:
                    try:
                        proc.wait(timeout=1.5)
                    except Exception:
                        pass
                    if fp > 0:
                        with self.lock:
                            self.focus_pid = 0
                            self.focus_name = ""
                            self._last_sources_sig = ""
                        self._broadcast_control(self.sources_frame())
                        time.sleep(0.08)
                        continue
                    time.sleep(1.0)
                    continue

                def _stderr_loop(p: subprocess.Popen) -> None:
                    se = p.stderr
                    if not se:
                        return
                    while not self.stop_event.is_set():
                        try:
                            raw_ln = se.readline()
                        except Exception:
                            break
                        if not raw_ln:
                            break
                        ln = raw_ln.decode("utf-8", errors="ignore").strip()
                        if not ln or not ln.startswith("{"):
                            continue
                        try:
                            msg = json.loads(ln)
                        except json.JSONDecodeError:
                            continue
                        if msg.get("type") == "sessions" and isinstance(msg.get("apps"), list):
                            sr_now = int(self.sample_rate or 48000)
                            parsed: List[Dict[str, object]] = []
                            for a in msg["apps"]:
                                if not isinstance(a, dict):
                                    continue
                                proc_n = str(a.get("proc", "")).strip()
                                title_s = str(a.get("title", "")).strip()
                                cls = classify_audio_source(proc_n, title_s, sr_now)
                                parsed.append({
                                    "pid": int(a.get("pid", 0)),
                                    "proc": proc_n,
                                    "title": title_s,
                                    "active": bool(a.get("active", False)),
                                    "peak": round(float(a.get("peak", 0.0)), 3),
                                    "tier": cls["tier"],
                                    "codec": cls["codec"],
                                    "short": cls["short"],
                                })
                            sig_items = [
                                (a["pid"], a["proc"], a["title"], a["active"], a["tier"], int(float(a["peak"]) * 20))
                                for a in parsed
                            ]
                            changed = False
                            with self.lock:
                                self.apps = parsed
                                if self.focus_pid > 0 and not any(a["pid"] == self.focus_pid for a in parsed):
                                    pass
                                sig = json.dumps({"f": self.focus_pid, "s": sig_items}, sort_keys=True)
                                if sig != self._last_sources_sig:
                                    self._last_sources_sig = sig
                                    changed = True
                            if changed:
                                self._broadcast_control(self.sources_frame())

                threading.Thread(target=_stderr_loop, args=(proc,), daemon=True).start()

                in_ch = self.capture_channels
                # 20 ms chunks divisible by 6 (halves WS packet rate -> zero Wi-Fi stutter on weaker phones!)
                chunk_frames = max(6, (int(self.sample_rate * 0.02) // 6) * 6)
                chunk_bytes = chunk_frames * in_ch * 4
                stdout = proc.stdout
                if stdout is None:
                    break

                pending = bytearray()
                while not self.stop_event.is_set() and not self._restart_capture.is_set():
                    data = stdout.read(chunk_bytes - len(pending))
                    if not data:
                        break
                    pending.extend(data)
                    if len(pending) >= chunk_bytes:
                        raw = bytes(pending[:chunk_bytes])
                        del pending[:chunk_bytes]
                        self._broadcast_audio(raw, in_ch)

                rc = proc.wait()
                if self.stop_event.is_set():
                    break
                if self._restart_capture.is_set():
                    self._restart_capture.clear()
                    time.sleep(0.05)
                    continue
                if rc == EXIT_DEVICE_CHANGED and fp > 0:
                    with self.lock:
                        if not any(int(a.get("pid", 0)) == fp for a in self.apps):
                            self.focus_pid = 0
                            self.focus_name = ""
                            self._last_sources_sig = ""
                    self._broadcast_control(self.sources_frame())
                time.sleep(0.25 if rc == EXIT_DEVICE_CHANGED else 1.0)
            except Exception:
                if self.stop_event.is_set():
                    break
                time.sleep(1.0)


def serve_live_http_stream(
    conn: socket.socket,
    hub: AudioBroadcaster,
    method: str,
    kind: str,
    client_ip: str = "",
    boost: bool = False,
) -> None:
    mime_map = {
        "flac24": "audio/flac",
        "flac16": "audio/flac",
        "aac320": "audio/aac",
        "aac192": "audio/aac",
        "wav32": "audio/wav",
        "wav64": "audio/wav",
    }
    ctype = mime_map.get(kind, "application/octet-stream")
    need_ff = kind in ("flac24", "flac16", "aac320", "aac192")
    if need_ff and not FFMPEG_EXE:
        conn.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return
    hdr = (
        f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nCache-Control: no-store\r\n"
        "Accept-Ranges: none\r\nAccess-Control-Allow-Origin: *\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    if method == "HEAD":
        conn.sendall(hdr)
        return
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
    except OSError:
        pass
    conn.settimeout(None)
    conn.sendall(hdr)

    q = hub.add_pcm_sub()
    if kind in ("wav32", "wav64"):
        bits = 64 if kind == "wav64" else 32
        try:
            conn.sendall(build_streaming_wav_header(int(hub.sample_rate or 48000), 2, bits))
            while not hub.stop_event.is_set():
                try:
                    raw = q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if raw is None:
                    break
                if bits == 64:
                    if _np is not None:
                        out = _np.frombuffer(raw, dtype="<f4").astype("<f8").tobytes()
                    else:
                        vals = struct.unpack("<" + "f" * (len(raw) // 4), raw)
                        out = struct.pack("<" + "d" * len(vals), *vals)
                else:
                    out = raw
                conn.sendall(out)
                hub.record_http_tx(client_ip, len(out))
        except OSError:
            pass
        finally:
            hub.remove_pcm_sub(q)
        return

    enc_map = {
        "flac24": ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24", "-compression_level", "0", "-frame_size", "1152", "-f", "flac", "pipe:1"],
        "flac16": ["-c:a", "flac", "-sample_fmt", "s16", "-compression_level", "0", "-frame_size", "1152", "-f", "flac", "pipe:1"],
        "aac320": ["-c:a", "aac", "-b:a", "320k", "-f", "adts", "pipe:1"],
        "aac192": ["-c:a", "aac", "-b:a", "192k", "-f", "adts", "pipe:1"],
    }
    sr = int(hub.sample_rate or 48000)
    af_args = (
        ["-af", "highpass=f=68,volume=1.55,alimiter=limit=0.96:attack=3:release=80"]
        if (boost and kind in ("aac320", "aac192"))
        else []
    )
    cmd = [
        str(FFMPEG_EXE), "-hide_banner", "-loglevel", "error",
        "-fflags", "+nobuffer+flush_packets", "-flush_packets", "1",
        "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "pipe:0",
    ] + af_args + enc_map[kind]
    ff = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    hub.register_ffmpeg(ff)
    stop_feed = threading.Event()

    def _feed() -> None:
        try:
            stdin = ff.stdin
            while not stop_feed.is_set() and not hub.stop_event.is_set() and ff.poll() is None:
                try:
                    item = q.get(timeout=0.4)
                except queue.Empty:
                    continue
                if item is None:
                    break
                if stdin:
                    stdin.write(item)
                    stdin.flush()
        except Exception:
            pass
        finally:
            if ff.stdin:
                try:
                    ff.stdin.close()
                except Exception:
                    pass

    threading.Thread(target=_feed, daemon=True).start()
    try:
        stdout = ff.stdout
        while stdout and not hub.stop_event.is_set():
            chunk = stdout.read(4096)
            if not chunk:
                break
            conn.sendall(chunk)
            hub.record_http_tx(client_ip, len(chunk))
    except OSError:
        pass
    finally:
        stop_feed.set()
        hub.remove_pcm_sub(q)
        try:
            if ff.poll() is None:
                ff.terminate()
                ff.wait(timeout=1.5)
        except Exception:
            try:
                ff.kill()
                ff.wait(timeout=1.0)
            except Exception:
                pass
        hub.unregister_ffmpeg(ff)


def handle_client(conn: socket.socket, hub: AudioBroadcaster) -> None:
    try:
        conn.settimeout(5.0)
        raw = b""
        while b"\r\n\r\n" not in raw and len(raw) < 16384:
            chunk = conn.recv(4096)
            if not chunk:
                return
            raw += chunk
        if b"\r\n\r\n" not in raw:
            return

        head = raw.split(b"\r\n\r\n", 1)[0].decode("latin-1", errors="ignore")
        lines = head.split("\r\n")
        if not lines:
            return
        req_parts = lines[0].split(" ")
        if len(req_parts) < 2:
            return
        method = req_parts[0].upper()
        path, _, qs = req_parts[1].partition("?")
        try:
            peer_ip = conn.getpeername()[0]
        except OSError:
            peer_ip = ""

        headers: Dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        if path == "/health":
            body = json.dumps({
                "ok": True,
                "version": BUILD_TAG,
                "ffmpeg": bool(FFMPEG_EXE),
                "webrtc": bool(WEBRTC_READY),
                "vban": hub.vban.status(),
                "device": hub.device_name,
                "sampleRate": hub.sample_rate,
                "channels": hub.capture_channels,
                "mode": hub.room_mode,
                "listeners": hub.listener_count(),
                "focusPid": hub.focus_pid,
                "appsCount": len(hub.apps),
            }).encode("utf-8")
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nCache-Control: no-store\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + (b"" if method == "HEAD" else body)
            )
            return

        if path == "/webrtc/whep":
            if method == "OPTIONS":
                conn.sendall(
                    b"HTTP/1.1 204 No Content\r\nAccess-Control-Allow-Origin: *\r\n"
                    b"Access-Control-Allow-Methods: POST, DELETE, OPTIONS\r\n"
                    b"Access-Control-Allow-Headers: Content-Type\r\nConnection: close\r\n\r\n"
                )
                return
            if method == "DELETE":
                conn.sendall(b"HTTP/1.1 200 OK\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if method != "POST":
                conn.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if not hub.webrtc:
                conn.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            clen = int(headers.get("content-length", "0") or "0")
            body_part = raw.split(b"\r\n\r\n", 1)[1]
            while len(body_part) < clen and len(body_part) < 65536:
                more = conn.recv(4096)
                if not more:
                    break
                body_part += more
            offer_sdp = body_part[:clen] if clen > 0 else body_part
            st_code, ans_sdp, loc = hub.webrtc.proxy_whep(offer_sdp, hub.host_ips)
            reason = "Created" if st_code == 201 else ("OK" if st_code == 200 else "Error")
            extra_loc = f"Location: /webrtc/whep\r\n" if loc else ""
            ctype = "application/sdp" if st_code in (200, 201) else "text/plain"
            conn.sendall(
                (
                    f"HTTP/1.1 {st_code} {reason}\r\nContent-Type: {ctype}\r\n"
                    "Cache-Control: no-store\r\nAccess-Control-Allow-Origin: *\r\n"
                    f"{extra_loc}Content-Length: {len(ans_sdp)}\r\nConnection: close\r\n\r\n"
                ).encode("ascii") + ans_sdp
            )
            return

        stream_routes = {
            "/stream.flac": "flac24",
            "/stream16.flac": "flac16",
            "/stream.aac": "aac320",
            "/stream_low.aac": "aac192",
            "/stream.wav": "wav32",
            "/stream64.wav": "wav64",
        }
        if path in stream_routes:
            serve_live_http_stream(conn, hub, method, stream_routes[path], client_ip=peer_ip, boost=("boost=1" in qs))
            return

        if path.startswith("/hls/alac/"):
            fname = path[len("/hls/alac/"):]
            if not hub.hls_alac or not re.fullmatch(r"(live\.m3u8|init\.mp4|live\d+\.m4s)", fname):
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if not hub.hls_alac.ensure_running():
                conn.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if fname == "live.m3u8":
                hub.hls_alac.wait_ready(timeout=3.0)
            fpath = os.path.join(hub.hls_alac.hls_dir, fname) if hub.hls_alac.hls_dir else ""
            if not fpath or not os.path.isfile(fpath):
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            try:
                with open(fpath, "rb") as f:
                    data = f.read()
            except OSError:
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            ctype = (
                "application/vnd.apple.mpegurl" if fname.endswith(".m3u8")
                else ("video/mp4" if fname.endswith(".mp4") else "audio/mp4")
            )
            total = len(data)
            rng = headers.get("range", "")
            m_rng = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m_rng and total > 0:
                s_str, e_str = m_rng.groups()
                start = int(s_str) if s_str else max(0, total - int(e_str or "0"))
                end = int(e_str) if (s_str and e_str) else total - 1
                end = min(end, total - 1)
                if start >= total or start > end:
                    conn.sendall(
                        f"HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{total}\r\nConnection: close\r\n\r\n".encode("ascii")
                    )
                    return
                slice_data = data[start:end + 1]
                conn.sendall(
                    (
                        f"HTTP/1.1 206 Partial Content\r\nContent-Type: {ctype}\r\n"
                        "Accept-Ranges: bytes\r\nCache-Control: no-store\r\nAccess-Control-Allow-Origin: *\r\n"
                        f"Content-Range: bytes {start}-{end}/{total}\r\n"
                        f"Content-Length: {len(slice_data)}\r\nConnection: close\r\n\r\n"
                    ).encode("ascii") + (b"" if method == "HEAD" else slice_data)
                )
                if method != "HEAD" and fname.endswith((".m4s", ".mp4")):
                    hub.record_http_tx(peer_ip, len(slice_data))
                return
            conn.sendall(
                (
                    f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\n"
                    "Accept-Ranges: bytes\r\nCache-Control: no-store\r\nAccess-Control-Allow-Origin: *\r\n"
                    f"Content-Length: {total}\r\nConnection: close\r\n\r\n"
                ).encode("ascii") + (b"" if method == "HEAD" else data)
            )
            if method != "HEAD" and fname.endswith((".m4s", ".mp4")):
                hub.record_http_tx(peer_ip, total)
            return

        if path == "/logo.png" and os.path.isfile(LOGO_PNG_PATH):
            with open(LOGO_PNG_PATH, "rb") as f:
                body = f.read()
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nCache-Control: no-store\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii") + body
            )
            return

        if path == "/icon.png" and os.path.isfile(ICON_PNG_PATH):
            with open(ICON_PNG_PATH, "rb") as f:
                body = f.read()
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nCache-Control: public, max-age=3600\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii") + body
            )
            return

        if path == "/keepalive.wav":
            body = KEEPALIVE_WAV
            total = len(body)
            rng = headers.get("range", "")
            m_rng = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m_rng and total > 0:
                s_str, e_str = m_rng.groups()
                start = int(s_str) if s_str else max(0, total - int(e_str or "0"))
                end = int(e_str) if (s_str and e_str) else total - 1
                end = min(end, total - 1)
                if start >= total or start > end:
                    conn.sendall(
                        f"HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{total}\r\nConnection: close\r\n\r\n".encode("ascii")
                    )
                    return
                slice_data = body[start:end + 1]
                conn.sendall(
                    (
                        "HTTP/1.1 206 Partial Content\r\nContent-Type: audio/wav\r\n"
                        "Accept-Ranges: bytes\r\nCache-Control: public, max-age=86400\r\n"
                        f"Content-Range: bytes {start}-{end}/{total}\r\n"
                        f"Content-Length: {len(slice_data)}\r\nConnection: close\r\n\r\n"
                    ).encode("ascii") + (b"" if method == "HEAD" else slice_data)
                )
                return
            conn.sendall(
                (
                    "HTTP/1.1 200 OK\r\nContent-Type: audio/wav\r\n"
                    "Accept-Ranges: bytes\r\nCache-Control: public, max-age=86400\r\n"
                    f"Content-Length: {total}\r\nConnection: close\r\n\r\n"
                ).encode("ascii") + (b"" if method == "HEAD" else body)
            )
            return

        if path == "/icon.svg":
            body = ICON_SVG.encode("utf-8")
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: image/svg+xml; charset=utf-8\r\nCache-Control: public, max-age=3600\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii") + body
            )
            return

        if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
            key = headers.get("sec-websocket-key", "")
            if not key:
                return
            accept = base64.b64encode(hashlib.sha1((key + WS_MAGIC).encode("ascii")).digest()).decode("ascii")
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            try:
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
            except OSError:
                pass
            conn.settimeout(None)
            conn.sendall((
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii"))

            send_lock = threading.Lock()
            closed = threading.Event()

            def safe_send(data: bytes) -> bool:
                with send_lock:
                    try:
                        conn.sendall(data)
                        return True
                    except OSError:
                        return False

            cs = hub.add_client(headers.get("user-agent", ""))
            cs.remote_ip = peer_ip
            cs.direct_send = safe_send

            safe_send(ws_frame(0x1, json.dumps({"type": "welcome", "id": cs.id, "name": cs.name}).encode("utf-8")))
            safe_send(hub.config_frame())
            safe_send(hub.room_frame())
            safe_send(hub.sources_frame())

            def writer() -> None:
                last_tx = time.monotonic()
                last_net_tx = time.monotonic()
                while not closed.is_set() and not hub.stop_event.is_set():
                    try:
                        item = cs.q.get(timeout=0.5)
                    except queue.Empty:
                        now_m = time.monotonic()
                        if cs.engine == "native" and now_m - last_net_tx >= 1.0:
                            last_net_tx = now_m
                            bps = hub.get_http_bps(cs.remote_ip)
                            if not safe_send(ws_frame(0x1, json.dumps({"type": "net", "bps": bps}).encode("utf-8"))):
                                break
                            last_tx = now_m
                        elif now_m - last_tx >= 18.0:
                            if not safe_send(ws_frame(0x9, b"rx")):
                                break
                            last_tx = now_m
                        continue
                    if item is None:
                        break
                    if not safe_send(item):
                        break
                    now_m = time.monotonic()
                    last_tx = now_m
                    if cs.engine == "native" and now_m - last_net_tx >= 1.0:
                        last_net_tx = now_m
                        bps = hub.get_http_bps(cs.remote_ip)
                        if not safe_send(ws_frame(0x1, json.dumps({"type": "net", "bps": bps}).encode("utf-8"))):
                            break
                closed.set()

            threading.Thread(target=writer, daemon=True).start()

            try:
                while not closed.is_set() and not hub.stop_event.is_set():
                    frm = ws_read_frame(conn)
                    if frm is None:
                        break
                    opcode, payload = frm
                    if opcode == 0x8:
                        safe_send(ws_frame(0x8, b""))
                        break
                    elif opcode == 0x9:
                        safe_send(ws_frame(0xA, payload))
                    elif opcode == 0x1:
                        try:
                            msg = json.loads(payload.decode("utf-8", errors="ignore"))
                            t = msg.get("type")
                            if t == "sync_req":
                                safe_send(ws_frame(0x1, json.dumps({
                                    "type": "sync_res",
                                    "t0": msg.get("t0", 0),
                                    "ts": time.monotonic() * 1000.0,
                                }).encode("utf-8")))
                            elif t == "sync_report":
                                cs.rtt_ms = float(msg.get("rttMs", 0.0))
                                cs.drift_ms = float(msg.get("driftMs", 0.0))
                            elif t == "tune":
                                cs.set_tune(msg.get("bufferMs"), msg.get("quality"), msg.get("engine"))
                            elif t == "set_focus":
                                hub.set_focus_pid(int(msg.get("pid", 0)))
                            elif t == "set_mode":
                                ok, reason = hub.set_room_mode(str(msg.get("mode", "")))
                                if not ok:
                                    safe_send(ws_frame(0x1, json.dumps({
                                        "type": "room_error",
                                        "code": reason,
                                        "listeners": hub.listener_count(),
                                    }).encode("utf-8")))
                            elif t == "set_pos":
                                hub.set_client_pos(
                                    int(msg.get("id", cs.id)),
                                    float(msg.get("x", cs.x)),
                                    float(msg.get("z", cs.z)),
                                    float(msg.get("y", cs.y)),
                                )
                            elif t == "set_rear_gain":
                                hub.set_rear_gain(float(msg.get("rearGain", 1.15)))
                            elif t == "auto_layout":
                                hub.auto_layout()
                            elif t == "chime":
                                hub.send_chime(int(msg.get("targetId", cs.id)))
                            elif t == "sweep":
                                hub.start_sweep()
                        except Exception:
                            pass
            finally:
                closed.set()
                cs.direct_send = None
                cs.push(None)
                hub.remove_client(cs)
            return

        if path == "/" or path == "/index.html":
            body = (
                PLAYER_HTML
                .replace("__HAS_FFMPEG__", "true" if FFMPEG_EXE else "false")
                .replace("__HAS_WEBRTC__", "true" if WEBRTC_READY else "false")
                .encode("utf-8")
            )
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + (b"" if method == "HEAD" else body)
            )
            return

        conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    except OSError:
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass


def bind_server_socket(preferred_port: int) -> Tuple[socket.socket, int]:
    for port in range(preferred_port, preferred_port + 11):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("0.0.0.0", port))
            srv.listen(16)
            return srv, port
        except OSError:
            srv.close()
    raise RuntimeError(f"No free port in range {preferred_port}..{preferred_port + 10}")


class CastService:
    def __init__(self, capture_exe: Optional[str], preferred_port: int = 8765) -> None:
        self.capture_exe = capture_exe
        self.preferred_port = preferred_port
        self.hub: Optional[AudioBroadcaster] = None
        self.srv: Optional[socket.socket] = None
        self.accept_thread: Optional[threading.Thread] = None
        self.port: int = 0
        self.ips: List[Tuple[str, str]] = []
        self.url: str = ""

    def is_running(self) -> bool:
        return bool(self.hub and not self.hub.stop_event.is_set() and self.srv)

    def start(self) -> Dict[str, object]:
        if self.is_running():
            return self.stats()
        self.ips = detect_local_ips()
        self.srv, self.port = bind_server_socket(self.preferred_port)
        self.srv.settimeout(0.5)
        primary_ip, _ = self.ips[0]
        self.url = f"http://{primary_ip}:{self.port}"
        self.hub = AudioBroadcaster(self.capture_exe)
        self.hub.host_ips = [ip for ip, _ in self.ips]
        threading.Thread(target=self.hub.run_capture_loop, daemon=True).start()
        for _ in range(24):
            if self.hub.ready:
                break
            time.sleep(0.05)

        def _accept_loop() -> None:
            hub = self.hub
            srv = self.srv
            if not hub or not srv:
                return
            while not hub.stop_event.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(target=handle_client, args=(conn, hub), daemon=True).start()

        self.accept_thread = threading.Thread(target=_accept_loop, daemon=True)
        self.accept_thread.start()
        return self.stats()

    def stats(self) -> Dict[str, object]:
        hub = self.hub
        return {
            "running": self.is_running(),
            "url": self.url,
            "ips": self.ips,
            "port": self.port,
            "device": hub.device_name if hub else "-",
            "sampleRate": hub.sample_rate if hub else 48000,
            "channels": hub.capture_channels if hub else 2,
            "mode": hub.room_mode if hub else "stereo",
            "listeners": hub.listener_count() if hub else 0,
        }

    def stop(self) -> None:
        if self.hub:
            self.hub.stop()
        if self.srv:
            try:
                self.srv.close()
            except OSError:
                pass
        if self.accept_thread and self.accept_thread.is_alive():
            self.accept_thread.join(timeout=1.5)
        self.srv = None
        self.hub = None
        self.accept_thread = None


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Resonix Laptop -> HP QR audio bridge")
    parser.add_argument("--capture", default=None, help="Path to wasapi_capture.exe")
    parser.add_argument("--port", type=int, default=8765, help="Preferred HTTP/WS port")
    parser.add_argument("--no-qr", action="store_true", help="Do not render QR code in terminal")
    parser.add_argument("--dump-qr-png", default=None, help="Write QR PNG for verification and exit")
    parser.add_argument("--test-url", default="http://192.168.1.2:8765", help="URL used with --dump-qr-png")
    args = parser.parse_args()

    if args.dump_qr_png:
        matrix = encode_qr(args.test_url)
        write_qr_png(matrix, args.dump_qr_png)
        print(f"QR_PNG_OK {args.dump_qr_png} ({len(matrix)}x{len(matrix)})")
        return 0

    enable_windows_vt()
    ips = detect_local_ips()
    srv, port = bind_server_socket(args.port)
    srv.settimeout(0.5)
    primary_ip, primary_label = ips[0]
    url = f"http://{primary_ip}:{port}"

    hub = AudioBroadcaster(args.capture)
    hub.host_ips = [ip for ip, _ in ips]
    threading.Thread(target=hub.run_capture_loop, daemon=True).start()
    for _ in range(20):
        if hub.ready:
            break
        time.sleep(0.05)

    if not args.no_qr:
        qr_matrix = encode_qr(url)
        sys.stdout.write("\n")
        sys.stdout.write("  \x1b[33mRESONIX\x1b[0m  \x1b[90mlaptop -> hp\x1b[0m\n\n")
        sys.stdout.write(render_qr_terminal(qr_matrix) + "\n\n")
        sys.stdout.write(f"  \x1b[97m{url}\x1b[0m  \x1b[90m({primary_label})\x1b[0m\n")
        for alt_ip, alt_label in ips[1:]:
            sys.stdout.write(f"  \x1b[90malt  http://{alt_ip}:{port}  ({alt_label})\x1b[0m\n")
        sys.stdout.write(f"\n  \x1b[90mSumber     \x1b[0m{hub.device_name} ({hub.sample_rate / 1000:.1f} kHz)\n")
        sys.stdout.write("  \x1b[90mPendengar  \x1b[0m0\n")
        sys.stdout.write("\n  \x1b[90mScan QR pakai kamera HP, lalu tekan Play. Ctrl+C untuk berhenti.\x1b[0m\n")
        sys.stdout.flush()

        def on_status() -> None:
            sys.stdout.write(f"\r  \x1b[90mPendengar  \x1b[0m{hub.listener_count()}  \x1b[90m·  {hub.room_mode}  ·  {hub.device_name}\x1b[0m\x1b[K")
            sys.stdout.flush()
        hub.set_status_callback(on_status)
    else:
        print(f"LISTENING {url} device={hub.device_name} rate={hub.sample_rate} ch={hub.capture_channels}", flush=True)

    import signal
    def _handle_stop(_signum, _frame) -> None:
        hub.stop()
    for _sig in ("SIGINT", "SIGTERM", "SIGBREAK"):
        _s = getattr(signal, _sig, None)
        if _s is not None:
            try:
                signal.signal(_s, _handle_stop)
            except Exception:
                pass

    try:
        while not hub.stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=handle_client, args=(conn, hub), daemon=True).start()
    except KeyboardInterrupt:
        pass
    finally:
        hub.stop()
        try:
            srv.close()
        except OSError:
            pass
        sys.stdout.write("\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
