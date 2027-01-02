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
BUILD_TAG = "v6.0"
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
PLAYER_HTML = r"""<!DOCTYPE html>
<html lang="id" data-theme="walnut">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="theme-color" content="#17110d">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Resonix">
<link rel="icon" type="image/png" href="/icon.png">
<link rel="apple-touch-icon" href="/icon.png">
<title>Resonix</title>
<style>
  :root,
  html[data-theme="walnut"]{
    --bg-a:#261a12;--bg-b:#120d0a;
    --deck:#1a130e;--deck-2:#241a13;--wood-trim:#5c3d26;
    --line:rgba(207,211,217,0.14);--line-strong:rgba(199,146,86,0.52);
    --ink:#ebe7df;--muted:#9e958a;--silver-hi:#eceef1;--bronze:#c79256;
    --live:#6fa87a;--wait:#c79256;--off:#72695f;--danger:#b86b56;
    --spec-a:#cfd3d9;--spec-b:#c79256;--shadow:rgba(0,0,0,0.58);
    --fader-track:#0e0a07;--chip:#211812;
    --ring-dark:#0d0805;--ring-light:#875a38;--bg-ring-op:0.36;
    --glass-well:rgba(10,7,5,0.64);
    --glass-bg:linear-gradient(180deg,rgba(242,243,245,0.22) 0%,rgba(199,146,86,0.16) 100%);
    --glass-pop-bg:linear-gradient(160deg,rgba(255,255,255,0.40) 0%,rgba(232,226,218,0.16) 46%,rgba(199,146,86,0.24) 100%);
    --glass-edge:rgba(242,243,245,0.34);
    --glass-ink:#f6f4ef;
    --room-bg:#120d09;--room-grid:rgba(218,212,204,0.19);
  }
  html[data-theme="mahogany"]{
    --bg-a:#2c1714;--bg-b:#120908;
    --deck:#1c100e;--deck-2:#291613;--wood-trim:#6a3228;
    --line:rgba(218,205,198,0.14);--line-strong:rgba(206,142,96,0.52);
    --ink:#f0e6de;--muted:#a49087;--silver-hi:#f2ece7;--bronze:#ce8e60;
    --live:#76ad82;--wait:#ce8e60;--off:#77645e;--danger:#c4715c;
    --spec-a:#d4ccc6;--spec-b:#ce8e60;--shadow:rgba(0,0,0,0.62);
    --fader-track:#100807;--chip:#241411;
    --ring-dark:#0f0504;--ring-light:#8a4536;--bg-ring-op:0.36;
    --glass-well:rgba(12,6,5,0.66);
    --glass-bg:linear-gradient(180deg,rgba(244,236,232,0.21) 0%,rgba(206,142,96,0.16) 100%);
    --glass-pop-bg:linear-gradient(160deg,rgba(255,248,244,0.38) 0%,rgba(234,218,210,0.16) 46%,rgba(206,142,96,0.24) 100%);
    --glass-edge:rgba(244,236,232,0.32);
    --glass-ink:#f7efe9;
    --room-bg:#140a08;--room-grid:rgba(224,210,202,0.19);
  }
  html[data-theme="marantz"]{
    --bg-a:#d9cfc0;--bg-b:#bfb29e;
    --deck:#e8e1d5;--deck-2:#dcd3c3;--wood-trim:#5e3e27;
    --line:rgba(52,38,26,0.16);--line-strong:rgba(138,94,50,0.55);
    --ink:#261c14;--muted:#685b4c;--silver-hi:#241a12;--bronze:#9c6b36;
    --live:#4b7d57;--wait:#9c6b36;--off:#8c8071;--danger:#9f4a36;
    --spec-a:#5b5e63;--spec-b:#9c6b36;--shadow:rgba(38,26,15,0.26);
    --fader-track:#c7bba8;--chip:#dfd7c9;
    --ring-dark:#8d7154;--ring-light:#f8f3ea;--bg-ring-op:0.34;
    --glass-well:rgba(176,162,142,0.56);
    --glass-bg:linear-gradient(180deg,rgba(255,252,247,0.72) 0%,rgba(232,222,208,0.54) 100%);
    --glass-pop-bg:linear-gradient(160deg,rgba(255,255,255,0.82) 0%,rgba(242,235,224,0.44) 50%,rgba(196,152,102,0.28) 100%);
    --glass-edge:rgba(255,255,255,0.82);
    --glass-ink:#241a12;
    --room-bg:#d5cab8;--room-grid:rgba(52,38,26,0.22);
  }
  html[data-theme="graphite"]{
    --bg-a:#26282d;--bg-b:#111215;
    --deck:#17181b;--deck-2:#202226;--wood-trim:#6f4b30;
    --line:rgba(220,224,230,0.13);--line-strong:rgba(195,148,96,0.50);
    --ink:#eceef0;--muted:#90969e;--silver-hi:#f2f4f6;--bronze:#c39460;
    --live:#6fa87a;--wait:#c39460;--off:#686e77;--danger:#b86b56;
    --spec-a:#cfd4da;--spec-b:#c39460;--shadow:rgba(0,0,0,0.62);
    --fader-track:#0d0e10;--chip:#1d1f23;
    --ring-dark:#07080a;--ring-light:#60646c;--bg-ring-op:0.28;
    --glass-well:rgba(9,10,12,0.66);
    --glass-bg:linear-gradient(180deg,rgba(236,240,245,0.20) 0%,rgba(195,148,96,0.14) 100%);
    --glass-pop-bg:linear-gradient(160deg,rgba(255,255,255,0.38) 0%,rgba(216,220,226,0.16) 46%,rgba(195,148,96,0.22) 100%);
    --glass-edge:rgba(236,240,245,0.32);
    --glass-ink:#f4f5f7;
    --room-bg:#101114;--room-grid:rgba(220,224,230,0.18);
  }

  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent;margin:0;padding:0}
  button,input{font-family:inherit}
  button{touch-action:manipulation}
  body{
    min-height:100vh;min-height:100dvh;
    background:radial-gradient(ellipse at 50% 10%,var(--bg-a) 0%,var(--bg-b) 74%);
    color:var(--ink);
    font-family:Georgia,"Times New Roman",serif;
    display:flex;flex-direction:column;align-items:center;
    padding:calc(env(safe-area-inset-top,0px) + 14px) 12px calc(env(safe-area-inset-bottom,0px) + 26px);
    transition:background .3s ease,color .25s ease;
    overflow-x:hidden;position:relative;
  }
  .sans{font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}

  #woodBg{
    position:fixed;top:0;right:0;bottom:0;left:0;inset:0;
    width:100%;height:100%;
    pointer-events:none;z-index:0;
    transform:translateZ(0);
    opacity:var(--bg-ring-op);
    transition:opacity .3s ease;
  }

  .deck{
    position:relative;z-index:1;
    width:100%;max-width:416px;
    background:linear-gradient(180deg,var(--deck-2) 0%,var(--deck) 100%);
    border:1px solid var(--line);
    border-top:3px solid var(--wood-trim);
    border-bottom:3px solid var(--wood-trim);
    border-radius:22px;
    padding:16px 16px 14px;
    box-shadow:0 24px 56px var(--shadow),inset 0 1px 0 rgba(255,255,255,0.08);
    overflow:visible;
  }

  /* Multi-view routing (#home, #eq, #surround) */
  .view{display:none;animation:viewIn .16s ease}
  .view.active{display:block}
  @keyframes viewIn{from{opacity:0.9;transform:translateY(4px)}to{opacity:1;transform:translateY(0)}}

  .deck-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;position:relative}
  .brand{font-size:19px;font-weight:700;letter-spacing:.18em;color:var(--silver-hi);flex-shrink:0}
  .head-right{display:flex;align-items:center;gap:6px;position:relative;z-index:40;min-width:0}
  .head-right.has-open{z-index:95}
  .head-pill{
    display:inline-flex;align-items:center;gap:4px;padding:4px 10px;border-radius:999px;
    background:var(--glass-bg);border:1px solid var(--glass-edge);color:var(--glass-ink);
    font-size:10.5px;font-weight:600;letter-spacing:.03em;cursor:pointer;white-space:nowrap;
    transition:border-color .15s ease,transform .12s ease,background .15s ease;
  }
  .head-pill:active{transform:scale(0.95);border-color:var(--line-strong)}
  .head-pill.open{border-color:var(--line-strong);background:var(--deck-2)}
  .status-pill{
    display:flex;align-items:center;gap:6px;padding:4px 11px;border-radius:999px;
    background:var(--chip);border:1px solid var(--line);font-size:11px;color:var(--muted);
    white-space:nowrap;flex-shrink:0;
  }
  .dot{width:7px;height:7px;border-radius:50%;background:var(--off);flex-shrink:0}
  .dot.live{background:var(--live);box-shadow:0 0 8px var(--live)}
  .dot.wait{background:var(--wait)}

  /* Sub-page header */
  .sub-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px}
  .back-btn{
    width:34px;height:32px;border-radius:10px;border:1px solid var(--line);
    background:var(--chip);color:var(--silver-hi);cursor:pointer;
    display:flex;align-items:center;justify-content:center;flex-shrink:0;
    transition:border-color .15s ease,transform .12s ease;
  }
  .back-btn:active{transform:scale(0.94);border-color:var(--line-strong)}
  .sub-title{font-size:15px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--silver-hi);flex:1}

  .swatch{width:11px;height:11px;border-radius:50%;border:1px solid rgba(255,255,255,0.28);flex-shrink:0}

  /* Unified Quick Bar: Mode | Mesin | Fokus Aplikasi (Zero dead corner space) */
  .quick-bar{
    position:relative;z-index:30;
    display:grid;grid-template-columns:1fr 1fr 1.25fr;gap:4px;
    padding:3px;margin:0 0 8px;border-radius:12px;
    background:var(--glass-well);border:1px solid var(--line);
    box-shadow:inset 0 1px 4px rgba(0,0,0,0.34);
  }
  .quick-bar.has-open{z-index:90}
  .qb-btn{
    display:flex;align-items:center;justify-content:center;gap:4px;
    height:29px;padding:0 8px;border-radius:9px;
    border:1px solid transparent;background:var(--glass-bg);
    color:var(--glass-ink);font-size:11px;font-weight:600;letter-spacing:.02em;
    cursor:pointer;min-width:0;white-space:nowrap;
    transition:border-color .15s ease,background .15s ease,transform .12s ease;
  }
  .qb-btn > span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .qb-btn:active{transform:scale(0.97)}
  .qb-btn.open{border-color:var(--line-strong);background:var(--deck-2)}
  .cp-chev{opacity:0.78;transition:transform .16s ease;flex-shrink:0}
  .head-pill.open .cp-chev,.qb-btn.open .cp-chev{transform:rotate(180deg)}

  .pop-menu{
    display:none;position:absolute;left:0;z-index:60;
    padding:10px;border-radius:16px;
    background:rgba(26,19,14,0.96);
    border:1px solid var(--line-strong);
    box-shadow:0 18px 40px rgba(0,0,0,0.62),inset 0 1px 0 rgba(255,255,255,0.18);
  }
  html[data-theme="mahogany"] .pop-menu{background:rgba(28,16,14,0.96)}
  html[data-theme="graphite"] .pop-menu{background:rgba(23,24,27,0.96)}
  html[data-theme="marantz"] .pop-menu{background:rgba(232,225,213,0.97)}
  .pop-menu.pop-down{top:calc(100% + 6px);width:252px}
  .pop-menu.pop-engine{width:274px}
  .pop-menu.pop-right{left:auto;right:0}
  .pop-menu.pop-theme{width:206px}
  .pop-menu.pop-src{width:280px;max-height:300px;overflow-y:auto}
  .pop-menu.open{
    display:block;
    -webkit-backdrop-filter:blur(12px) saturate(1.3);
    backdrop-filter:blur(12px) saturate(1.3);
    animation:popIn .15s cubic-bezier(.22,1.25,.36,1);
  }
  .pop-menu.shake{animation:segShake .34s ease}
  @keyframes popIn{from{opacity:0;transform:scale(0.95)}to{opacity:1;transform:scale(1)}}

  .pop-head{
    display:flex;justify-content:space-between;align-items:center;gap:8px;
    padding:0 4px 7px;margin-bottom:6px;border-bottom:1px solid var(--line);
    font-size:10px;letter-spacing:.10em;text-transform:uppercase;color:var(--muted);
  }
  .pop-badge{color:var(--silver-hi);font-weight:600;letter-spacing:.03em;text-transform:none;font-variant-numeric:tabular-nums;white-space:nowrap}
  .pop-badge.locked{color:var(--bronze)}

  .pop-opt{
    width:100%;display:flex;align-items:center;justify-content:space-between;gap:8px;
    padding:8px 9px;border-radius:10px;border:1px solid transparent;
    background:transparent;color:var(--ink);text-align:left;cursor:pointer;
    margin-bottom:4px;transition:background .12s ease,border-color .12s ease;
  }
  .pop-opt:last-child{margin-bottom:0}
  .pop-opt.on{
    border-color:var(--line-strong);
    background:linear-gradient(180deg,rgba(199,146,86,0.28),rgba(199,146,86,0.12));
  }
  .pop-opt.dim{opacity:0.55}
  .pop-opt:active{transform:scale(0.985)}
  .pop-opt-txt{display:flex;flex-direction:column;gap:2px;min-width:0;flex:1}
  .pop-opt-title{display:flex;align-items:center;gap:5px;font-size:12px;font-weight:600;color:var(--silver-hi);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .pop-opt-sub{font-size:10px;color:var(--muted);line-height:1.25;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .pop-tag{
    font-size:9.5px;font-weight:600;padding:2px 6px;border-radius:999px;
    border:1px solid var(--line);color:var(--muted);white-space:nowrap;flex-shrink:0;
  }
  .pop-tag.hires{border-color:var(--line-strong);color:var(--bronze)}
  .pop-tag.cd{border-color:rgba(111,168,122,0.5);color:var(--live)}
  .pop-check{
    width:8px;height:8px;border-radius:50%;border:1.5px solid var(--line);
    background:transparent;flex-shrink:0;
  }
  .pop-opt.on .pop-check{border-color:var(--bronze);background:var(--bronze)}
  .pop-sep{height:1px;background:var(--line);margin:6px 0}
  .pop-surr-btn{
    width:100%;display:flex;align-items:center;gap:9px;text-align:left;
    padding:7px 8px;border-radius:11px;border:1px solid var(--line);
    background:var(--fader-track);color:var(--ink);cursor:pointer;
    transition:border-color .14s ease,transform .12s ease;
  }
  .pop-surr-btn:active{transform:scale(0.98);border-color:var(--line-strong)}
  .pop-surr-btn.ready{border-color:var(--line-strong)}
  .pop-surr-btn .mini-quad{width:30px;height:30px;border-radius:8px;padding:6px;gap:4px}
  .pop-surr-btn.ready .nav-sub{color:var(--live)}

  .hero-stage{
    display:flex;align-items:center;justify-content:center;gap:10px;
    padding:0 2px;margin:4px auto 10px;
    contain:layout style;
  }
  .dial-wrap{
    position:relative;
    width:clamp(216px,60vw,246px);height:clamp(216px,60vw,246px);
    flex-shrink:0;
    display:flex;align-items:center;justify-content:center;
  }
  #spec{
    position:absolute;top:0;right:0;bottom:0;left:0;inset:0;
    width:100%;height:100%;display:block;pointer-events:none;
  }
  .wood-btn{
    position:relative;z-index:2;
    width:68%;height:auto;
    border:none;background:transparent;padding:0;cursor:pointer;
    display:flex;align-items:center;justify-content:center;
    -webkit-user-select:none;user-select:none;
    transition:transform .14s ease;
  }
  .wood-btn::before{
    content:"";position:absolute;inset:-14%;border-radius:50%;
    background:radial-gradient(circle,rgba(216,146,82,0.34) 0%,rgba(216,146,82,0) 68%);
    opacity:0;pointer-events:none;transition:opacity .22s ease;z-index:-1;
  }
  .wood-btn:active{transform:scale(0.94)}
  .wood-btn.active::before{opacity:1}
  .wood-btn img{width:100%;height:auto;display:block;pointer-events:none}

  .vol-col{display:flex;flex-direction:column;align-items:center;gap:7px;width:44px;flex-shrink:0}
  .vol-pct{
    font-size:10px;font-weight:600;color:var(--silver-hi);
    font-variant-numeric:tabular-nums;min-height:14px;line-height:14px;letter-spacing:.02em;
  }
  .vol-rail{
    position:relative;width:38px;height:172px;border-radius:19px;
    background:var(--glass-well);border:1px solid var(--line);
    box-shadow:inset 0 2px 7px rgba(0,0,0,0.34),0 1px 0 rgba(255,255,255,0.06);
    overflow:hidden;touch-action:none;
    -webkit-user-select:none;user-select:none;-webkit-touch-callout:none;
    cursor:ns-resize;outline:none;
    transition:transform .16s cubic-bezier(.22,1.3,.36,1),border-color .16s ease,box-shadow .16s ease;
  }
  .vol-rail.sliding{
    transform:scale(1.06,1.02);border-color:var(--line-strong);
    box-shadow:inset 0 2px 7px rgba(0,0,0,0.32),0 0 0 2px rgba(199,146,86,0.22),0 8px 18px rgba(0,0,0,0.32);
  }
  .vol-fill{
    position:absolute;left:0;right:0;bottom:0;height:66.67%;
    background:linear-gradient(0deg,rgba(199,146,86,0.68) 0%,rgba(222,226,232,0.48) 100%);
    pointer-events:none;border-radius:0 0 18px 18px;
  }
  .vol-rail.muted .vol-fill{opacity:0.22}
  .vol-unity{
    position:absolute;left:6px;right:6px;bottom:calc(6px + (100% - 12px) * 0.6667);height:1px;
    background:var(--line-strong);opacity:.65;pointer-events:none;z-index:2;
  }
  .vol-handle{
    position:absolute;left:6px;right:6px;height:5px;border-radius:999px;
    background:linear-gradient(180deg,#f5f6f8 0%,#b8bcc4 100%);
    box-shadow:0 1px 4px rgba(0,0,0,0.52);bottom:calc(66.67% - 2.5px);
    pointer-events:none;z-index:3;
  }
  .mute-btn{
    width:34px;height:28px;border-radius:9px;border:1px solid var(--line);
    background:var(--fader-track);color:var(--ink);font-size:13px;cursor:pointer;
    display:flex;align-items:center;justify-content:center;flex-shrink:0;transition:all .14s ease;
  }
  .mute-btn.muted{border-color:#a56f59;background:rgba(165,111,89,0.22);color:#e9bfb0}

  .ctrl-box{
    position:relative;
    background:var(--chip);border:1px solid var(--line);border-radius:14px;
    padding:11px 12px 10px;margin-bottom:10px;overflow:visible;
    contain:layout style;
  }
  .ctrl-top{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:7px;font-size:11px;gap:8px}
  .ctrl-label{letter-spacing:.10em;text-transform:uppercase;color:var(--muted)}
  .ctrl-read{color:var(--silver-hi);font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
  .ctrl-read span.acc{color:var(--bronze);font-weight:500;margin-left:4px}
  .ctrl-read span.live-buf{color:var(--live);font-weight:500;margin-left:6px;font-size:10px}

  input[type=range].hifi{
    -webkit-appearance:none;appearance:none;width:100%;height:6px;border-radius:999px;
    background:var(--fader-track);border:1px solid var(--line);outline:none;cursor:pointer;touch-action:pan-x;
  }
  input[type=range].hifi::-webkit-slider-thumb{
    -webkit-appearance:none;appearance:none;width:20px;height:20px;border-radius:50%;
    background:radial-gradient(circle at 35% 32%,#f0f1f3 0%,#b8bcc2 55%,#6b6f76 100%);
    border:1.5px solid #3a291c;box-shadow:0 2px 6px rgba(0,0,0,0.45);
  }
  input[type=range].hifi::-moz-range-thumb{
    width:20px;height:20px;border-radius:50%;
    background:radial-gradient(circle at 35% 32%,#f0f1f3 0%,#b8bcc2 55%,#6b6f76 100%);
    border:1.5px solid #3a291c;box-shadow:0 2px 6px rgba(0,0,0,0.45);
  }
  .scale{display:flex;justify-content:space-between;font-size:10px;color:var(--muted);margin-top:6px;letter-spacing:.02em}

  /* iOS Liquid Glass Hold-Pop-Slide Controls */
  .glass-block{margin-top:10px;padding-top:9px;border-top:1px solid var(--line);overflow:visible}
  .glass-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:6px}
  .glass-title{font-size:10px;letter-spacing:.10em;text-transform:uppercase;color:var(--muted)}
  .glass-spec{font-size:10px;color:var(--silver-hi);font-weight:500;font-variant-numeric:tabular-nums;white-space:nowrap}
  .glass-spec.locked{color:var(--bronze)}

  .glass-seg{
    position:relative;display:grid;width:100%;padding:3px;border-radius:12px;
    background:var(--glass-well);border:1px solid var(--line);
    box-shadow:inset 0 1px 4px rgba(0,0,0,0.34);overflow:visible;
    -webkit-user-select:none;user-select:none;-webkit-touch-callout:none;
    touch-action:pan-y;cursor:pointer;
  }
  .glass-seg.cols-4{grid-template-columns:repeat(4,1fr)}
  .glass-seg.cols-3{grid-template-columns:repeat(3,1fr)}
  .glass-seg.cols-2{grid-template-columns:repeat(2,1fr)}
  .glass-seg.is-popped{z-index:20}
  .glass-seg.shake{animation:segShake .34s ease}
  @keyframes segShake{
    0%,100%{transform:translateX(0)}
    22%{transform:translateX(-4px)}
    55%{transform:translateX(4px)}
    80%{transform:translateX(-2px)}
  }

  .glass-thumb{
    position:absolute;top:3px;bottom:3px;left:3px;
    width:calc((100% - 6px) / var(--seg-count,4));border-radius:9px;
    background:var(--glass-bg);border:1px solid var(--glass-edge);
    box-shadow:0 3px 10px rgba(0,0,0,0.32),inset 0 1px 0 rgba(255,255,255,0.44),inset 0 -1px 0 rgba(0,0,0,0.18);
    transform-origin:center center;
    transform:translate3d(var(--tx,0px),var(--ty,0px),0) scale(var(--scx,1),var(--scy,1)) scaleX(var(--sx,1));
    transition:transform .28s cubic-bezier(.22,1.32,.36,1),background .18s ease,box-shadow .20s ease,border-color .18s ease;
    pointer-events:none;z-index:2;overflow:hidden;
  }
  .glass-thumb::before{
    content:"";position:absolute;top:-20%;left:0;right:0;height:66%;
    background:radial-gradient(ellipse 68% 90% at var(--shine-x,50%) 0%,rgba(255,255,255,0.52) 0%,rgba(255,255,255,0.10) 58%,rgba(255,255,255,0) 100%);
    pointer-events:none;transition:opacity .18s ease;opacity:0.65;
  }
  .glass-thumb.dragging{transition:background .16s ease,box-shadow .16s ease,border-color .16s ease}
  .glass-thumb.popped{
    background:var(--glass-pop-bg);
    -webkit-backdrop-filter:blur(10px) saturate(1.6);
    backdrop-filter:blur(10px) saturate(1.6);
    border-color:rgba(255,255,255,0.74);
    box-shadow:0 12px 28px rgba(0,0,0,0.48),inset 0 1.5px 1px rgba(255,255,255,0.88),inset 0 -2px 6px rgba(255,255,255,0.20),0 0 16px rgba(236,238,241,0.22);
    z-index:6;
  }
  .glass-thumb.popped::before{opacity:1}

  .glass-opt{
    position:relative;z-index:3;display:flex;align-items:center;justify-content:center;gap:4px;
    height:32px;padding:0 4px;font-size:11px;font-weight:600;letter-spacing:.03em;
    color:var(--muted);white-space:nowrap;
    transition:color .14s ease,transform .16s ease,opacity .14s ease;pointer-events:none;
  }
  .glass-opt.on{color:var(--glass-ink)}
  .glass-opt.hover{color:var(--silver-hi);transform:scale(1.07)}
  .glass-opt.dim{opacity:0.52}
  .glass-opt.locked{opacity:0.30;filter:grayscale(0.5);text-decoration:line-through;text-decoration-color:rgba(207,211,217,0.45)}
  .lock-ico{width:10px;height:10px;opacity:0.85;flex-shrink:0}

  /* Navigation Row Card (Ruang 3D -> #surround) */
  .nav-card{
    width:100%;display:flex;align-items:center;gap:12px;text-align:left;
    background:var(--chip);border:1px solid var(--line);border-radius:14px;
    padding:10px 12px;margin-bottom:10px;color:var(--ink);cursor:pointer;
    transition:border-color .16s ease,transform .12s ease,background .16s ease;
  }
  .nav-card:active{transform:scale(0.985)}
  .nav-card.ready{border-color:var(--line-strong)}
  .mini-quad{
    width:38px;height:38px;border-radius:10px;background:var(--room-bg);
    border:1px solid var(--line);display:grid;grid-template-columns:1fr 1fr;gap:5px;
    padding:8px;flex-shrink:0;
  }
  .mq-dot{border-radius:50%;background:var(--off);opacity:0.35;transition:all .2s ease}
  .mq-dot.on{background:var(--bronze);opacity:1;box-shadow:0 0 6px rgba(199,146,86,0.6)}
  .nav-meta{flex:1;min-width:0}
  .nav-title{font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--silver-hi)}
  .nav-sub{font-size:11px;color:var(--muted);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .nav-card.ready .nav-sub{color:var(--live)}
  .chev-btn{
    display:flex;align-items:center;gap:4px;border:1px solid var(--line);
    background:var(--fader-track);color:var(--silver-hi);
    font-size:10px;letter-spacing:.04em;border-radius:999px;padding:4px 9px;cursor:pointer;
    transition:border-color .15s ease,transform .12s ease;white-space:nowrap;
  }
  .chev-btn:active{transform:scale(0.95);border-color:var(--line-strong)}
  .chev-plain{color:var(--muted);display:flex;align-items:center;flex-shrink:0}

  /* 8-Band Hold-then-Slide Graphic EQ (Fits Cleanly in 1 Row — Zero Scroll) */
  .eq-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;gap:8px}
  .eq-actions{display:flex;align-items:center;gap:6px}
  .eq-reset{
    border:1px solid var(--line);background:transparent;color:var(--muted);
    font-size:10px;letter-spacing:.08em;text-transform:uppercase;border-radius:6px;padding:3px 8px;cursor:pointer;
  }
  .eq-reset:active{color:var(--ink);border-color:var(--line-strong)}

  .eq-wrap{position:relative;padding:2px 0 4px}
  .eq-inner{position:relative;display:grid;grid-template-columns:repeat(8,1fr);width:100%}
  .eq-curve{
    position:absolute;left:0;right:0;top:17px;width:100%;height:152px;
    pointer-events:none;z-index:1;
  }
  .eq-wrap.tall .eq-curve{height:176px}
  .eq-band{display:flex;flex-direction:column;align-items:center;gap:3px;position:relative;z-index:2;min-width:0}
  .eq-db{
    font-size:9px;color:var(--muted);font-variant-numeric:tabular-nums;
    min-height:14px;line-height:14px;transition:transform .14s ease,color .14s ease;
  }
  .eq-band.nonzero .eq-db{color:var(--silver-hi)}
  .eq-band.armed .eq-db{color:var(--bronze);transform:scale(1.18);font-weight:700}

  .eq-track{
    position:relative;width:30px;height:152px;
    display:flex;align-items:center;justify-content:center;
    touch-action:pan-y;
    -webkit-user-select:none;user-select:none;-webkit-touch-callout:none;cursor:ns-resize;
  }
  .eq-wrap.tall .eq-track{height:176px}
  .eq-rail{
    position:absolute;left:50%;top:12px;bottom:12px;width:4px;
    transform:translateX(-50%);border-radius:999px;
    background:var(--fader-track);border:1px solid var(--line);pointer-events:none;
  }
  .eq-zero{
    position:absolute;left:6px;right:6px;top:50%;height:1px;
    background:var(--line-strong);opacity:.55;pointer-events:none;
  }
  .eq-fill{
    position:absolute;left:50%;width:3px;transform:translateX(-50%);
    top:50%;height:0px;border-radius:999px;
    background:linear-gradient(180deg,var(--spec-a) 0%,var(--bronze) 100%);pointer-events:none;
  }
  .eq-knob{
    position:absolute;left:50%;top:50%;width:16px;height:16px;border-radius:50%;
    transform:translate(-50%,-50%);
    background:radial-gradient(circle at 35% 32%,#f0f1f3 0%,#b8bcc2 55%,#6b6f76 100%);
    border:1.5px solid #3a291c;box-shadow:0 2px 5px rgba(0,0,0,0.46);pointer-events:none;
    transition:transform .14s cubic-bezier(.22,1.35,.36,1),box-shadow .14s ease,border-color .14s ease;
  }
  .eq-track.armed .eq-knob{
    transform:translate(-50%,-50%) scale(1.30);
    border-color:rgba(255,255,255,0.85);
    box-shadow:0 0 0 4px rgba(199,146,86,0.28),0 6px 14px rgba(0,0,0,0.52);
  }
  .eq-hz{font-size:9px;color:var(--muted);letter-spacing:.01em;margin-top:1px}

  /* EQ Preset Sub-Page (#eq) */
  .preset-sec-title{
    font-size:10px;letter-spacing:.10em;text-transform:uppercase;color:var(--muted);
    margin:4px 0 8px;display:flex;justify-content:space-between;align-items:center;
  }
  .preset-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-bottom:12px}
  .p-btn{
    padding:9px 4px;border-radius:10px;border:1px solid var(--line);
    background:var(--fader-track);color:var(--muted);font-size:11px;font-weight:600;
    cursor:pointer;transition:all .14s ease;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
  }
  .p-btn.on{
    color:var(--ink);border-color:var(--line-strong);
    background:linear-gradient(180deg,rgba(199,146,86,0.32),rgba(199,146,86,0.12));
  }
  .p-btn:active{transform:scale(0.96)}

  .save-row{display:flex;gap:6px;margin-bottom:10px}
  .save-inp{
    flex:1;min-width:0;padding:8px 11px;border-radius:10px;
    border:1px solid var(--line);background:var(--fader-track);color:var(--ink);
    font-size:12px;outline:none;
  }
  .save-inp:focus{border-color:var(--line-strong)}
  .save-btn{
    padding:8px 14px;border-radius:10px;border:1px solid var(--line-strong);
    background:linear-gradient(180deg,rgba(199,146,86,0.34),rgba(199,146,86,0.16));
    color:var(--ink);font-size:11px;font-weight:600;letter-spacing:.05em;cursor:pointer;white-space:nowrap;
  }
  .custom-list{display:flex;flex-wrap:wrap;gap:6px}
  .c-chip{
    display:inline-flex;align-items:center;gap:5px;
    border:1px solid var(--line);background:var(--fader-track);border-radius:999px;
    padding:5px 6px 5px 11px;font-size:11px;color:var(--ink);
  }
  .c-chip.on{border-color:var(--line-strong);background:rgba(199,146,86,0.18)}
  .c-chip-name{cursor:pointer;max-width:130px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .c-chip-del{
    width:18px;height:18px;border-radius:50%;border:none;background:rgba(255,255,255,0.08);
    color:var(--muted);font-size:12px;line-height:1;cursor:pointer;display:flex;align-items:center;justify-content:center;
  }
  .c-chip-del:active{color:var(--danger)}
  .empty-note{font-size:11px;color:var(--muted);padding:4px 2px}

  /* 3D Surround Room Sub-Page (#surround) */
  .room-stage{
    position:relative;border-radius:16px;overflow:hidden;
    background:radial-gradient(ellipse at 50% 42%,rgba(199,146,86,0.08) 0%,var(--room-bg) 72%);
    border:1px solid var(--line);margin-bottom:10px;
  }
  #room3d{display:block;width:100%;height:292px;touch-action:none;cursor:grab}
  #room3d.dragging{cursor:grabbing}
  .room-lock-ov{
    position:absolute;top:0;right:0;bottom:0;left:0;inset:0;
    background:rgba(14,10,7,0.24);
    -webkit-backdrop-filter:blur(1.2px);backdrop-filter:blur(1.2px);
    display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;
    padding:18px;text-align:center;z-index:4;
  }
  html[data-theme="marantz"] .room-lock-ov{background:rgba(220,211,195,0.34)}
  .room-lock-ov.hidden{display:none}
  .lock-badge{
    display:inline-flex;align-items:center;gap:6px;padding:6px 13px;border-radius:999px;
    border:1px solid var(--line-strong);background:var(--deck);color:var(--bronze);
    font-size:12px;font-weight:600;letter-spacing:.05em;
  }
  .lock-slots{display:flex;gap:8px;margin-top:2px}
  .slot-pill{
    padding:4px 10px;border-radius:8px;border:1px solid var(--line);
    background:var(--deck);font-size:10px;color:var(--muted);font-weight:600;
  }
  .slot-pill.on{border-color:var(--live);color:var(--live)}

  .room-actions{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin-bottom:10px}
  .act-btn{
    padding:8px 6px;border-radius:10px;border:1px solid var(--line);
    background:var(--fader-track);color:var(--ink);font-size:10.5px;font-weight:600;
    letter-spacing:.03em;cursor:pointer;transition:all .14s ease;white-space:nowrap;
  }
  .act-btn:active{transform:scale(0.96);border-color:var(--line-strong)}
  .act-btn:disabled{opacity:.42;cursor:not-allowed}

  .dev-roster{display:flex;flex-direction:column;gap:6px}
  .dev-item{
    display:flex;align-items:center;gap:8px;padding:8px 10px;border-radius:11px;
    border:1px solid var(--line);background:var(--fader-track);
  }
  .dev-item.sel{border-color:var(--line-strong);background:rgba(199,146,86,0.12)}
  .dev-role{
    min-width:34px;text-align:center;padding:3px 6px;border-radius:7px;
    background:var(--chip);border:1px solid var(--line-strong);
    font-size:10px;font-weight:700;color:var(--bronze);
  }
  .dev-item.empty .dev-role{border-color:var(--line);color:var(--muted);opacity:.5}
  .dev-info{flex:1;min-width:0}
  .dev-name{font-size:11.5px;font-weight:600;color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .dev-sync{font-size:9.5px;color:var(--muted);font-variant-numeric:tabular-nums;margin-top:1px}
  .dev-item.live-sync .dev-sync{color:var(--live)}
  .ping-btn{
    padding:4px 9px;border-radius:7px;border:1px solid var(--line);background:var(--chip);
    color:var(--silver-hi);font-size:10px;font-weight:600;cursor:pointer;flex-shrink:0;
  }
  .ping-btn:active{border-color:var(--line-strong)}

  .foot{
    border-top:1px solid var(--line);padding-top:9px;margin-top:2px;
    display:flex;flex-direction:column;gap:4px;font-size:11px;color:var(--muted);
    contain:layout style;
  }
  .foot-row{display:flex;justify-content:space-between;align-items:center;gap:10px}
  .foot-row span:first-child{flex-shrink:0}
  .foot-row span:last-child{color:var(--ink);text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:254px}
  .foot-row span.honest-lossy{color:var(--muted)}
  .foot-row span.honest-hires{color:var(--bronze)}
  .foot-row span.honest-cd{color:var(--live)}
</style>
</head>
<body>

<canvas id="woodBg" aria-hidden="true"></canvas>

<main class="deck">

  <!-- ===================== VIEW 1: HOME (#home) ===================== -->
  <section id="viewHome" class="view active">
    <header class="deck-head">
      <div class="brand">RESONIX</div>
      <div class="head-right sans">
        <button id="themePopBtn" class="head-pill" type="button" aria-haspopup="true" aria-expanded="false">
          <span>Tema</span>
          <svg class="cp-chev" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
        </button>
        <div class="status-pill">
          <span id="dot" class="dot"></span>
          <span id="statusText">Siap</span>
        </div>
        <div id="themePopMenu" class="pop-menu pop-down pop-right pop-theme" role="menu" aria-label="Pilih tema">
          <div class="pop-head"><span>Tema</span><span id="themePopCur" class="pop-badge">Walnut</span></div>
          <button class="pop-opt on th-opt" type="button" data-theme="walnut">
            <span style="display:flex;align-items:center;gap:8px"><span class="swatch" style="background:linear-gradient(135deg,#6f482c,#c79256)"></span><span class="pop-opt-title">Walnut</span></span>
            <span class="pop-check"></span>
          </button>
          <button class="pop-opt th-opt" type="button" data-theme="mahogany">
            <span style="display:flex;align-items:center;gap:8px"><span class="swatch" style="background:linear-gradient(135deg,#6a2d24,#ce8e60)"></span><span class="pop-opt-title">Mahogany</span></span>
            <span class="pop-check"></span>
          </button>
          <button class="pop-opt th-opt" type="button" data-theme="marantz">
            <span style="display:flex;align-items:center;gap:8px"><span class="swatch" style="background:linear-gradient(135deg,#e8e1d5,#5e3e27)"></span><span class="pop-opt-title">Marantz</span></span>
            <span class="pop-check"></span>
          </button>
          <button class="pop-opt th-opt" type="button" data-theme="graphite">
            <span style="display:flex;align-items:center;gap:8px"><span class="swatch" style="background:linear-gradient(135deg,#3b3e45,#cfd4da)"></span><span class="pop-opt-title">Graphite</span></span>
            <span class="pop-check"></span>
          </button>
        </div>
      </div>
    </header>

    <div class="quick-bar sans" aria-label="Kontrol cepat">
      <button id="modePopBtn" class="qb-btn" type="button" aria-haspopup="true" aria-expanded="false">
        <span id="modePopLbl">Stereo</span>
        <svg class="cp-chev" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
      </button>
      <button id="enginePopBtn" class="qb-btn" type="button" aria-haspopup="true" aria-expanded="false">
        <span id="enginePopLbl">PCM</span>
        <svg class="cp-chev" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
      </button>
      <button id="srcPopBtn" class="qb-btn" type="button" aria-haspopup="true" aria-expanded="false">
        <span id="srcPopLbl">Semua App</span>
        <svg class="cp-chev" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
      </button>

      <div id="modePopMenu" class="pop-menu pop-down" role="menu" aria-label="Mode suara">
        <div class="pop-head"><span>Mode Suara</span><span id="modeMeta" class="pop-badge locked">0/2 HP</span></div>
        <button class="pop-opt" type="button" data-mode="mono">
          <span class="pop-opt-txt">
            <span class="pop-opt-title">Mono</span>
            <span class="pop-opt-sub">Gabung L+R &middot; 1 kanal</span>
          </span>
          <span class="pop-check"></span>
        </button>
        <button class="pop-opt on" type="button" data-mode="stereo">
          <span class="pop-opt-txt">
            <span class="pop-opt-title">Stereo</span>
            <span class="pop-opt-sub">Kanan &amp; kiri normal</span>
          </span>
          <span class="pop-check"></span>
        </button>
        <button id="surrOpt" class="pop-opt dim" type="button" data-mode="surround">
          <span class="pop-opt-txt">
            <span class="pop-opt-title">
              <svg id="surrLockIco" class="lock-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
              <span>Surround</span>
            </span>
            <span class="pop-opt-sub">3D multi-HP (min. 2 device)</span>
          </span>
          <span class="pop-check"></span>
        </button>
        <div class="pop-sep"></div>
        <button id="openSurrBtn" class="pop-surr-btn" type="button">
          <div class="mini-quad" id="miniQuad">
            <span class="mq-dot"></span><span class="mq-dot"></span>
            <span class="mq-dot"></span><span class="mq-dot"></span>
          </div>
          <div class="nav-meta">
            <div class="nav-title" style="font-size:11px">Atur Ruang 3D</div>
            <div id="surrCardSub" class="nav-sub" style="font-size:10px">Terkunci &middot; 0/2 HP</div>
          </div>
          <span class="chev-plain">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>
          </span>
        </button>
      </div>

      <div id="enginePopMenu" class="pop-menu pop-down pop-engine" role="menu" aria-label="Mesin audio">
        <div class="pop-head"><span>Mesin Audio</span><span id="enginePopRate" class="pop-badge">PCM</span></div>
        <button class="pop-opt on" type="button" data-engine="sync">
          <span class="pop-opt-txt">
            <span class="pop-opt-title">PCM</span>
            <span class="pop-opt-sub">PCM mentah &middot; Paling jernih &amp; 3D</span>
          </span>
          <span class="pop-check"></span>
        </button>
        <button class="pop-opt" type="button" data-engine="native">
          <span class="pop-opt-txt">
            <span class="pop-opt-title">Stream</span>
            <span class="pop-opt-sub">FLAC / ALAC / AAC &middot; Hemat baterai</span>
          </span>
          <span class="pop-check"></span>
        </button>
        <button class="pop-opt" type="button" data-engine="webrtc">
          <span class="pop-opt-txt">
            <span class="pop-opt-title">WebRTC</span>
            <span class="pop-opt-sub">Opus UDP &middot; Delay tercepat (30&ndash;70 ms)</span>
          </span>
          <span class="pop-check"></span>
        </button>
      </div>

      <div id="srcPopMenu" class="pop-menu pop-down pop-right pop-src" role="menu" aria-label="Fokus aplikasi">
        <div class="pop-head"><span>Fokus Aplikasi</span><span id="srcPopRate" class="pop-badge">48.0 kHz</span></div>
        <div id="srcPopList"></div>
      </div>
    </div>

    <section class="hero-stage" aria-label="Spektrum dan tombol daya">
      <div class="dial-wrap">
        <canvas id="spec" width="320" height="320"></canvas>
        <button id="playBtn" class="wood-btn" aria-label="Play / Stop">
          <img id="mainLogo" src="/logo.png" alt="Resonix" draggable="false">
        </button>
      </div>

      <div class="vol-col sans">
        <span id="volVal" class="vol-pct">100%</span>
        <div id="volRail" class="vol-rail" role="slider" aria-label="Level" aria-valuemin="0" aria-valuemax="150" aria-valuenow="100" tabindex="0">
          <div id="volFill" class="vol-fill"></div>
          <div class="vol-unity"></div>
          <div id="volHandle" class="vol-handle"></div>
        </div>
        <button id="muteBtn" class="mute-btn" aria-label="Mute">
          <svg id="muteIcon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>
        </button>
      </div>
    </section>

    <div class="ctrl-box sans">
      <div class="ctrl-top">
        <span class="ctrl-label">Buffer</span>
        <span class="ctrl-read"><span id="delayMs">140</span> ms<span id="delayTier" class="acc">&middot; Seimbang</span><span id="liveBuf" class="live-buf"></span></span>
      </div>
      <input id="delaySlider" class="hifi" type="range" min="20" max="240" step="5" value="140">
      <div class="scale">
        <span>Super Ultra</span>
        <span>Seimbang</span>
        <span>Super Stabil</span>
      </div>

      <div class="glass-block">
        <div class="glass-head">
          <span class="glass-title">Kualitas</span>
          <span id="qSpec" class="glass-spec">48.0 kHz &middot; PCM 16-bit</span>
        </div>
        <div id="qSeg" class="glass-seg cols-4" style="--seg-count:4" role="radiogroup" aria-label="Kualitas audio">
          <div class="glass-thumb"></div>
          <span class="glass-opt" data-q="low">Low</span>
          <span class="glass-opt" data-q="std">Std</span>
          <span class="glass-opt on" data-q="cd">CD</span>
          <span class="glass-opt locked" data-q="hires">Hi-Res</span>
        </div>
      </div>
    </div>

    <!-- Taller 8-Band Hold-Slide Equalizer Card (Arrow opens #eq Presets Page) -->
    <div class="ctrl-box sans">
      <div class="eq-head">
        <span class="ctrl-label" style="font-size:11px">Equalizer</span>
        <div class="eq-actions">
          <button id="openEqBtn" class="chev-btn" type="button" aria-label="Preset Equalizer">
            <span id="activePresetLbl">Flat</span>
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>
          </button>
          <button id="eqReset" class="eq-reset" type="button">Reset</button>
        </div>
      </div>
      <div class="eq-wrap">
        <div id="eqInnerHome" class="eq-inner">
          <svg id="eqCurveHome" class="eq-curve" viewBox="0 0 384 152" preserveAspectRatio="none"></svg>
        </div>
      </div>
    </div>

    <footer class="foot sans">
      <div class="foot-row"><span>Asal</span><span id="srcAppInfo">Semua Aplikasi</span></div>
      <div class="foot-row"><span>Sumber Asli</span><span id="srcCodecInfo">Menunggu audio...</span></div>
      <div class="foot-row"><span>Output PC</span><span id="devName">Menunggu koneksi</span></div>
      <div class="foot-row"><span>Kirim ke HP</span><span id="fmtInfo">PCM &middot; 48.0 kHz &middot; 16-bit</span></div>
      <div class="foot-row"><span>Jalur</span><span id="connInfo">Wi-Fi / LAN</span></div>
      <div class="foot-row"><span>Versi</span><span>Resonix v6.0</span></div>
    </footer>
  </section>

  <!-- ===================== VIEW 2: EQ & PRESETS (#eq) ===================== -->
  <section id="viewEq" class="view sans">
    <div class="sub-head">
      <button class="back-btn" data-nav="home" type="button" aria-label="Kembali">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
      </button>
      <div class="sub-title">Equalizer &amp; Preset</div>
      <button id="eqResetPage" class="eq-reset" type="button">Reset</button>
    </div>

    <div class="ctrl-box">
      <div class="eq-wrap tall">
        <div id="eqInnerPage" class="eq-inner">
          <svg id="eqCurvePage" class="eq-curve" viewBox="0 0 384 176" preserveAspectRatio="none"></svg>
        </div>
      </div>
    </div>

    <div class="ctrl-box">
      <div class="preset-sec-title"><span>Preset Bawaan</span><span id="eqPagePresetLbl" style="color:var(--bronze)">Flat</span></div>
      <div id="builtinPresets" class="preset-grid"></div>

      <div class="preset-sec-title" style="margin-top:8px"><span>Simpan Preset</span></div>
      <div class="save-row">
        <input id="presetNameInp" class="save-inp" type="text" maxlength="20" placeholder="Nama preset (mis. Film Malam)">
        <button id="savePresetBtn" class="save-btn" type="button">Simpan</button>
      </div>
      <div id="customPresets" class="custom-list"></div>
    </div>
  </section>

  <!-- ===================== VIEW 3: 3D SURROUND ROOM (#surround) ===================== -->
  <section id="viewSurr" class="view sans">
    <div class="sub-head">
      <button class="back-btn" data-nav="home" type="button" aria-label="Kembali">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
      </button>
      <div class="sub-title">Ruang 3D Surround</div>
      <div id="surrTopBadge" class="status-pill"><span id="surrTopDot" class="dot wait"></span><span id="surrTopTxt">0/2</span></div>
    </div>

    <div class="room-stage">
      <canvas id="room3d" width="704" height="584"></canvas>
      <div id="roomLockOv" class="room-lock-ov">
        <div class="lock-badge">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
          <span id="lockBadgeTxt">Butuh 2 Device (0/2)</span>
        </div>
        <div class="lock-slots" id="lockSlots">
          <span class="slot-pill">L</span><span class="slot-pill">R</span>
          <span class="slot-pill">RL</span><span class="slot-pill">RR</span>
        </div>
      </div>
    </div>

    <div class="room-actions">
      <button id="autoPosBtn" class="act-btn" type="button">Auto Posisi</button>
      <button id="sweepBtn" class="act-btn" type="button">Sweep 360&deg;</button>
      <button id="resetCamBtn" class="act-btn" type="button">Reset Sudut</button>
    </div>

    <div class="ctrl-box">
      <div class="ctrl-top">
        <span class="ctrl-label" id="selDevLbl">Tinggi Speaker</span>
        <span class="ctrl-read" id="elevVal">Sejajar</span>
      </div>
      <input id="elevSlider" class="hifi" type="range" min="0" max="100" step="2" value="50">
      <div class="scale"><span>Bawah</span><span>Sejajar Telinga</span><span>Atas</span></div>

      <div style="margin-top:10px;padding-top:9px;border-top:1px solid var(--line)">
        <div class="ctrl-top">
          <span class="ctrl-label">Gain Belakang</span>
          <span class="ctrl-read" id="rearGainVal">115%</span>
        </div>
        <input id="rearGainSlider" class="hifi" type="range" min="50" max="180" step="5" value="115">
      </div>
    </div>

    <div class="ctrl-box">
      <div class="preset-sec-title"><span>Perangkat Terhubung</span><span id="surrSrcTag" style="color:var(--live)">Quad 4ch</span></div>
      <div id="devRoster" class="dev-roster"></div>
    </div>
  </section>

</main>

<audio id="nativeOut" playsinline webkit-playsinline preload="none" style="position:fixed;width:1px;height:1px;opacity:0.001;pointer-events:none;left:-9999px;top:0"></audio>
<audio id="rtcSink" playsinline webkit-playsinline muted style="position:fixed;width:1px;height:1px;opacity:0.001;pointer-events:none;left:-9999px;top:0"></audio>
<audio id="keepAlive" src="/keepalive.wav" playsinline webkit-playsinline loop preload="auto" style="position:fixed;width:1px;height:1px;opacity:0.001;pointer-events:none;left:-9999px;top:0"></audio>

<script>
(() => {
  const SERVER_HAS_FFMPEG = __HAS_FFMPEG__;
  const SERVER_HAS_WEBRTC = __HAS_WEBRTC__;
  const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent) ||
                (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

  const EQ_BANDS = [
    { freq: 60,    label: '60',   type: 'lowshelf',  q: 0.9 },
    { freq: 170,   label: '170',  type: 'peaking',   q: 1.2 },
    { freq: 350,   label: '350',  type: 'peaking',   q: 1.2 },
    { freq: 700,   label: '700',  type: 'peaking',   q: 1.2 },
    { freq: 1400,  label: '1.4k', type: 'peaking',   q: 1.2 },
    { freq: 3000,  label: '3k',   type: 'peaking',   q: 1.3 },
    { freq: 6000,  label: '6k',   type: 'peaking',   q: 1.3 },
    { freq: 12000, label: '12k',  type: 'highshelf', q: 0.9 },
  ];

  const BUILTIN_PRESETS = [
    { name: 'Flat',     vals: [0, 0, 0, 0, 0, 0, 0, 0] },
    { name: 'Bass',     vals: [6.5, 5, 2, 0, 0, 0.5, 1.5, 2] },
    { name: 'Warm',     vals: [3.5, 3, 1.5, 0.5, -0.5, -1.5, -2.5, -3] },
    { name: 'Vocal',    vals: [-2, -1, 0, 2.5, 4.5, 3.5, 1, -0.5] },
    { name: 'Cinema',   vals: [5.5, 3.5, 0.5, -0.5, 1.5, 2.5, 3, 3.5] },
    { name: 'Game FPS', vals: [-2, -1, 1, 2.5, 4, 5, 4.5, 2] },
    { name: 'Bright',   vals: [-1, -0.5, 0, 1, 2, 3.5, 5, 6] },
    { name: 'Night',    vals: [-4, -2, 0, 2, 3, 1.5, -1, -3] },
  ];

  const QUALITY_OPTS = ['low', 'std', 'cd', 'hires'];
  const MODE_OPTS = ['mono', 'stereo', 'surround'];
  const ENGINE_OPTS = ['webrtc', 'native', 'sync'];
  const LEGACY_Q = { sd: 'std', hd: 'hires' };
  const QUALITY_INFO = {
    low:   { name: 'Low',    div: 3, bits: '16-bit',       bitNum: 16 },
    std:   { name: 'Std',    div: 2, bits: '16-bit',       bitNum: 16 },
    cd:    { name: 'CD',     div: 1, bits: '16-bit',       bitNum: 16 },
    hires: { name: 'Hi-Res', div: 1, bits: '32-bit float', bitNum: 32 },
  };

  function delayTierName(ms) {
    if (ms <= 45)  return 'Super Ultra';
    if (ms <= 85)  return 'Cepat';
    if (ms <= 140) return 'Seimbang';
    if (ms <= 190) return 'Stabil';
    return 'Super Stabil';
  }
  function vibe(ms) { try { if (navigator.vibrate) navigator.vibrate(ms); } catch (_) {} }
  function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }

  const root = document.documentElement;
  const woodBg = document.getElementById('woodBg');
  const playBtn = document.getElementById('playBtn');
  const dot = document.getElementById('dot');
  const statusText = document.getElementById('statusText');
  const devName = document.getElementById('devName');
  const fmtInfo = document.getElementById('fmtInfo');
  const qSpec = document.getElementById('qSpec');
  const srcAppInfo = document.getElementById('srcAppInfo');
  const srcCodecInfo = document.getElementById('srcCodecInfo');
  const connInfo = document.getElementById('connInfo');
  const modePopBtn = document.getElementById('modePopBtn');
  const modePopMenu = document.getElementById('modePopMenu');
  const modePopLbl = document.getElementById('modePopLbl');
  const themePopBtn = document.getElementById('themePopBtn');
  const themePopMenu = document.getElementById('themePopMenu');
  const themePopCur = document.getElementById('themePopCur');
  const enginePopBtn = document.getElementById('enginePopBtn');
  const enginePopMenu = document.getElementById('enginePopMenu');
  const enginePopLbl = document.getElementById('enginePopLbl');
  const enginePopRate = document.getElementById('enginePopRate');
  const srcPopBtn = document.getElementById('srcPopBtn');
  const srcPopMenu = document.getElementById('srcPopMenu');
  const srcPopLbl = document.getElementById('srcPopLbl');
  const srcPopRate = document.getElementById('srcPopRate');
  const srcPopList = document.getElementById('srcPopList');
  const modeMeta = document.getElementById('modeMeta');
  const surrOpt = document.getElementById('surrOpt');
  const surrLockIco = document.getElementById('surrLockIco');
  const delaySlider = document.getElementById('delaySlider');
  const delayMsEl = document.getElementById('delayMs');
  const delayTierEl = document.getElementById('delayTier');
  const liveBufEl = document.getElementById('liveBuf');
  const volRail = document.getElementById('volRail');
  const volFill = document.getElementById('volFill');
  const volHandle = document.getElementById('volHandle');
  const volVal = document.getElementById('volVal');
  const muteBtn = document.getElementById('muteBtn');
  const muteIcon = document.getElementById('muteIcon');
  const canvas = document.getElementById('spec');
  const ctx2d = canvas.getContext('2d');
  const nativeOut = document.getElementById('nativeOut');
  const rtcSink = document.getElementById('rtcSink');
  const keepAlive = document.getElementById('keepAlive');

  const viewHome = document.getElementById('viewHome');
  const viewEq = document.getElementById('viewEq');
  const viewSurr = document.getElementById('viewSurr');
  const openSurrBtn = document.getElementById('openSurrBtn');
  const miniQuad = document.getElementById('miniQuad');
  const surrCardSub = document.getElementById('surrCardSub');
  const openEqBtn = document.getElementById('openEqBtn');
  const activePresetLbl = document.getElementById('activePresetLbl');
  const eqPagePresetLbl = document.getElementById('eqPagePresetLbl');
  const builtinPresetsEl = document.getElementById('builtinPresets');
  const customPresetsEl = document.getElementById('customPresets');
  const presetNameInp = document.getElementById('presetNameInp');
  const savePresetBtn = document.getElementById('savePresetBtn');

  const roomCanvas = document.getElementById('room3d');
  const rctx = roomCanvas.getContext('2d');
  const roomLockOv = document.getElementById('roomLockOv');
  const lockBadgeTxt = document.getElementById('lockBadgeTxt');
  const lockSlots = document.getElementById('lockSlots');
  const surrTopDot = document.getElementById('surrTopDot');
  const surrTopTxt = document.getElementById('surrTopTxt');
  const surrSrcTag = document.getElementById('surrSrcTag');
  const autoPosBtn = document.getElementById('autoPosBtn');
  const sweepBtn = document.getElementById('sweepBtn');
  const resetCamBtn = document.getElementById('resetCamBtn');
  const elevSlider = document.getElementById('elevSlider');
  const elevVal = document.getElementById('elevVal');
  const selDevLbl = document.getElementById('selDevLbl');
  const rearGainSlider = document.getElementById('rearGainSlider');
  const rearGainVal = document.getElementById('rearGainVal');
  const devRoster = document.getElementById('devRoster');

  let running = false;
  let muted = false;
  let volumePct = 100;
  let lastVolume = 100;
  let engine = 'sync';
  let focusPid = 0;
  let sourceApps = [];
  let activeSource = { name: 'Semua Aplikasi', title: '', codec: 'Menunggu audio...', short: 'Standby', tier: 'lossy', focused: false };
  let rtcPc = null;
  let rtcSourceNode = null;
  let rtcAudioViaWebAudio = false;
  let rtcWebAudioVerified = false;
  let rtcWatchdog = null;
  let rtcSilentSince = 0;
  let nativeSourceNode = null;
  let remoteSpec = new Uint8Array(32);
  let remoteSpecAt = 0;
  let remoteSpecPeak = 0;
  let rtcPrevBytes = 0;
  let rtcPrevStatsTs = 0;
  let rtcPrevJbDelay = 0;
  let rtcPrevJbCount = 0;
  let nativeLiveBps = 0;
  let nativeFallbackUsed = false;
  let switchingEngine = false;
  let userStopping = false;
  let lastVisChangeAt = 0;
  let bgWatchdogTimer = null;
  let quality = 'cd';
  let roomMode = 'stereo';
  let myClientId = 0;
  let roomDevices = [];
  let roomRearGain = 1.15;
  let roomSourceChannels = 2;
  let selectedDevId = 0;
  let bufferMs = Number(delaySlider.value) || 140;
  let targetDelay = bufferMs / 1000;
  let eqGains = new Array(EQ_BANDS.length).fill(0);
  let activePreset = 'Flat';
  let customPresets = [];
  let currentDevice = 'Laptop Audio';
  let sampleRate = 48000;

  let ws = null;
  let reconnectTimer = null;
  let wakeLock = null;
  let rafId = 0;
  let roomRafId = 0;
  let statsTimer = null;
  let syncTimer = null;
  let rxBytesWin = 0;
  let rxWinStart = 0;
  let rxRateText = '';
  let lastLiveBufTxt = '';
  let activeView = 'home';

  // NTP-style clock sync state (minimum-RTT filter)
  let syncSamples = [];
  let clockOffsetMs = 0;
  let clockSynced = false;
  let lastRttMs = 0;
  let lastDriftMs = 0;
  let adaptiveJitterMs = 0;
  let lateStreak = 0;
  let cleanStreak = 0;
  let chimePulseUntil = {};

  // Web Audio graph (Android-Safe Mastering Loudness + Dynamic Bypass + Post-Limiter 3D Distance)
  let audioCtx = null;
  let inputBus = null;
  let subGuard = null;
  let spatialShelf = null;
  let airLpf = null;
  let eqNodes = [];
  let softClip = null;
  let limiter = null;
  let spatialGain = null;
  let gainNode = null;
  let analyser = null;
  let freqData = null;
  let timeData = null;
  let dialGrad = null;
  let lastDialDraw = 0;
  let lastRoomDraw = 0;
  let eqActiveInGraph = null;
  let surrActiveInGraph = null;

  let nextTime = 0;
  let activeSources = [];

  const BARS = 64;
  const smoothBars = new Float32Array(BARS);
  const BAR_COS = new Float32Array(BARS);
  const BAR_SIN = new Float32Array(BARS);
  for (let i = 0; i < BARS; i++) {
    const a = (i / BARS) * Math.PI * 2 - Math.PI / 2;
    BAR_COS[i] = Math.cos(a);
    BAR_SIN[i] = Math.sin(a);
  }

  function getCssVar(name) { return getComputedStyle(root).getPropertyValue(name).trim(); }
  function nowPerf() { return (window.performance && performance.now) ? performance.now() : Date.now(); }

  // ---- Multi-view hash router ----
  function closePopMenus() {
    [[modePopMenu, modePopBtn], [themePopMenu, themePopBtn], [enginePopMenu, enginePopBtn], [srcPopMenu, srcPopBtn]].forEach(([menu, btn]) => {
      if (menu) { menu.classList.remove('open'); const host = menu.closest('.quick-bar, .head-right'); if (host) host.classList.remove('has-open'); }
      if (btn) { btn.classList.remove('open'); btn.setAttribute('aria-expanded', 'false'); }
    });
  }
  function togglePopMenu(which) {
    const map = {
      mode:   [modePopMenu, modePopBtn],
      theme:  [themePopMenu, themePopBtn],
      engine: [enginePopMenu, enginePopBtn],
      src:    [srcPopMenu, srcPopBtn],
    };
    const pair = map[which];
    if (!pair || !pair[0] || !pair[1]) return;
    const [targetMenu, targetBtn] = pair;
    const willOpen = !targetMenu.classList.contains('open');
    closePopMenus();
    if (willOpen) {
      targetMenu.classList.add('open');
      const host = targetMenu.closest('.quick-bar, .head-right');
      if (host) host.classList.add('has-open');
      targetBtn.classList.add('open');
      targetBtn.setAttribute('aria-expanded', 'true');
      vibe(6);
    }
  }
  function showView(name) {
    closePopMenus();
    const v = (name === 'eq' || name === 'surround') ? name : 'home';
    activeView = v;
    viewHome.classList.toggle('active', v === 'home');
    viewEq.classList.toggle('active', v === 'eq');
    viewSurr.classList.toggle('active', v === 'surround');
    window.scrollTo({ top: 0, behavior: 'auto' });
    if (v === 'home') {
      if (qGlassCtrl) qGlassCtrl.sync(true);
      renderVolumeUI();
      cancelAnimationFrame(roomRafId);
      if (running && !document.hidden) { cancelAnimationFrame(rafId); rafId = requestAnimationFrame(drawDial); }
      else drawDial();
    } else if (v === 'surround') {
      cancelAnimationFrame(rafId);
      if (!document.hidden) startRoomLoop();
    } else {
      cancelAnimationFrame(rafId);
      cancelAnimationFrame(roomRafId);
    }
    syncAllEqUI();
  }
  function navTo(name) {
    const target = '#' + name;
    if (location.hash !== target) location.hash = target;
    else showView(name);
  }
  window.addEventListener('hashchange', () => {
    const h = (location.hash || '#home').replace('#', '');
    showView(h);
  });

  // ---- Soft Low-Res Tree Growth-Ring Background (zero CSS blur cost!) ----
  function drawWoodRings() {
    if (!woodBg) return;
    const vw = Math.max(320, window.innerWidth || 360);
    const vh = Math.max(480, window.innerHeight || 640);
    const scale = 0.35;
    const cw = Math.max(120, Math.round(vw * scale));
    const ch = Math.max(180, Math.round(vh * scale));
    if (woodBg.width !== cw || woodBg.height !== ch) { woodBg.width = cw; woodBg.height = ch; }
    const g = woodBg.getContext('2d');
    if (!g) return;
    g.save(); g.setTransform(scale, 0, 0, scale, 0, 0); g.clearRect(0, 0, vw, vh);
    const dark = getCssVar('--ring-dark') || '#0d0805';
    const light = getCssVar('--ring-light') || '#875a38';
    function whorl(cx, cy, maxR, count, seed, alphaScale) {
      g.strokeStyle = light; g.lineWidth = 1.1;
      for (let k = 0; k < 28; k++) {
        const ang = (k / 28) * Math.PI * 2 + seed * 0.3;
        g.globalAlpha = alphaScale * (0.06 + 0.04 * Math.sin(k * 1.9 + seed));
        g.beginPath(); g.moveTo(cx + Math.cos(ang) * 8, cy + Math.sin(ang) * 8);
        g.lineTo(cx + Math.cos(ang) * maxR, cy + Math.sin(ang) * maxR); g.stroke();
      }
      let rad = 9;
      for (let i = 0; i < count && rad < maxR; i++) {
        rad += 10 + 7.5 * (0.5 + 0.5 * Math.sin(i * 0.72 + seed)) + i * 0.36;
        g.beginPath();
        for (let s = 0; s <= 64; s++) {
          const th = (s / 64) * Math.PI * 2;
          const warp = 1 + 0.055 * Math.sin(2 * th + seed + i * 0.03) + 0.034 * Math.cos(3 * th - seed * 0.7 + i * 0.04) + 0.018 * Math.sin(5 * th + i * 0.06) + 0.01 * Math.cos(7 * th - i * 0.05);
          const rr = rad * warp;
          const x = cx + Math.cos(th) * rr * 1.06, y = cy + Math.sin(th) * rr * 0.96;
          if (s === 0) g.moveTo(x, y); else g.lineTo(x, y);
        }
        g.closePath();
        const isDark = (i % 2 === 0);
        g.strokeStyle = isDark ? dark : light;
        g.lineWidth = (isDark ? (2.2 + (i % 3) * 0.65) : (1.1 + (i % 2) * 0.55)) * 1.35;
        g.globalAlpha = alphaScale * (isDark ? 0.64 : 0.36); g.stroke();
      }
      g.fillStyle = dark; g.globalAlpha = alphaScale * 0.45;
      g.beginPath(); g.arc(cx, cy, 7.5, 0, Math.PI * 2); g.fill();
    }
    const diag = Math.hypot(vw, vh);
    whorl(vw * 0.42, vh * 0.27, diag * 0.88, 40, 0.4, 1.0);
    whorl(vw * 0.92, vh * 0.88, diag * 0.42, 20, 2.3, 0.62);
    g.restore();
  }

  function applyTheme(name) {
    const allowed = ['walnut', 'mahogany', 'marantz', 'graphite'];
    const labels = { walnut: 'Walnut', mahogany: 'Mahogany', marantz: 'Marantz', graphite: 'Graphite' };
    const th = allowed.includes(name) ? name : 'walnut';
    root.setAttribute('data-theme', th);
    document.querySelectorAll('.th-opt').forEach(b => b.classList.toggle('on', b.dataset.theme === th));
    if (themePopCur) themePopCur.textContent = labels[th] || 'Walnut';
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', th === 'marantz' ? '#d9cfc0' : th === 'mahogany' ? '#1c100e' : th === 'graphite' ? '#17181b' : '#17110d');
    try { localStorage.setItem('resonix_theme', th); } catch (_) {}
    drawWoodRings(); dialGrad = null; drawDial(); updateEqCurves();
  }

  function setStatus(mode, text) {
    dot.className = 'dot ' + (mode === 'live' ? 'live' : mode === 'wait' ? 'wait' : '');
    statusText.textContent = text;
  }

  function formatBps(bps) {
    const n = Number(bps) || 0;
    if (n <= 0) return '';
    return n >= 1000000 ? (n / 1000000).toFixed(2) + ' Mbps' : Math.round(n / 1000) + ' kbps';
  }

  function nativeStreamUrl(fallbackAac) {
    if (isIOS) {
      if (fallbackAac || quality !== 'hires') return quality === 'low' ? '/stream_low.aac?boost=1' : '/stream.aac?boost=1';
      return '/hls/alac/live.m3u8';
    }
    if (fallbackAac) return quality === 'low' ? '/stream_low.aac' : '/stream.aac';
    if (quality === 'hires') return '/stream.flac';
    if (quality === 'cd') return '/stream16.flac';
    if (quality === 'std') return '/stream.aac';
    return '/stream_low.aac';
  }

  function nativeFormatText() {
    if (isIOS) {
      if (quality === 'hires' && !nativeFallbackUsed) return 'ALAC 24-bit';
      return quality === 'low' ? 'AAC 192k' : 'AAC 320k';
    }
    if (nativeFallbackUsed) return quality === 'low' ? 'AAC 192k' : 'AAC 320k';
    if (quality === 'hires') return 'FLAC 24-bit';
    if (quality === 'cd') return 'FLAC 16-bit';
    if (quality === 'std') return 'AAC 320k';
    return 'AAC 192k';
  }

  function getExternalStreamPath() {
    if (!SERVER_HAS_FFMPEG) return '/stream.wav';
    if (isIOS) return '/hls/alac/live.m3u8';
    return '/stream.flac';
  }

  function updateEngineUI() {
    const engNames = { webrtc: 'WebRTC', native: 'Stream', sync: 'PCM' };
    if (enginePopLbl) enginePopLbl.textContent = engNames[engine] || 'PCM';
    document.querySelectorAll('[data-engine]').forEach(el => el.classList.toggle('on', el.dataset.engine === engine));
  }

  function getQualityPolicy() {
    const tier = (activeSource && activeSource.tier) ? activeSource.tier : 'lossy';
    if (engine === 'webrtc') {
      return { allowed: { low: false, std: true, cd: false, hires: false }, fallback: 'std' };
    }
    if (engine === 'native') {
      if (isIOS) {
        const allowHr = (tier === 'hires');
        return { allowed: { low: true, std: true, cd: false, hires: allowHr }, fallback: allowHr ? 'hires' : 'std' };
      }
      const allowCd = (tier !== 'lossy');
      const allowHr = (tier === 'hires');
      return { allowed: { low: true, std: true, cd: allowCd, hires: allowHr }, fallback: allowHr ? 'hires' : (allowCd ? 'cd' : 'std') };
    }
    const allowHr = (tier === 'hires');
    return { allowed: { low: true, std: true, cd: true, hires: allowHr }, fallback: allowHr ? 'hires' : 'cd' };
  }

  function isQualityAllowed(q) {
    const p = getQualityPolicy();
    return !!p.allowed[q];
  }

  function enforceQualityPolicy() {
    const p = getQualityPolicy();
    document.querySelectorAll('#qSeg [data-q]').forEach(el => {
      const ok = !!p.allowed[el.dataset.q];
      el.classList.toggle('locked', !ok);
    });
    if (!p.allowed[quality]) {
      quality = p.fallback;
      nativeFallbackUsed = false;
      document.querySelectorAll('#qSeg [data-q]').forEach(el => el.classList.toggle('on', el.dataset.q === quality));
      if (qGlassCtrl) qGlassCtrl.sync(true);
      applyLimiterForQuality();
      sendTune();
      if (running && engine === 'native') {
        switchingEngine = true;
        startNativeStream(false);
        setTimeout(() => { switchingEngine = false; }, 120);
      }
    }
    updateFormatLabel();
  }

  function renderConnInfo() {
    if (!connInfo) return;
    const isUsb = (location.hostname === '127.0.0.1' || location.hostname === 'localhost');
    const base = isUsb ? 'Kabel USB (ADB)' : 'Wi-Fi / LAN';
    const cnt = roomDevices.length;
    connInfo.textContent = cnt > 0 ? (base + ' · ' + cnt + ' HP') : base;
  }

  function renderSourcesUI() {
    const srKhz = (sampleRate / 1000).toFixed(1) + ' kHz';
    if (srcPopRate) srcPopRate.textContent = srKhz;
    const focusedApp = focusPid > 0 ? sourceApps.find(a => a.pid === focusPid) : null;
    if (srcPopLbl) {
      srcPopLbl.textContent = focusedApp ? focusedApp.proc : 'Semua App';
    }
    if (srcAppInfo) {
      const nm = (activeSource && activeSource.name) ? activeSource.name : 'Semua Aplikasi';
      const ttl = (activeSource && activeSource.title) ? (' · ' + activeSource.title) : '';
      srcAppInfo.textContent = nm + ttl;
    }
    if (srcCodecInfo) {
      const tier = (activeSource && activeSource.tier) ? activeSource.tier : 'lossy';
      srcCodecInfo.textContent = (activeSource && activeSource.codec) ? activeSource.codec : 'Menunggu audio...';
      srcCodecInfo.className = tier === 'hires' ? 'honest-hires' : (tier === 'cd_lossless' ? 'honest-cd' : 'honest-lossy');
    }
    if (srcPopList) {
      srcPopList.innerHTML = '';
      const allBtn = document.createElement('button');
      allBtn.type = 'button';
      allBtn.className = 'pop-opt' + (focusPid === 0 ? ' on' : '');
      allBtn.innerHTML =
        '<span class="pop-opt-txt"><span class="pop-opt-title">Semua Aplikasi</span>' +
        '<span class="pop-opt-sub">Campur seluruh suara laptop</span></span>' +
        '<span class="pop-check"></span>';
      allBtn.addEventListener('click', () => {
        focusPid = 0;
        wsSend({ type: 'set_focus', pid: 0 });
        closePopMenus();
      });
      srcPopList.appendChild(allBtn);

      if (!sourceApps.length) {
        const empty = document.createElement('div');
        empty.className = 'empty-note';
        empty.style.padding = '8px 6px 2px';
        empty.textContent = 'Belum ada aplikasi bersuara terdeteksi.';
        srcPopList.appendChild(empty);
      } else {
        sourceApps.forEach(app => {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'pop-opt' + (focusPid === app.pid ? ' on' : '');
          const tagCls = app.tier === 'hires' ? 'hires' : (app.tier === 'cd_lossless' ? 'cd' : '');
          const subTxt = (app.title ? app.title + ' · ' : '') + (app.active ? 'Aktif' : 'Diam');
          b.innerHTML =
            '<span class="pop-opt-txt"><span class="pop-opt-title">' + escapeHtml(app.proc) + '</span>' +
            '<span class="pop-opt-sub">' + escapeHtml(subTxt) + '</span></span>' +
            '<span class="pop-tag ' + tagCls + '">' + escapeHtml(app.short || 'Lossy') + '</span>';
          b.addEventListener('click', () => {
            focusPid = app.pid;
            wsSend({ type: 'set_focus', pid: app.pid });
            closePopMenus();
          });
          srcPopList.appendChild(b);
        });
      }
    }
    enforceQualityPolicy();
    renderConnInfo();
  }

  function updateFormatLabel() {
    const info = QUALITY_INFO[quality] || QUALITY_INFO.hires;
    const effRate = sampleRate / info.div;
    const effKhz = (effRate / 1000).toFixed(1);
    if (engine === 'webrtc') {
      const rate = (running && rxRateText) ? rxRateText : '510 kbps';
      qSpec.textContent = '48.0 kHz · Opus · ' + rate;
      fmtInfo.textContent = 'WebRTC · 48.0 kHz · Opus · ' + rate;
      if (enginePopRate) enginePopRate.textContent = rate + ' · UDP';
      updateEngineUI();
      return;
    }
    if (engine === 'native') {
      const nf = nativeFormatText();
      const rate = (running && rxRateText) ? (' · ' + rxRateText) : '';
      qSpec.textContent = effKhz + ' kHz · ' + nf + rate;
      fmtInfo.textContent = 'Stream · ' + effKhz + ' kHz · ' + nf + rate;
      if (enginePopRate) enginePopRate.textContent = (running && rxRateText) ? rxRateText : nf;
      updateEngineUI();
      return;
    }
    const chCount = (roomMode === 'surround' && roomDevices.length >= 2) ? 1 : 2;
    const nomBps = effRate * chCount * info.bitNum;
    const nomStr = formatBps(nomBps);
    const rateStr = (running && rxRateText) ? rxRateText : nomStr;
    const spec = effKhz + ' kHz · PCM ' + info.bits + ' · ' + rateStr;
    qSpec.textContent = spec;
    fmtInfo.textContent = 'PCM · ' + effKhz + ' kHz · ' + info.bitNum + '-bit · ' + rateStr + (roomMode === 'surround' ? ' · 3D' : '');
    if (enginePopRate) enginePopRate.textContent = rateStr;
    updateEngineUI();
  }

  function wsSend(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      try { ws.send(JSON.stringify(obj)); } catch (_) {}
    }
  }
  function sendTune() { wsSend({ type: 'tune', bufferMs: bufferMs, quality: quality, engine: engine }); }

  function applyWebRtcPlayoutTarget() {
    if (!rtcPc || typeof rtcPc.getReceivers !== 'function') return;
    const ms = clamp(bufferMs, 20, 240);
    rtcPc.getReceivers().forEach(r => {
      try { if ('jitterBufferTarget' in r) r.jitterBufferTarget = ms; } catch (_) {}
      try { if ('playoutDelayHint' in r) r.playoutDelayHint = ms / 1000; } catch (_) {}
    });
  }

  function applyDelay(ms) {
    const v = clamp(Math.round(Number(ms)), 20, 240);
    bufferMs = v; targetDelay = v / 1000;
    delayMsEl.textContent = String(v);
    delayTierEl.textContent = ' · ' + delayTierName(v);
    try { localStorage.setItem('resonix_delay_v30', String(v)); } catch (_) {}
    if (engine === 'webrtc') {
      applyWebRtcPlayoutTarget();
    } else if (audioCtx && running && engine === 'sync' && roomMode !== 'surround') {
      const now = audioCtx.currentTime;
      const maxEnd = now + targetDelay + 0.06;
      const kept = [];
      for (let i = 0; i < activeSources.length; i++) {
        const entry = activeSources[i];
        if (entry.end <= now) continue;
        if (entry.start > maxEnd) { try { entry.node.stop(); } catch (_) {} }
        else kept.push(entry);
      }
      activeSources = kept;
      if (nextTime > maxEnd || nextTime < now + 0.006) nextTime = now + targetDelay;
    }
    sendTune();
  }

  function makeSoftClipCurve(drive, ceiling) {
    const n = 512;
    const curve = new Float32Array(n);
    const norm = Math.tanh(drive);
    for (let i = 0; i < n; i++) {
      const x = (i * 2) / (n - 1) - 1;
      curve[i] = (Math.tanh(x * drive) / norm) * ceiling;
    }
    return curve;
  }

  function volumeGainForPct(pct) {
    const p = clamp(Number(pct), 0, 150);
    if (p <= 0) return 0;
    // 0..100% -> 0..1.55 (+3.8 dB), 100..150% -> 1.55..4.40 (+12.9 dB) into soft-limiter (zero crackle!)
    if (p <= 100) return (p / 100) * 1.55;
    return 1.55 + ((p - 100) / 50) * 2.85;
  }

  function applyLimiterForQuality() {
    if (!limiter || !audioCtx) return;
    const t = audioCtx.currentTime;
    limiter.threshold.setTargetAtTime(quality === 'hires' ? -1.0 : -1.2, t, 0.02);
    limiter.knee.setTargetAtTime(5, t, 0.02);
    limiter.ratio.setTargetAtTime(18, t, 0.02);
    if (softClip) softClip.curve = makeSoftClipCurve(quality === 'hires' ? 1.35 : 1.55, 0.97);
  }

  let qGlassCtrl = null;

  function applyEngine(eng) {
    let want = eng;
    if (want === 'webrtc' && !SERVER_HAS_WEBRTC) want = SERVER_HAS_FFMPEG ? 'native' : 'sync';
    if (want === 'native' && !SERVER_HAS_FFMPEG) want = 'sync';
    if (!ENGINE_OPTS.includes(want)) want = 'sync';
    if (want === engine) { updateEngineUI(); return; }
    engine = want;
    nativeFallbackUsed = false;
    rxRateText = '';
    nativeLiveBps = 0;
    try { localStorage.setItem('resonix_engine_v40', engine); } catch (_) {}
    if (engine !== 'sync' && roomMode === 'surround') {
      wsSend({ type: 'set_mode', mode: 'stereo' });
    }
    try { localStorage.setItem('resonix_engine_v50', engine); } catch (_) {}
    enforceQualityPolicy();
    sendTune();
    if (running) {
      switchingEngine = true;
      stopWebRtcStream();
      for (let i = 0; i < activeSources.length; i++) { try { activeSources[i].node.stop(); } catch (_) {} }
      activeSources = [];
      if (engine === 'native') { try { keepAlive.pause(); } catch (_) {} }
      cancelAnimationFrame(rafId);
      lastLiveBufTxt = ''; liveBufEl.textContent = '';
      if (engine === 'webrtc') {
        startWebRtcStream();
      } else if (engine === 'native') {
        startNativeStream(false);
      } else {
        setupAudio(true);
        nextTime = 0;
      }
      if (!document.hidden && activeView === 'home') { cancelAnimationFrame(rafId); rafId = requestAnimationFrame(drawDial); }
      else drawDial();
      setTimeout(() => { switchingEngine = false; }, 160);
    } else {
      drawDial();
    }
  }

  function applyQuality(q) {
    q = LEGACY_Q[q] || q;
    if (!QUALITY_INFO[q]) q = 'cd';
    if (!isQualityAllowed(q)) {
      const qSegEl = document.getElementById('qSeg');
      if (qSegEl) { qSegEl.classList.remove('shake'); void qSegEl.offsetWidth; qSegEl.classList.add('shake'); }
      vibe([16, 36, 16]);
      if (qGlassCtrl) qGlassCtrl.sync(true);
      enforceQualityPolicy();
      return;
    }
    quality = q;
    nativeFallbackUsed = false;
    document.querySelectorAll('[data-q]').forEach(el => el.classList.toggle('on', el.dataset.q === q));
    if (qGlassCtrl) qGlassCtrl.sync();
    applyLimiterForQuality();
    updateFormatLabel();
    try { localStorage.setItem('resonix_quality_v30', q); } catch (_) {}
    sendTune();
    if (running && engine === 'native') {
      switchingEngine = true;
      startNativeStream(false);
      setTimeout(() => { switchingEngine = false; }, 120);
    }
  }

  function roleForPos(x, z) {
    if (Math.abs(x) < 0.25 && z > 0.25) return 'FC';
    if (Math.abs(x) < 0.25 && z < -0.25) return 'BC';
    if (Math.abs(z) < 0.25 && x < -0.25) return 'SL';
    if (Math.abs(z) < 0.25 && x > 0.25) return 'SR';
    return (z >= 0 ? 'F' : 'R') + (x <= 0 ? 'L' : 'R');
  }

  function distGainFactor(x, z) {
    const d = Math.hypot(x || 0, z || 0);
    // Real post-limiter 16.5 dB spread: on-head=100%, L/R side=68%, Quad corner=27%, far corner=15%
    if (d <= 0.82) return clamp(1.00 - 0.39 * d, 0.68, 1.00);
    const t = Math.min(1.0, (d - 0.82) / 0.68);
    return clamp(0.68 * Math.pow(1.0 - t, 1.45), 0.15, 0.68);
  }

  function rewireAudioGraph() {
    if (!audioCtx || !subGuard || !gainNode || !spatialGain || !analyser) return;
    const needEq = eqGains.some(v => Math.abs(v) > 0.05);
    const needSurr = (roomMode === 'surround');
    if (needEq === eqActiveInGraph && needSurr === surrActiveInGraph) return;
    eqActiveInGraph = needEq;
    surrActiveInGraph = needSurr;
    try { subGuard.disconnect(); } catch (_) {}
    if (eqNodes.length) { try { eqNodes[eqNodes.length - 1].disconnect(); } catch (_) {} }
    try { spatialGain.disconnect(); } catch (_) {}
    if (airLpf) { try { airLpf.disconnect(); } catch (_) {} }
    if (spatialShelf) { try { spatialShelf.disconnect(); } catch (_) {} }
    if (needEq && eqNodes.length) {
      subGuard.connect(eqNodes[0]);
      eqNodes[eqNodes.length - 1].connect(gainNode);
    } else {
      subGuard.connect(gainNode);
    }
    if (needSurr && airLpf && spatialShelf) {
      spatialGain.connect(airLpf);
      airLpf.connect(spatialShelf);
      spatialShelf.connect(analyser);
    } else {
      spatialGain.connect(analyser);
    }
  }

  function updateSpatialShelf() {
    if (!audioCtx) return;
    rewireAudioGraph();
    const t = audioCtx.currentTime;
    const me = roomDevices.find(d => d.id === myClientId);
    let gainDb = 0;
    let lpfHz = 20000;
    let subHz = 68;
    let sGain = 1.0;
    if (roomMode === 'surround' && me) {
      const dist = Math.hypot(me.x || 0, me.z || 0);
      sGain = distGainFactor(me.x, me.z);
      lpfHz = clamp(19500 - dist * 10800, 4800, 19500);
      const rearCue = me.z < -0.15 ? (-3.5 * Math.min(1, -me.z)) : 0;
      const elevCue = (me.y - 0.5) * 6.5;
      gainDb = clamp(rearCue + elevCue, -5.5, 4.0);
      subHz = 92;
    }
    if (spatialGain) spatialGain.gain.setTargetAtTime(sGain, t, 0.025);
    if (spatialShelf) spatialShelf.gain.setTargetAtTime(gainDb, t, 0.04);
    if (airLpf) airLpf.frequency.setTargetAtTime(lpfHz, t, 0.04);
    if (subGuard) subGuard.frequency.setTargetAtTime(subHz, t, 0.04);
  }

  function renderRoomState() {
    const cnt = roomDevices.length;
    const unlocked = cnt >= 2;

    // Mode pop-up pill & lock indicator (minimum 2 devices)
    const modeNames = { mono: 'Mono', stereo: 'Stereo', surround: 'Surround' };
    if (modePopLbl) modePopLbl.textContent = modeNames[roomMode] || 'Stereo';
    surrOpt.classList.toggle('dim', !unlocked);
    surrLockIco.style.display = unlocked ? 'none' : 'inline-block';
    modeMeta.textContent = unlocked
      ? (roomMode === 'surround' ? ('Aktif · ' + cnt + ' HP') : ('Siap · ' + cnt + ' HP'))
      : (cnt + '/2 HP');
    modeMeta.classList.toggle('locked', !unlocked);
    document.querySelectorAll('[data-mode]').forEach(el => el.classList.toggle('on', el.dataset.mode === roomMode));

    // Atur Ruang 3D entry inside Mode pop-up
    openSurrBtn.classList.toggle('ready', unlocked && roomMode === 'surround');
    const mqDots = miniQuad.querySelectorAll('.mq-dot');
    mqDots.forEach((d, idx) => d.classList.toggle('on', idx < cnt));
    if (unlocked && roomMode === 'surround') {
      const me = roomDevices.find(d => d.id === myClientId);
      const myRole = me ? roleForPos(me.x, me.z) : (cnt + ' HP');
      const dPct = me ? Math.round(distGainFactor(me.x, me.z) * 100) : 100;
      surrCardSub.textContent = 'Aktif · ' + cnt + ' HP · ' + myRole + ' (' + dPct + '%)';
    } else if (unlocked) {
      surrCardSub.textContent = 'Siap (' + cnt + ' HP) · Pilih Surround';
    } else {
      surrCardSub.textContent = 'Terkunci · ' + cnt + '/2 HP';
    }

    // Footer connection & device count
    renderConnInfo();

    // #surround sub-page indicators
    surrTopTxt.textContent = cnt >= 2 ? (cnt + ' HP') : (cnt + '/2');
    surrTopDot.className = 'dot ' + (unlocked ? 'live' : 'wait');
    roomLockOv.classList.toggle('hidden', unlocked);
    lockBadgeTxt.textContent = 'Butuh 2 Device (' + cnt + '/2)';
    const lpills = lockSlots.querySelectorAll('.slot-pill');
    lpills.forEach((p, idx) => p.classList.toggle('on', idx < cnt));
    autoPosBtn.disabled = !unlocked;
    sweepBtn.disabled = !unlocked;
    surrSrcTag.textContent = roomSourceChannels >= 4 ? 'Native 4ch' : (cnt === 2 ? 'Discrete L/R' : 'Wide 2→4ch');

    rearGainSlider.value = String(Math.round(roomRearGain * 100));
    rearGainVal.textContent = Math.round(roomRearGain * 100) + '%';

    // Select valid device for elevation slider
    if (!roomDevices.find(d => d.id === selectedDevId)) {
      selectedDevId = (roomDevices.find(d => d.id === myClientId) || roomDevices[0] || {}).id || 0;
    }
    const selDev = roomDevices.find(d => d.id === selectedDevId);
    if (selDev) {
      const role = roleForPos(selDev.x, selDev.z);
      const dPct = Math.round(distGainFactor(selDev.x, selDev.z) * 100);
      selDevLbl.textContent = role + ' · ' + selDev.name + ' (' + dPct + '%)';
      const pct = Math.round(selDev.y * 100);
      elevSlider.value = String(pct);
      elevVal.textContent = pct < 38 ? 'Bawah' : (pct > 62 ? 'Atas' : 'Sejajar');
      elevSlider.disabled = !unlocked;
    } else {
      selDevLbl.textContent = 'Tinggi Speaker';
      elevVal.textContent = '-';
      elevSlider.disabled = true;
    }

    // Device Roster
    devRoster.innerHTML = '';
    const slotOrder = cnt <= 2 ? ['L', 'R'] : (cnt === 3 ? ['FL', 'FR', 'BC'] : ['FL', 'FR', 'RL', 'RR']);
    const totalRows = Math.max(2, Math.max(slotOrder.length, roomDevices.length));
    for (let i = 0; i < totalRows; i++) {
      const d = roomDevices[i];
      const row = document.createElement('div');
      if (!d) {
        row.className = 'dev-item empty';
        row.innerHTML = '<span class="dev-role">' + (slotOrder[i] || 'S') + '</span><div class="dev-info"><div class="dev-name">Menunggu device...</div><div class="dev-sync">Scan QR untuk bergabung</div></div>';
      } else {
        const isMe = d.id === myClientId;
        const role = roleForPos(d.x, d.z);
        const dPct = Math.round(distGainFactor(d.x, d.z) * 100);
        const syncTxt = (typeof d.rttMs === 'number' && d.rttMs > 0)
          ? (dPct + '% jarak · RTT ' + Math.round(d.rttMs) + ' ms · ' + (d.driftMs >= 0 ? '+' : '') + d.driftMs.toFixed(1) + ' ms')
          : (dPct + '% jarak · menyinkronkan...');
        row.className = 'dev-item' + (d.id === selectedDevId ? ' sel' : '') + (d.rttMs > 0 ? ' live-sync' : '');
        row.innerHTML =
          '<span class="dev-role">' + role + '</span>' +
          '<div class="dev-info"><div class="dev-name">' + escapeHtml(d.name) + (isMe ? ' · HP ini' : '') + '</div><div class="dev-sync">' + syncTxt + '</div></div>' +
          '<button class="ping-btn" type="button" data-ping="' + d.id + '">Test</button>';
        row.addEventListener('click', (ev) => {
          if (ev.target && ev.target.dataset && ev.target.dataset.ping) return;
          selectedDevId = d.id;
          renderRoomState();
        });
        row.querySelector('[data-ping]').addEventListener('click', (ev) => {
          ev.stopPropagation();
          wsSend({ type: 'chime', targetId: d.id });
          chimePulseUntil[d.id] = nowPerf() + 900;
        });
      }
      devRoster.appendChild(row);
    }

    updateSpatialShelf();
    updateFormatLabel();
  }

  function escapeHtml(s) {
    return String(s || '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function requestModeChange(mode) {
    if (!MODE_OPTS.includes(mode)) return;
    if (mode === 'surround' && roomDevices.length < 2) {
      if (modePopMenu) {
        modePopMenu.classList.remove('shake');
        void modePopMenu.offsetWidth;
        modePopMenu.classList.add('shake');
      }
      vibe([18, 40, 18]);
      modeMeta.textContent = 'Butuh 2 HP (' + roomDevices.length + '/2)';
      return;
    }
    if (mode === 'surround' && engine !== 'sync') {
      applyEngine('sync');
    }
    if (ws && ws.readyState === WebSocket.OPEN) {
      wsSend({ type: 'set_mode', mode: mode });
    } else {
      roomMode = mode;
      renderRoomState();
    }
    closePopMenus();
  }

  // ---- iOS Liquid Glass Hold-Pop-Slide Segmented Control ----
  function bindGlassSegment(segEl, values, getValue, onCommit, isAllowedFn) {
    const thumb = segEl.querySelector('.glass-thumb');
    const items = Array.from(segEl.querySelectorAll('.glass-opt'));
    const count = values.length;
    let holdTimer = null, pulseTimer = null, popped = false, activeInput = null;
    let startX = 0, startY = 0, lastX = 0, hoverIdx = Math.max(0, values.indexOf(getValue()));
    function allowedAt(idx) { return !isAllowedFn || !!isAllowedFn(values[idx]); }
    function metrics() { const innerW = Math.max(1, segEl.clientWidth - 6); const segW = innerW / count; return { innerW, segW, maxTx: Math.max(0, innerW - segW) }; }
    function applyThumb(tx, ty, scx, scy, sx, shinePct) {
      thumb.style.setProperty('--tx', tx.toFixed(1) + 'px');
      thumb.style.setProperty('--ty', ty.toFixed(1) + 'px');
      thumb.style.setProperty('--scx', String(scx));
      thumb.style.setProperty('--scy', String(scy));
      thumb.style.setProperty('--sx', String(sx));
      if (typeof shinePct === 'number') thumb.style.setProperty('--shine-x', shinePct.toFixed(1) + '%');
    }
    function clearHover() { items.forEach(el => el.classList.remove('hover')); }
    function sync(instant) {
      if (popped) return;
      const idx = Math.max(0, values.indexOf(getValue()));
      hoverIdx = idx;
      const { segW } = metrics();
      clearHover();
      if (instant) {
        thumb.style.transition = 'none';
        applyThumb(idx * segW, 0, 1, 1, 1, 50);
        void thumb.offsetWidth;
        thumb.style.transition = '';
      } else {
        applyThumb(idx * segW, 0, 1, 1, 1, 50);
      }
    }
    function movePopped(clientX) {
      const rect = segEl.getBoundingClientRect();
      const { innerW, segW, maxTx } = metrics();
      const relX = clientX - rect.left - 3;
      const tx = clamp(relX - segW / 2, 0, maxTx);
      const vel = Math.min(0.08, Math.abs(clientX - lastX) * 0.005);
      lastX = clientX;
      applyThumb(tx, -2, 1.13, 1.26, 1 + vel, clamp((relX / innerW) * 100, 10, 90));
      const newIdx = clamp(Math.floor(relX / segW), 0, count - 1);
      if (newIdx !== hoverIdx) { hoverIdx = newIdx; vibe(allowedAt(newIdx) ? 6 : 12); }
      items.forEach((el, i) => el.classList.toggle('hover', i === hoverIdx && allowedAt(i)));
    }
    function endInteraction(shouldCommit) {
      clearTimeout(holdTimer); holdTimer = null;
      if (!activeInput) return;
      const wasPopped = popped; popped = false; activeInput = null;
      thumb.classList.remove('dragging', 'popped');
      segEl.classList.remove('is-popped'); clearHover();
      if (wasPopped && shouldCommit) {
        if (!allowedAt(hoverIdx)) {
          segEl.classList.remove('shake'); void segEl.offsetWidth; segEl.classList.add('shake');
          vibe([16, 36, 16]);
          sync();
          return;
        }
        const chosen = values[hoverIdx];
        const { segW } = metrics();
        applyThumb(hoverIdx * segW, 0, 1, 1, 1, 50);
        if (chosen !== getValue()) onCommit(chosen);
      } else if (!wasPopped && shouldCommit) {
        const idx = Math.max(0, values.indexOf(getValue()));
        const { segW } = metrics();
        applyThumb(idx * segW, 0, 1.05, 1.08, 1, 50);
        clearTimeout(pulseTimer); pulseTimer = setTimeout(sync, 130);
      } else sync();
    }
    function begin(kind, cx, cy) {
      if (activeInput) return;
      activeInput = kind; startX = lastX = cx; startY = cy;
      hoverIdx = Math.max(0, values.indexOf(getValue()));
      clearTimeout(holdTimer);
      holdTimer = setTimeout(() => {
        popped = true; thumb.classList.add('popped', 'dragging');
        segEl.classList.add('is-popped'); vibe(10); movePopped(lastX);
      }, 135);
    }
    segEl.addEventListener('contextmenu', e => e.preventDefault());
    segEl.addEventListener('touchstart', e => { if (e.touches.length === 1) begin('touch', e.touches[0].clientX, e.touches[0].clientY); }, { passive: true });
    segEl.addEventListener('touchmove', e => {
      if (activeInput !== 'touch' || e.touches.length !== 1) return;
      const t = e.touches[0];
      if (!popped) { if (Math.abs(t.clientY - startY) > 8 || Math.abs(t.clientX - startX) > 10) endInteraction(false); return; }
      e.preventDefault(); movePopped(t.clientX);
    }, { passive: false });
    segEl.addEventListener('touchend', () => { if (activeInput === 'touch') endInteraction(true); });
    segEl.addEventListener('touchcancel', () => { if (activeInput === 'touch') endInteraction(false); });
    segEl.addEventListener('mousedown', e => { if (e.button === 0) begin('mouse', e.clientX, e.clientY); });
    window.addEventListener('mousemove', e => {
      if (activeInput !== 'mouse') return;
      if (!popped) { if (Math.abs(e.clientY - startY) > 10) endInteraction(false); else lastX = e.clientX; return; }
      movePopped(e.clientX);
    });
    window.addEventListener('mouseup', () => { if (activeInput === 'mouse') endInteraction(true); });
    window.addEventListener('blur', () => endInteraction(false));
    if (typeof ResizeObserver === 'function') {
      try { new ResizeObserver(() => sync(true)).observe(segEl); } catch (_) {}
    }
    sync(true);
    return { sync };
  }

  // ---- Right-Side Vertical Level Rail ----
  function renderVolumeUI() {
    const pct = clamp(volumePct, 0, 150);
    volVal.textContent = pct + '%';
    volFill.style.height = ((pct / 150) * 100).toFixed(2) + '%';
    const railH = volRail.clientHeight || 172;
    const handlePx = clamp((pct / 150) * (railH - 12) + 6, 8, railH - 12);
    volHandle.style.bottom = (handlePx - 2.5).toFixed(1) + 'px';
    volRail.classList.toggle('muted', muted || pct === 0);
    volRail.setAttribute('aria-valuenow', String(pct));
  }
  function syncOutputGains() {
    if (gainNode && audioCtx) {
      gainNode.gain.setTargetAtTime(muted ? 0 : volumeGainForPct(volumePct), audioCtx.currentTime, 0.012);
    }
    try {
      if (nativeSourceNode) {
        nativeOut.muted = false;
        nativeOut.volume = 1.0;
      } else {
        nativeOut.muted = muted;
        nativeOut.volume = muted ? 0 : clamp(volumePct / 100, 0, 1);
      }
    } catch (_) {}
    try {
      if (rtcAudioViaWebAudio) {
        rtcSink.muted = true;
        rtcSink.volume = 1.0;
      } else {
        rtcSink.muted = muted;
        rtcSink.volume = muted ? 0 : clamp(volumePct / 100, 0, 1);
      }
    } catch (_) {}
  }

  function setVolume(valPct) {
    const v = clamp(Math.round(Number(valPct)), 0, 150);
    volumePct = v;
    if (v > 0) { lastVolume = v; if (muted) { muted = false; muteBtn.classList.remove('muted'); } }
    renderVolumeUI(); updateMuteIcon();
    syncOutputGains();
  }
  function updateMuteIcon() {
    const off = muted || volumePct === 0;
    muteIcon.innerHTML = off
      ? '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/>'
      : '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>';
  }
  function toggleMute() {
    muted = !muted; muteBtn.classList.toggle('muted', muted);
    if (!muted && volumePct === 0) setVolume(lastVolume || 100);
    renderVolumeUI(); updateMuteIcon();
    syncOutputGains();
  }
  (() => {
    let input = null, armed = false, timer = null, startY = 0, startVol = 100;
    function begin(k, y) { if (input) return; input = k; armed = false; startY = y; startVol = volumePct; clearTimeout(timer); timer = setTimeout(() => { armed = true; volRail.classList.add('sliding'); }, 100); }
    function move(y) { if (!input) return; const dy = y - startY; if (!armed) { if (Math.abs(dy) > 4) { clearTimeout(timer); armed = true; volRail.classList.add('sliding'); } else return; } setVolume(startVol + (-dy / Math.max(80, volRail.clientHeight || 172)) * 150); }
    function end() { clearTimeout(timer); timer = null; input = null; armed = false; volRail.classList.remove('sliding'); }
    volRail.addEventListener('contextmenu', e => e.preventDefault());
    volRail.addEventListener('touchstart', e => { if (e.touches.length === 1) begin('touch', e.touches[0].clientY); }, { passive: true });
    volRail.addEventListener('touchmove', e => { if (input === 'touch' && e.touches.length === 1) { e.preventDefault(); move(e.touches[0].clientY); } }, { passive: false });
    volRail.addEventListener('touchend', end); volRail.addEventListener('touchcancel', end);
    volRail.addEventListener('mousedown', e => { if (e.button === 0) { e.preventDefault(); begin('mouse', e.clientY); } });
    window.addEventListener('mousemove', e => { if (input === 'mouse') move(e.clientY); });
    window.addEventListener('mouseup', () => { if (input === 'mouse') end(); });
    volRail.addEventListener('keydown', e => {
      if (e.key === 'ArrowUp' || e.key === 'ArrowRight') { e.preventDefault(); setVolume(volumePct + 5); }
      else if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') { e.preventDefault(); setVolume(volumePct - 5); }
    });
  })();

  // ---- Dual-Mounted 8-Band Hold-then-Slide EQ (Home & #eq stay synced) ----
  const eqInstances = [
    { inner: document.getElementById('eqInnerHome'), curve: document.getElementById('eqCurveHome'), trackH: 152, bands: [], tracks: [], dbs: [], fills: [], knobs: [] },
    { inner: document.getElementById('eqInnerPage'), curve: document.getElementById('eqCurvePage'), trackH: 176, bands: [], tracks: [], dbs: [], fills: [], knobs: [] },
  ];

  function formatDb(v) {
    const n = Number(v);
    if (Math.abs(n) < 0.05) return '0';
    return (n > 0 ? '+' : '') + (Number.isInteger(n) ? String(n) : n.toFixed(1));
  }

  function updateEqCurves() {
    const bronze = getCssVar('--bronze') || '#c79256';
    eqInstances.forEach(inst => {
      const totalW = 384, step = totalW / EQ_BANDS.length, H = inst.trackH, padY = 12, usable = H - padY * 2;
      const pts = EQ_BANDS.map((_, i) => ({ x: i * step + step / 2, y: padY + ((12 - eqGains[i]) / 24) * usable }));
      let d = 'M' + pts[0].x.toFixed(1) + ',' + pts[0].y.toFixed(1);
      for (let i = 0; i < pts.length - 1; i++) {
        const p0 = pts[Math.max(0, i - 1)], p1 = pts[i], p2 = pts[i + 1], p3 = pts[Math.min(pts.length - 1, i + 2)];
        d += ' C' + (p1.x + (p2.x - p0.x) / 6).toFixed(1) + ',' + (p1.y + (p2.y - p0.y) / 6).toFixed(1)
          + ' ' + (p2.x - (p3.x - p1.x) / 6).toFixed(1) + ',' + (p2.y - (p3.y - p1.y) / 6).toFixed(1)
          + ' ' + p2.x.toFixed(1) + ',' + p2.y.toFixed(1);
      }
      const area = d + ' L' + pts[pts.length - 1].x.toFixed(1) + ',' + (H / 2) + ' L' + pts[0].x.toFixed(1) + ',' + (H / 2) + ' Z';
      inst.curve.innerHTML = '<path d="' + area + '" fill="' + bronze + '" opacity="0.10"/><path d="' + d + '" fill="none" stroke="' + bronze + '" stroke-width="1.8" opacity="0.65" stroke-linecap="round"/>';
    });
  }

  function syncAllEqUI() {
    eqInstances.forEach(inst => {
      const H = inst.trackH, padY = 12, usable = H - padY * 2, mid = H / 2;
      for (let i = 0; i < EQ_BANDS.length; i++) {
        if (!inst.dbs[i]) continue;
        const v = eqGains[i];
        inst.dbs[i].textContent = formatDb(v);
        inst.bands[i].classList.toggle('nonzero', v !== 0);
        const y = padY + ((12 - v) / 24) * usable;
        inst.knobs[i].style.top = y.toFixed(1) + 'px';
        if (v >= 0) { inst.fills[i].style.top = y.toFixed(1) + 'px'; inst.fills[i].style.height = Math.max(0, mid - y).toFixed(1) + 'px'; }
        else { inst.fills[i].style.top = mid.toFixed(1) + 'px'; inst.fills[i].style.height = Math.max(0, y - mid).toFixed(1) + 'px'; }
      }
    });
    updateEqCurves();
    activePresetLbl.textContent = activePreset;
    eqPagePresetLbl.textContent = activePreset;
  }

  function applyEqBand(idx, valDb, isCustomEdit) {
    let v = clamp(Math.round(Number(valDb) * 2) / 2, -12, 12);
    if (Math.abs(v) <= 0.45) v = 0;
    eqGains[idx] = v;
    if (isCustomEdit) { activePreset = 'Custom'; renderPresetButtons(); }
    if (eqNodes[idx] && audioCtx) eqNodes[idx].gain.setTargetAtTime(v, audioCtx.currentTime, 0.012);
    rewireAudioGraph();
    syncAllEqUI();
    try {
      localStorage.setItem('resonix_eq8', JSON.stringify(eqGains));
      localStorage.setItem('resonix_eq_preset_name', activePreset);
    } catch (_) {}
  }

  function applyEqPreset(name, vals) {
    if (!Array.isArray(vals) || vals.length !== EQ_BANDS.length) return;
    activePreset = name;
    for (let i = 0; i < EQ_BANDS.length; i++) {
      eqGains[i] = clamp(Math.round(Number(vals[i]) * 2) / 2, -12, 12);
      if (eqNodes[i] && audioCtx) eqNodes[i].gain.setTargetAtTime(eqGains[i], audioCtx.currentTime, 0.015);
    }
    rewireAudioGraph();
    syncAllEqUI();
    renderPresetButtons();
    try {
      localStorage.setItem('resonix_eq8', JSON.stringify(eqGains));
      localStorage.setItem('resonix_eq_preset_name', activePreset);
    } catch (_) {}
  }

  function loadCustomPresets() {
    try {
      const raw = localStorage.getItem('resonix_eq_presets_v1');
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) customPresets = parsed.filter(p => p && typeof p.name === 'string' && Array.isArray(p.vals) && p.vals.length === EQ_BANDS.length);
      }
    } catch (_) {}
  }
  function saveCustomPresetsStorage() {
    try { localStorage.setItem('resonix_eq_presets_v1', JSON.stringify(customPresets)); } catch (_) {}
  }
  function renderPresetButtons() {
    builtinPresetsEl.innerHTML = '';
    BUILTIN_PRESETS.forEach(p => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'p-btn' + (activePreset === p.name ? ' on' : '');
      b.textContent = p.name;
      b.addEventListener('click', () => applyEqPreset(p.name, p.vals));
      builtinPresetsEl.appendChild(b);
    });
    customPresetsEl.innerHTML = '';
    if (!customPresets.length) {
      customPresetsEl.innerHTML = '<div class="empty-note">Belum ada preset tersimpan</div>';
      return;
    }
    customPresets.forEach((p, idx) => {
      const chip = document.createElement('div');
      chip.className = 'c-chip' + (activePreset === p.name ? ' on' : '');
      const nm = document.createElement('span');
      nm.className = 'c-chip-name';
      nm.textContent = p.name;
      nm.addEventListener('click', () => applyEqPreset(p.name, p.vals));
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'c-chip-del';
      del.setAttribute('aria-label', 'Hapus');
      del.textContent = '×';
      del.addEventListener('click', () => {
        customPresets.splice(idx, 1);
        saveCustomPresetsStorage();
        if (activePreset === p.name) { activePreset = 'Custom'; syncAllEqUI(); }
        renderPresetButtons();
      });
      chip.appendChild(nm); chip.appendChild(del);
      customPresetsEl.appendChild(chip);
    });
  }

  function buildEqUI() {
    let activeEqDrag = null;
    window.addEventListener('mousemove', e => {
      if (!activeEqDrag || activeEqDrag.input !== 'mouse') return;
      if (!activeEqDrag.armed) {
        if (Math.abs(e.clientX - activeEqDrag.startX) > 7 || Math.abs(e.clientY - activeEqDrag.startY) > 7) activeEqDrag.disarm();
        return;
      }
      activeEqDrag.applyDrag(e.clientY);
    });
    window.addEventListener('mouseup', () => { if (activeEqDrag && activeEqDrag.input === 'mouse') activeEqDrag.disarm(); });
    window.addEventListener('blur', () => { if (activeEqDrag) activeEqDrag.disarm(); });

    eqInstances.forEach(inst => {
      EQ_BANDS.forEach((band, idx) => {
        const col = document.createElement('div'); col.className = 'eq-band';
        const db = document.createElement('span'); db.className = 'eq-db'; db.textContent = '0';
        const track = document.createElement('div'); track.className = 'eq-track';
        track.setAttribute('data-eq', String(idx));
        const rail = document.createElement('div'); rail.className = 'eq-rail';
        const zero = document.createElement('div'); zero.className = 'eq-zero';
        const fill = document.createElement('div'); fill.className = 'eq-fill';
        const knob = document.createElement('div'); knob.className = 'eq-knob';
        track.appendChild(rail); track.appendChild(zero); track.appendChild(fill); track.appendChild(knob);
        const hz = document.createElement('span'); hz.className = 'eq-hz'; hz.textContent = band.label;
        col.appendChild(db); col.appendChild(track); col.appendChild(hz);
        inst.inner.appendChild(col);
        inst.bands.push(col); inst.tracks.push(track); inst.dbs.push(db); inst.fills.push(fill); inst.knobs.push(knob);

        let holdTimer = null;
        const st = { input: null, armed: false, startX: 0, startY: 0, startVal: 0, disarm: null, applyDrag: null };
        st.disarm = () => {
          clearTimeout(holdTimer); holdTimer = null; st.armed = false; st.input = null;
          track.classList.remove('armed'); col.classList.remove('armed');
          if (activeEqDrag === st) activeEqDrag = null;
        };
        st.applyDrag = (y) => applyEqBand(idx, st.startVal + (-(y - st.startY) / Math.max(60, (track.clientHeight || inst.trackH) - 24)) * 24, true);
        function armNow() { st.armed = true; track.classList.add('armed'); col.classList.add('armed'); vibe(12); }
        track.addEventListener('contextmenu', e => e.preventDefault());
        track.addEventListener('touchstart', e => {
          if (e.touches.length !== 1 || st.input) return;
          const t = e.touches[0]; st.input = 'touch'; st.armed = false; st.startX = t.clientX; st.startY = t.clientY; st.startVal = eqGains[idx];
          activeEqDrag = st;
          clearTimeout(holdTimer); holdTimer = setTimeout(armNow, 190);
        }, { passive: true });
        track.addEventListener('touchmove', e => {
          if (st.input !== 'touch' || e.touches.length !== 1) return;
          const t = e.touches[0];
          if (!st.armed) { if (Math.abs(t.clientX - st.startX) > 7 || Math.abs(t.clientY - st.startY) > 7) st.disarm(); return; }
          e.preventDefault(); st.applyDrag(t.clientY);
        }, { passive: false });
        track.addEventListener('touchend', () => { if (st.input === 'touch') st.disarm(); });
        track.addEventListener('touchcancel', () => { if (st.input === 'touch') st.disarm(); });
        track.addEventListener('mousedown', e => {
          if (e.button !== 0 || st.input) return;
          st.input = 'mouse'; st.armed = false; st.startX = e.clientX; st.startY = e.clientY; st.startVal = eqGains[idx];
          activeEqDrag = st;
          clearTimeout(holdTimer); holdTimer = setTimeout(armNow, 160);
        });
      });
    });
    syncAllEqUI();
  }

  // ---- Interactive 3D Perspective Acoustic Room Canvas (#room3d) ----
  let camYaw = 0.28;    // radians horizontal orbit
  let camPitch = 0.62;  // radians elevation (0.36..1.32)
  let dragMode = null;  // 'orbit' | 'speaker' | null
  let dragDevId = 0;
  let lastPtrX = 0, lastPtrY = 0;
  let lastPosSendAt = 0;
  let projNodes = [];   // hit-test cache

  function project3D(wx, wy, wz, cw, ch) {
    // World: x in [-1.25,1.25], z in [-1.25,1.25] (+Z front), y in [0,1] (0.5 ear level)
    const cosY = Math.cos(camYaw), sinY = Math.sin(camYaw);
    const cosP = Math.cos(camPitch), sinP = Math.sin(camPitch);
    const yOff = (wy - 0.18) * 1.15;
    const x1 = wx * cosY - wz * sinY;
    const z1 = wx * sinY + wz * cosY;
    const y2 = yOff * cosP - z1 * sinP;
    const z2 = yOff * sinP + z1 * cosP;
    const camDist = 4.2;
    const scale = Math.min(cw, ch) * 1.24 / (camDist + z2);
    return { sx: cw * 0.5 + x1 * scale, sy: ch * 0.53 - y2 * scale, s: scale, depth: z2 };
  }

  function screenToFloor(sx, sy, cw, ch) {
    // Ray-intersect ground plane y = 0 via iterative Newton/bilinear inversion for crisp feel
    let gx = 0, gz = 0;
    for (let it = 0; it < 6; it++) {
      const p = project3D(gx, 0, gz, cw, ch);
      const px = project3D(gx + 0.05, 0, gz, cw, ch);
      const pz = project3D(gx, 0, gz + 0.05, cw, ch);
      const j00 = (px.sx - p.sx) / 0.05, j01 = (pz.sx - p.sx) / 0.05;
      const j10 = (px.sy - p.sy) / 0.05, j11 = (pz.sy - p.sy) / 0.05;
      const det = j00 * j11 - j01 * j10;
      if (Math.abs(det) < 1e-4) break;
      const ex = sx - p.sx, ey = sy - p.sy;
      gx = clamp(gx + (j11 * ex - j01 * ey) / det, -0.96, 0.96);
      gz = clamp(gz + (-j10 * ex + j00 * ey) / det, -0.96, 0.96);
    }
    return { x: gx, z: gz };
  }

  function drawRoom3D(ts) {
    if (activeView !== 'surround' || document.hidden) return;
    if (!dragMode && typeof ts === 'number' && ts - lastRoomDraw < 38) {
      roomRafId = requestAnimationFrame(drawRoom3D);
      return;
    }
    if (typeof ts === 'number') lastRoomDraw = ts;
    const cw = roomCanvas.width, ch = roomCanvas.height;
    const bronze = getCssVar('--bronze') || '#c79256';
    const silver = getCssVar('--silver-hi') || '#eceef1';
    const muted = getCssVar('--muted') || '#9e958a';
    const gridCol = getCssVar('--room-grid') || 'rgba(207,211,217,0.12)';
    const liveCol = getCssVar('--live') || '#6fa87a';
    const isLight = root.getAttribute('data-theme') === 'marantz';

    rctx.clearRect(0, 0, cw, ch);

    // 1. Floor grid lines & concentric distance rings
    rctx.strokeStyle = gridCol;
    rctx.lineWidth = 1.6;
    for (let g = -4; g <= 4; g++) {
      const t = g / 4;
      const a = project3D(t, 0, -1, cw, ch), b = project3D(t, 0, 1, cw, ch);
      rctx.beginPath(); rctx.moveTo(a.sx, a.sy); rctx.lineTo(b.sx, b.sy); rctx.stroke();
      const c = project3D(-1, 0, t, cw, ch), d = project3D(1, 0, t, cw, ch);
      rctx.beginPath(); rctx.moveTo(c.sx, c.sy); rctx.lineTo(d.sx, d.sy); rctx.stroke();
    }

    // Concentric acoustic rings
    [0.48, 0.92].forEach((rad, ri) => {
      rctx.strokeStyle = ri === 1 ? 'rgba(199,146,86,0.22)' : gridCol;
      rctx.lineWidth = 1.8;
      rctx.beginPath();
      for (let i = 0; i <= 48; i++) {
        const ang = (i / 48) * Math.PI * 2;
        const p = project3D(Math.cos(ang) * rad, 0, Math.sin(ang) * rad, cw, ch);
        if (i === 0) rctx.moveTo(p.sx, p.sy); else rctx.lineTo(p.sx, p.sy);
      }
      rctx.stroke();
    });

    // Subtle 3D room wireframe box walls
    const wallCorners = [
      [project3D(-1, 0, -1, cw, ch), project3D(-1, 0.85, -1, cw, ch)],
      [project3D(1, 0, -1, cw, ch),  project3D(1, 0.85, -1, cw, ch)],
      [project3D(-1, 0, 1, cw, ch),  project3D(-1, 0.85, 1, cw, ch)],
      [project3D(1, 0, 1, cw, ch),   project3D(1, 0.85, 1, cw, ch)],
    ];
    rctx.strokeStyle = gridCol;
    rctx.lineWidth = 1.4;
    wallCorners.forEach(([b, t]) => {
      rctx.beginPath(); rctx.moveTo(b.sx, b.sy); rctx.lineTo(t.sx, t.sy); rctx.stroke();
    });
    rctx.beginPath();
    [[-1, 1], [1, 1], [1, -1], [-1, -1]].forEach(([x, z], i) => {
      const p = project3D(x, 0.85, z, cw, ch);
      if (i === 0) rctx.moveTo(p.sx, p.sy); else rctx.lineTo(p.sx, p.sy);
    });
    rctx.closePath(); rctx.stroke();

    // Orientation labels (DEPAN / BELAKANG / KIRI / KANAN)
    rctx.font = '600 20px system-ui,-apple-system,sans-serif';
    rctx.textAlign = 'center'; rctx.textBaseline = 'middle';
    rctx.fillStyle = bronze;
    const pF = project3D(0, 0.02, 1.18, cw, ch); rctx.fillText('DEPAN', pF.sx, pF.sy);
    rctx.fillStyle = muted;
    const pB = project3D(0, 0.02, -1.18, cw, ch); rctx.fillText('BELAKANG', pB.sx, pB.sy);
    const pL = project3D(-1.20, 0.02, 0, cw, ch); rctx.fillText('L', pL.sx, pL.sy);
    const pR = project3D(1.20, 0.02, 0, cw, ch); rctx.fillText('R', pR.sx, pR.sy);

    // 2. Central Listener Head + Forward Cone
    const headBase = project3D(0, 0, 0, cw, ch);
    const headTop = project3D(0, 0.36, 0, cw, ch);
    const coneL = project3D(-0.46, 0.01, 0.82, cw, ch);
    const coneR = project3D(0.46, 0.01, 0.82, cw, ch);
    rctx.fillStyle = 'rgba(199,146,86,0.09)';
    rctx.beginPath(); rctx.moveTo(headBase.sx, headBase.sy); rctx.lineTo(coneL.sx, coneL.sy); rctx.lineTo(coneR.sx, coneR.sy); rctx.closePath(); rctx.fill();

    // Listener head silhouette
    rctx.strokeStyle = silver; rctx.lineWidth = 2.6;
    rctx.fillStyle = isLight ? '#ede7dc' : '#261d17';
    rctx.beginPath(); rctx.arc(headTop.sx, headTop.sy, 24, 0, Math.PI * 2); rctx.fill(); rctx.stroke();
    // Nose/facing tick pointing toward +Z
    const nose = project3D(0, 0.36, 0.22, cw, ch);
    rctx.strokeStyle = bronze; rctx.lineWidth = 4;
    rctx.beginPath(); rctx.moveTo(headTop.sx, headTop.sy); rctx.lineTo(nose.sx, nose.sy); rctx.stroke();

    // 3. Draw Speaker Nodes (live phones OR ghost slots if < 4)
    const nowT = nowPerf();
    const list = roomDevices.length > 0 ? roomDevices.slice() : [
      { id: -1, name: 'FL', x: -0.75, z: 0.75, y: 0.5, ghost: true },
      { id: -2, name: 'FR', x:  0.75, z: 0.75, y: 0.5, ghost: true },
      { id: -3, name: 'RL', x: -0.75, z: -0.75, y: 0.5, ghost: true },
      { id: -4, name: 'RR', x:  0.75, z: -0.75, y: 0.5, ghost: true },
    ];
    // Depth sort far -> near
    const items = list.map(d => {
      const fl = project3D(d.x, 0, d.z, cw, ch);
      const orb = project3D(d.x, d.y * 0.85, d.z, cw, ch);
      return { d, fl, orb };
    }).sort((a, b) => b.orb.depth - a.orb.depth);

    projNodes = [];
    items.forEach(({ d, fl, orb }) => {
      const isMe = d.id === myClientId;
      const isSel = d.id === selectedDevId;
      const pulsing = chimePulseUntil[d.id] && chimePulseUntil[d.id] > nowT;
      const role = roleForPos(d.x, d.z);

      // Live audio wave ring when playing or chiming
      if (pulsing || (running && roomMode === 'surround' && !d.ghost)) {
        const phase = pulsing ? (1 - (chimePulseUntil[d.id] - nowT) / 900) : ((nowT * 0.0012 + Math.abs(d.id) * 0.37) % 1);
        const rr = 22 + phase * 42;
        rctx.strokeStyle = pulsing ? liveCol : bronze;
        rctx.globalAlpha = (1 - phase) * (pulsing ? 0.85 : 0.36);
        rctx.lineWidth = pulsing ? 4 : 2.2;
        rctx.beginPath(); rctx.arc(orb.sx, orb.sy, rr, 0, Math.PI * 2); rctx.stroke();
        rctx.globalAlpha = 1;
      }

      // Floor anchor shadow + dashed elevation stem
      rctx.fillStyle = d.ghost ? 'rgba(150,150,150,0.14)' : 'rgba(199,146,86,0.28)';
      rctx.beginPath(); rctx.ellipse(fl.sx, fl.sy, 16, 8, 0, 0, Math.PI * 2); rctx.fill();

      rctx.save(); rctx.setLineDash([5, 5]);
      rctx.strokeStyle = isSel ? bronze : 'rgba(207,211,217,0.34)'; rctx.lineWidth = 2;
      rctx.beginPath(); rctx.moveTo(fl.sx, fl.sy); rctx.lineTo(orb.sx, orb.sy); rctx.stroke();
      rctx.restore();

      // Connection line to listener center
      rctx.strokeStyle = isSel ? 'rgba(199,146,86,0.36)' : 'rgba(207,211,217,0.12)';
      rctx.lineWidth = 1.6;
      rctx.beginPath(); rctx.moveTo(fl.sx, fl.sy); rctx.lineTo(headBase.sx, headBase.sy); rctx.stroke();

      // Speaker Phone Node Orb
      const rPx = d.ghost ? 22 : (isSel ? 27 : 23);
      rctx.fillStyle = d.ghost ? 'rgba(199,146,86,0.16)' : (isMe ? liveCol : (isSel ? bronze : (isLight ? '#3a2a1e' : '#3a2d22')));
      rctx.strokeStyle = d.ghost ? 'rgba(199,146,86,0.58)' : (isSel ? '#f4f0e8' : bronze);
      rctx.lineWidth = isSel ? 3.5 : 2.2;
      rctx.beginPath(); rctx.arc(orb.sx, orb.sy, rPx, 0, Math.PI * 2); rctx.fill(); rctx.stroke();

      rctx.fillStyle = d.ghost ? silver : (isMe || isSel ? '#140e0a' : '#f4f0e8');
      rctx.font = '700 18px system-ui,-apple-system,sans-serif';
      rctx.fillText(role, orb.sx, orb.sy + 1);

      if (!d.ghost) {
        const dPct = Math.round(distGainFactor(d.x, d.z) * 100);
        rctx.fillStyle = silver;
        rctx.font = '600 15px system-ui,-apple-system,sans-serif';
        rctx.fillText(d.name + ' · ' + dPct + '%', orb.sx, orb.sy + rPx + 18);
        projNodes.push({ id: d.id, sx: orb.sx, sy: orb.sy, r: rPx + 18 });
      }
    });

    roomRafId = requestAnimationFrame(drawRoom3D);
  }

  function startRoomLoop() {
    cancelAnimationFrame(roomRafId);
    roomRafId = requestAnimationFrame(drawRoom3D);
  }

  function canvasPt(ev) {
    const rect = roomCanvas.getBoundingClientRect();
    const cx = ev.touches ? ev.touches[0].clientX : ev.clientX;
    const cy = ev.touches ? ev.touches[0].clientY : ev.clientY;
    return {
      x: (cx - rect.left) * (roomCanvas.width / Math.max(1, rect.width)),
      y: (cy - rect.top) * (roomCanvas.height / Math.max(1, rect.height)),
    };
  }
  function onRoomDown(ev) {
    if (roomDevices.length < 2) return;
    const p = canvasPt(ev);
    lastPtrX = p.x; lastPtrY = p.y;
    let hit = null, bestD = 9999;
    for (let i = 0; i < projNodes.length; i++) {
      const n = projNodes[i];
      const dd = Math.hypot(p.x - n.sx, p.y - n.sy);
      if (dd <= n.r && dd < bestD) { bestD = dd; hit = n; }
    }
    if (hit) {
      dragMode = 'speaker'; dragDevId = hit.id; selectedDevId = hit.id;
      roomCanvas.classList.add('dragging');
      vibe(8); renderRoomState();
    } else {
      dragMode = 'orbit';
      roomCanvas.classList.add('dragging');
    }
  }
  function onRoomMove(ev) {
    if (!dragMode) return;
    ev.preventDefault();
    const p = canvasPt(ev);
    if (dragMode === 'orbit') {
      camYaw += (p.x - lastPtrX) * 0.0075;
      camPitch = clamp(camPitch + (p.y - lastPtrY) * 0.0055, 0.34, 1.32);
      lastPtrX = p.x; lastPtrY = p.y;
    } else if (dragMode === 'speaker') {
      const fl = screenToFloor(p.x, p.y, roomCanvas.width, roomCanvas.height);
      const dev = roomDevices.find(d => d.id === dragDevId);
      if (dev) {
        dev.x = Math.round(fl.x * 100) / 100;
        dev.z = Math.round(fl.z * 100) / 100;
        const nowT = nowPerf();
        if (nowT - lastPosSendAt >= 32) {
          lastPosSendAt = nowT;
          wsSend({ type: 'set_pos', id: dev.id, x: dev.x, z: dev.z, y: dev.y });
        }
      }
    }
  }
  function onRoomUp() {
    if (dragMode === 'speaker') {
      const dev = roomDevices.find(d => d.id === dragDevId);
      if (dev) wsSend({ type: 'set_pos', id: dev.id, x: dev.x, z: dev.z, y: dev.y });
      renderRoomState();
    }
    dragMode = null; roomCanvas.classList.remove('dragging');
  }
  roomCanvas.addEventListener('touchstart', onRoomDown, { passive: true });
  roomCanvas.addEventListener('touchmove', onRoomMove, { passive: false });
  roomCanvas.addEventListener('touchend', onRoomUp);
  roomCanvas.addEventListener('touchcancel', onRoomUp);
  roomCanvas.addEventListener('mousedown', onRoomDown);
  window.addEventListener('mousemove', onRoomMove);
  window.addEventListener('mouseup', onRoomUp);

  // ---- Synthesized Directional Test Chime (plays locally on target phone) ----
  function playLocalChime(label) {
    if (!audioCtx) setupAudio();
    if (!audioCtx) return;
    if (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted') audioCtx.resume().catch(() => {});
    const now = audioCtx.currentTime;
    const freqMap = { FL: 523.25, FR: 659.25, RL: 392.0, RR: 440.0 };
    const f = freqMap[label] || 587.33;
    const osc = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    osc.type = 'triangle';
    osc.frequency.setValueAtTime(f, now);
    osc.frequency.exponentialRampToValueAtTime(f * 1.12, now + 0.14);
    g.gain.setValueAtTime(0.0001, now);
    g.gain.linearRampToValueAtTime(0.32, now + 0.015);
    g.gain.exponentialRampToValueAtTime(0.0001, now + 0.36);
    osc.connect(g); g.connect(audioCtx.destination);
    osc.start(now); osc.stop(now + 0.38);
    if (myClientId) chimePulseUntil[myClientId] = nowPerf() + 900;
  }

  // ---- Circular 64-Bar Radial Spectrum (Batched 2-draw-call, Live across WebRTC / Native / Sync) ----
  function drawDial(ts) {
    const animate = running && !document.hidden && activeView === 'home';
    if (animate && typeof ts === 'number' && ts - lastDialDraw < 48) {
      rafId = requestAnimationFrame(drawDial);
      return;
    }
    if (typeof ts === 'number') lastDialDraw = ts;
    const w = canvas.width, h = canvas.height, cx = w / 2, cy = h / 2;
    const baseR = 113, maxLen = 38;
    const specA = getCssVar('--spec-a') || '#cfd3d9';
    const specB = getCssVar('--spec-b') || '#c79256';
    const mutedCol = getCssVar('--muted') || '#9e958a';
    ctx2d.clearRect(0, 0, w, h);
    ctx2d.strokeStyle = running ? specB : 'rgba(207,211,217,0.16)';
    ctx2d.lineWidth = running ? 2.0 : 1.4;
    ctx2d.beginPath(); ctx2d.arc(cx, cy, baseR - 4, 0, Math.PI * 2); ctx2d.stroke();
    ctx2d.lineCap = 'round';
    const active = running;
    const useLocal = active && !!analyser && !!freqData && (
      engine === 'sync' ||
      (engine === 'webrtc' && rtcAudioViaWebAudio && rtcWebAudioVerified) ||
      (engine === 'native' && !!nativeSourceNode)
    );
    const useRemote = active && !useLocal && (nowPerf() - remoteSpecAt < 1200);
    if (useLocal) analyser.getByteFrequencyData(freqData);
    // Path 1: Silver base segments (single batched draw call)
    ctx2d.strokeStyle = active ? specA : mutedCol;
    ctx2d.lineWidth = active ? 2.6 : 1.4;
    ctx2d.globalAlpha = active ? 0.68 : 0.36;
    ctx2d.beginPath();
    for (let i = 0; i < BARS; i++) {
      let target = 0;
      const hi = i < BARS / 2 ? i : (BARS - 1 - i);
      if (useLocal && freqData) {
        target = freqData[Math.min(freqData.length - 1, Math.floor(hi * 2.2) + 1)] / 255.0;
      } else if (useRemote) {
        target = remoteSpec[Math.min(31, hi)] / 255.0;
      }
      const v = smoothBars[i] * 0.72 + target * 0.28;
      smoothBars[i] = v < 0.008 ? 0 : v;
      const isMajor = (i % 8 === 0);
      const len = active ? (6 + smoothBars[i] * maxLen) : (isMajor ? 8 : 3.5);
      const baseLen = active ? Math.min(len, 16) : len;
      const c = BAR_COS[i], s = BAR_SIN[i];
      ctx2d.moveTo(cx + c * baseR, cy + s * baseR);
      ctx2d.lineTo(cx + c * (baseR + baseLen), cy + s * (baseR + baseLen));
    }
    ctx2d.stroke();
    // Path 2: Bronze peak tips (single batched draw call)
    if (active) {
      ctx2d.strokeStyle = specB;
      ctx2d.lineWidth = 2.6;
      ctx2d.globalAlpha = 0.88;
      ctx2d.beginPath();
      for (let i = 0; i < BARS; i++) {
        const len = 6 + smoothBars[i] * maxLen;
        if (len > 15) {
          const c = BAR_COS[i], s = BAR_SIN[i];
          ctx2d.moveTo(cx + c * (baseR + 14), cy + s * (baseR + 14));
          ctx2d.lineTo(cx + c * (baseR + len), cy + s * (baseR + len));
        }
      }
      ctx2d.stroke();
    }
    ctx2d.globalAlpha = 1;
    if (animate) rafId = requestAnimationFrame(drawDial);
  }

  function setPlaybackAudioSession() {
    try { if (navigator.audioSession && 'type' in navigator.audioSession) navigator.audioSession.type = 'playback'; } catch (_) {}
  }

  function startNativeStream(fallbackAac) {
    nativeFallbackUsed = !!fallbackAac;
    setPlaybackAudioSession();
    if (!isIOS) {
      setupAudio(false);
      if (audioCtx && !nativeSourceNode) {
        try {
          nativeSourceNode = audioCtx.createMediaElementSource(nativeOut);
          nativeSourceNode.connect(inputBus);
        } catch (_) {}
      }
    }
    const base = nativeStreamUrl(nativeFallbackUsed);
    const sep = base.indexOf('?') >= 0 ? '&' : '?';
    const url = base + sep + 't=' + Date.now();
    try { nativeOut.pause(); } catch (_) {}
    nativeOut.src = url;
    syncOutputGains();
    setStatus('wait', 'Buffering...');
    updateFormatLabel();
    const p = nativeOut.play();
    if (p && p.catch) {
      p.catch(() => {
        if (running && engine === 'native' && !nativeFallbackUsed) {
          startNativeStream(true);
        }
      });
    }
  }

  function stopNativeStream() {
    try {
      nativeOut.pause();
      nativeOut.srcObject = null;
      nativeOut.removeAttribute('src');
      nativeOut.load();
    } catch (_) {}
  }

  function stopWebRtcStream() {
    if (rtcWatchdog) { clearInterval(rtcWatchdog); rtcWatchdog = null; }
    if (rtcSourceNode) {
      try { rtcSourceNode.disconnect(); } catch (_) {}
      rtcSourceNode = null;
    }
    rtcAudioViaWebAudio = false;
    rtcWebAudioVerified = false;
    rtcSilentSince = 0;
    if (rtcPc) {
      try { rtcPc.oniceconnectionstatechange = null; rtcPc.onconnectionstatechange = null; rtcPc.ontrack = null; rtcPc.close(); } catch (_) {}
      rtcPc = null;
    }
    try {
      rtcSink.pause();
      rtcSink.srcObject = null;
      rtcSink.removeAttribute('src');
      rtcSink.load();
    } catch (_) {}
    stopNativeStream();
  }

  async function startWebRtcStream() {
    if (!SERVER_HAS_WEBRTC || !('RTCPeerConnection' in window)) {
      if (SERVER_HAS_FFMPEG) applyEngine('native');
      else applyEngine('sync');
      return;
    }
    stopWebRtcStream();
    setPlaybackAudioSession();
    setupAudio(true);
    rtcPrevBytes = 0; rtcPrevStatsTs = 0;
    rtcPrevJbDelay = 0; rtcPrevJbCount = 0;
    rtcWebAudioVerified = false; rtcSilentSince = 0;

    setStatus('wait', 'WebRTC UDP...');
    updateFormatLabel();
    const pc = new RTCPeerConnection({ iceServers: [] });
    rtcPc = pc;
    pc.addTransceiver('audio', { direction: 'recvonly' });
    pc.ontrack = (ev) => {
      if (rtcPc !== pc || !running || engine !== 'webrtc') return;
      const ms = (ev.streams && ev.streams[0]) ? ev.streams[0] : new MediaStream([ev.track]);
      rtcSink.srcObject = ms;
      rtcSink.muted = true;
      rtcSink.volume = 1.0;
      rtcSink.play().catch(() => {});
      if (audioCtx && inputBus) {
        try {
          if (rtcSourceNode) { try { rtcSourceNode.disconnect(); } catch (_) {} }
          rtcSourceNode = audioCtx.createMediaStreamSource(ms);
          rtcSourceNode.connect(inputBus);
          rtcAudioViaWebAudio = true;
        } catch (_) {
          rtcAudioViaWebAudio = false;
        }
      } else {
        rtcAudioViaWebAudio = false;
      }
      applyWebRtcPlayoutTarget();
      syncOutputGains();
      if (rtcWatchdog) { clearInterval(rtcWatchdog); rtcWatchdog = null; }
      if (rtcAudioViaWebAudio && analyser && timeData) {
        rtcWatchdog = setInterval(() => {
          if (!running || engine !== 'webrtc' || !rtcAudioViaWebAudio || rtcWebAudioVerified) {
            clearInterval(rtcWatchdog); rtcWatchdog = null; return;
          }
          analyser.getByteTimeDomainData(timeData);
          let peakDev = 0;
          for (let i = 0; i < timeData.length; i++) {
            const d = Math.abs(timeData[i] - 128);
            if (d > peakDev) peakDev = d;
          }
          if (peakDev >= 2) {
            rtcWebAudioVerified = true;
            clearInterval(rtcWatchdog); rtcWatchdog = null;
            return;
          }
          if (remoteSpecPeak >= 18 && (nowPerf() - remoteSpecAt < 1000)) {
            if (!rtcSilentSince) rtcSilentSince = nowPerf();
            else if (nowPerf() - rtcSilentSince >= 1600) {
              try { if (rtcSourceNode) rtcSourceNode.disconnect(); } catch (_) {}
              rtcSourceNode = null;
              rtcAudioViaWebAudio = false;
              syncOutputGains();
              rtcSink.play().catch(() => {});
              clearInterval(rtcWatchdog); rtcWatchdog = null;
            }
          } else {
            rtcSilentSince = 0;
          }
        }, 300);
      }
    };
    const onState = () => {
      if (rtcPc !== pc || !running || engine !== 'webrtc') return;
      const st = pc.connectionState || pc.iceConnectionState;
      if (st === 'connected' || st === 'completed') {
        setStatus('live', 'Live · UDP');
        updateMediaSession(true);
      } else if (st === 'failed') {
        stopWebRtcStream();
        if (SERVER_HAS_FFMPEG) applyEngine('native');
        else applyEngine('sync');
      }
    };
    pc.oniceconnectionstatechange = onState;
    pc.onconnectionstatechange = onState;

    try {
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await new Promise(resolve => {
        if (pc.iceGatheringState === 'complete') { resolve(); return; }
        const tmr = setTimeout(resolve, 450);
        pc.onicegatheringstatechange = () => {
          if (pc.iceGatheringState === 'complete') { clearTimeout(tmr); resolve(); }
        };
      });
      if (rtcPc !== pc || !running || engine !== 'webrtc') return;
      const resp = await fetch('/webrtc/whep', {
        method: 'POST',
        headers: { 'Content-Type': 'application/sdp' },
        body: pc.localDescription.sdp,
      });
      if (!resp.ok) throw new Error('WHEP ' + resp.status);
      const ansSdp = await resp.text();
      if (rtcPc !== pc || !running || engine !== 'webrtc') return;
      await pc.setRemoteDescription({ type: 'answer', sdp: ansSdp });
    } catch (_) {
      if (rtcPc === pc && running && engine === 'webrtc') {
        stopWebRtcStream();
        if (SERVER_HAS_FFMPEG) applyEngine('native');
        else applyEngine('sync');
      }
    }
  }

  nativeOut.addEventListener('playing', () => {
    if (running && engine === 'native') {
      setStatus('live', 'Live · Stream');
      updateFormatLabel();
      updateMediaSession(true);
    }
  });
  nativeOut.addEventListener('waiting', () => {
    if (running && engine === 'native') setStatus('wait', 'Buffering...');
  });
  nativeOut.addEventListener('pause', () => {
    if (running && engine === 'native' && !switchingEngine) stop();
  });
  nativeOut.addEventListener('error', () => {
    if (running && engine === 'native' && !nativeFallbackUsed) startNativeStream(true);
  });
  rtcSink.addEventListener('playing', () => {
    if (running && engine === 'webrtc' && rtcSink.srcObject) {
      setStatus('live', 'Live · UDP');
      updateFormatLabel();
      updateMediaSession(true);
    }
  });
  rtcSink.addEventListener('pause', () => {
    if (running && engine === 'webrtc' && !rtcAudioViaWebAudio && !switchingEngine) stop();
  });

  // ---- Web Audio Graph (Android-Safe Playback Context + Dynamic Bypass + Post-Limiter 3D Distance) ----
  function setupAudio(withKeepAlive) {
    const keepOn = (withKeepAlive !== false);
    setPlaybackAudioSession();
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      try { audioCtx = new AC({ latencyHint: 'playback', sampleRate: sampleRate || 48000 }); }
      catch (_) { try { audioCtx = new AC({ latencyHint: 'playback' }); } catch (__) { audioCtx = new AC(); } }
      inputBus = audioCtx.createGain();
      // 1. Sub-bass excursion guard removes speaker-flapping rumble -> huge clean loudness headroom
      subGuard = audioCtx.createBiquadFilter();
      subGuard.type = 'highpass'; subGuard.frequency.value = 68; subGuard.Q.value = 0.72;
      // 2. 8-band user EQ (automatically bypassed when all bands are 0 dB!)
      eqNodes = EQ_BANDS.map((b, i) => {
        const f = audioCtx.createBiquadFilter();
        f.type = b.type; f.frequency.value = b.freq; f.Q.value = b.q; f.gain.value = eqGains[i];
        return f;
      });
      for (let i = 0; i < eqNodes.length - 1; i++) eqNodes[i].connect(eqNodes[i + 1]);
      // 3. Clean Volume drive (up to +12.9 dB at 150%) -> zero-CPU soft-clipper -> brickwall safety limiter
      gainNode = audioCtx.createGain();
      gainNode.gain.value = muted ? 0 : volumeGainForPct(volumePct);
      softClip = audioCtx.createWaveShaper();
      softClip.oversample = 'none';
      limiter = audioCtx.createDynamicsCompressor();
      limiter.attack.value = 0.003; limiter.release.value = 0.08;
      applyLimiterForQuality();
      // 4. POST-LIMITER 3D spatial distance gain + optional air filters (bypassed outside Surround!)
      spatialGain = audioCtx.createGain();
      spatialGain.gain.value = 1.0;
      airLpf = audioCtx.createBiquadFilter();
      airLpf.type = 'lowpass'; airLpf.frequency.value = 20000; airLpf.Q.value = 0.55;
      spatialShelf = audioCtx.createBiquadFilter();
      spatialShelf.type = 'highshelf'; spatialShelf.frequency.value = 4800; spatialShelf.gain.value = 0;
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256; analyser.smoothingTimeConstant = 0.72;
      freqData = new Uint8Array(analyser.frequencyBinCount);
      timeData = new Uint8Array(analyser.fftSize);

      inputBus.connect(subGuard);
      gainNode.connect(softClip);
      softClip.connect(limiter);
      limiter.connect(spatialGain);
      analyser.connect(audioCtx.destination);
      eqActiveInGraph = null; surrActiveInGraph = null;
      rewireAudioGraph();
      updateSpatialShelf();
      audioCtx.onstatechange = () => {
        if (running && audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) {
          audioCtx.resume().catch(() => {}); nextTime = 0;
        }
      };
    }
    if (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted') audioCtx.resume().catch(() => {});
    try {
      const uBuf = audioCtx.createBuffer(1, 1, audioCtx.sampleRate || 48000);
      const uSrc = audioCtx.createBufferSource(); uSrc.buffer = uBuf; uSrc.connect(audioCtx.destination); uSrc.start(0);
    } catch (_) {}
    if (keepOn) {
      keepAlive.loop = true;
      keepAlive.muted = false;
      keepAlive.volume = 0.45;
      try {
        const kp = keepAlive.play();
        if (kp && kp.then) kp.then(() => { if (running) updateMediaSession(true); }).catch(() => {});
      } catch (_) {}
    } else {
      try { keepAlive.pause(); } catch (_) {}
    }
    nextTime = 0;
  }

  function updateMediaSession(playing) {
    try {
      if (!('mediaSession' in navigator)) return;
      if (playing) {
        const engAlbum = roomMode === 'surround'
          ? '3D Surround · Live'
          : (engine === 'webrtc' ? 'WebRTC · Live' : (engine === 'native' ? 'Stream · Live' : 'PCM · Live'));
        navigator.mediaSession.metadata = new MediaMetadata({
          title: 'Resonix',
          artist: currentDevice || 'Laptop Audio',
          album: engAlbum,
          artwork: [
            { src: location.origin + '/icon.png', sizes: '256x256', type: 'image/png' },
            { src: location.origin + '/logo.png', sizes: '512x512', type: 'image/png' },
          ],
        });
        navigator.mediaSession.playbackState = 'playing';
        try { navigator.mediaSession.setPositionState(null); } catch (_) {}
      } else {
        navigator.mediaSession.playbackState = 'paused';
      }
      navigator.mediaSession.setActionHandler('play', () => {
        if (!running) {
          start();
        } else {
          if (audioCtx && audioCtx.state !== 'running') audioCtx.resume().catch(() => {});
          if (engine !== 'native') keepAlive.play().catch(() => {});
        }
      });
      navigator.mediaSession.setActionHandler('pause', () => {
        if (running) { userStopping = true; stop(); }
      });
      try {
        navigator.mediaSession.setActionHandler('stop', () => {
          if (running) { userStopping = true; stop(); }
        });
      } catch (_) {}
      ['previoustrack', 'nexttrack', 'seekbackward', 'seekforward', 'seekto'].forEach(a => {
        try { navigator.mediaSession.setActionHandler(a, null); } catch (_) {}
      });
    } catch (_) {}
  }

  // ---- NTP Clock Sync ----
  function sendSyncPing() {
    wsSend({ type: 'sync_req', t0: nowPerf() });
  }
  function handleSyncRes(msg) {
    const t1 = nowPerf();
    const rtt = t1 - msg.t0;
    if (rtt < 0 || rtt > 800) return;
    const offset = msg.ts - (msg.t0 + rtt * 0.5);
    syncSamples.push({ rtt: rtt, offset: offset });
    if (syncSamples.length > 8) syncSamples.shift();
    let best = syncSamples[0];
    for (let i = 1; i < syncSamples.length; i++) {
      if (syncSamples[i].rtt < best.rtt) best = syncSamples[i];
    }
    clockOffsetMs = best.offset;
    lastRttMs = best.rtt;
    clockSynced = true;
  }

  // ---- Aligned 16-Byte Zero-Copy Binary Decoder + Planar Hi-Res + Quartz Drift PLL ----
  function playAudioFrame(arrayBuf) {
    if (!audioCtx || !running || !arrayBuf || arrayBuf.byteLength < 20) return;
    rxBytesWin += arrayBuf.byteLength;
    const hdr = new DataView(arrayBuf, 0, 16);
    const tag = hdr.getUint8(0);
    const flags = hdr.getUint8(1);
    const srvMs = hdr.getFloat64(8, true);

    const isMono = (tag >= 0x21 && tag <= 0x24);
    const baseTag = isMono ? (tag - 0x10) : tag;
    const ch = isMono ? 1 : 2;
    let frameRate = sampleRate, frames = 0, buf = null, ch0 = null, ch1 = null;

    if (baseTag === 0x13) {
      const sampleBytes = ch * 4;
      frames = Math.floor((arrayBuf.byteLength - 16) / sampleBytes);
      if (frames <= 0 || arrayBuf.byteLength < 16 + frames * sampleBytes) return;
      const f32 = new Float32Array(arrayBuf, 16, frames * ch);
      buf = audioCtx.createBuffer(ch, frames, frameRate);
      ch0 = buf.getChannelData(0);
      if (isMono) {
        ch0.set(f32);
      } else if (flags & 1) {
        ch1 = buf.getChannelData(1);
        ch0.set(f32.subarray(0, frames));
        ch1.set(f32.subarray(frames, frames * 2));
      } else {
        ch1 = buf.getChannelData(1);
        for (let i = 0, j = 0; i < frames; i++, j += 2) { ch0[i] = f32[j]; ch1[i] = f32[j + 1]; }
      }
    } else if (baseTag === 0x14 || baseTag === 0x12 || baseTag === 0x11) {
      frameRate = (baseTag === 0x14) ? Math.round(sampleRate / 3) : (baseTag === 0x12) ? Math.round(sampleRate / 2) : sampleRate;
      const sampleBytes = ch * 2;
      frames = Math.floor((arrayBuf.byteLength - 16) / sampleBytes);
      if (frames <= 0 || arrayBuf.byteLength < 16 + frames * sampleBytes) return;
      const i16 = new Int16Array(arrayBuf, 16, frames * ch);
      const inv = 1 / 32768;
      buf = audioCtx.createBuffer(ch, frames, frameRate);
      ch0 = buf.getChannelData(0);
      if (isMono) {
        for (let i = 0; i < frames; i++) ch0[i] = i16[i] * inv;
      } else {
        ch1 = buf.getChannelData(1);
        for (let i = 0, j = 0; i < frames; i++, j += 2) { ch0[i] = i16[j] * inv; ch1[i] = i16[j + 1] * inv; }
      }
    } else return;

    const now = audioCtx.currentTime;
    while (activeSources.length && activeSources[0].end <= now) activeSources.shift();

    let rateTrim = 1.0;
    let fadedStart = false;

    if (roomMode === 'surround' && clockSynced) {
      const estSrvNow = nowPerf() + clockOffsetMs;
      const sharedTargetMs = Math.max(100, bufferMs) + adaptiveJitterMs;
      const desiredAt = now + (srvMs + sharedTargetMs - estSrvNow) / 1000.0;
      if (desiredAt < now - 0.015) {
        lateStreak++;
        cleanStreak = 0;
        if (lateStreak >= 2) {
          adaptiveJitterMs = Math.min(160, adaptiveJitterMs + 18);
          lateStreak = 0;
        }
        return;
      }
      lateStreak = 0;
      cleanStreak++;
      if (cleanStreak >= 80 && adaptiveJitterMs > 0) {
        adaptiveJitterMs = Math.max(0, adaptiveJitterMs - 2);
        cleanStreak = 0;
      }
      if (nextTime < now + 0.005 || Math.abs(desiredAt - nextTime) > 0.065) {
        nextTime = Math.max(now + 0.008, desiredAt);
        lastDriftMs = 0;
        fadedStart = true;
      } else {
        const errMs = (desiredAt - nextTime) * 1000.0;
        lastDriftMs = errMs;
        rateTrim = clamp(1.0 - errMs * 0.0004, 0.992, 1.008);
      }
    } else {
      const effTarget = Math.max(0.06, targetDelay) + (adaptiveJitterMs / 1000.0);
      const qAhead = nextTime - now;
      if (nextTime < now + 0.005) {
        adaptiveJitterMs = Math.min(180, adaptiveJitterMs + 20);
        cleanStreak = 0;
        nextTime = now + effTarget;
        fadedStart = true;
      } else if (qAhead > effTarget + 0.45) {
        return; // skip stale overflow cleanly without rewinding active audio
      } else {
        // Strictly bit-exact rateTrim=1.0 in Stereo/Mono (eliminates 25Hz resampler boundary clicking!)
        rateTrim = 1.0;
        cleanStreak++;
        if (cleanStreak >= 100 && adaptiveJitterMs > 0) {
          adaptiveJitterMs = Math.max(0, adaptiveJitterMs - 2);
          cleanStreak = 0;
        }
      }
      lastDriftMs = 0;
    }

    if (fadedStart) {
      const ramp = Math.min(64, Math.floor(frames / 4));
      for (let i = 0; i < ramp; i++) {
        const k = i / ramp;
        ch0[i] *= k;
        if (ch1) ch1[i] *= k;
      }
    }

    const src = audioCtx.createBufferSource();
    src.buffer = buf;
    if (rateTrim !== 1.0) src.playbackRate.value = rateTrim;
    src.connect(inputBus);
    const startAt = nextTime;
    const dur = buf.duration / rateTrim;
    src.start(startAt);
    nextTime = startAt + dur;
    activeSources.push({ node: src, start: startAt, end: nextTime });
  }

  function requestWakeLock() { try { if (navigator.wakeLock && navigator.wakeLock.request) navigator.wakeLock.request('screen').then(lk => { wakeLock = lk; }).catch(() => {}); } catch (_) {} }
  function releaseWakeLock() { try { if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; } } catch (_) {} }

  function connectWs() {
    if (!running) return;
    setStatus('wait', 'Menyambung...');
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const sock = new WebSocket(`${proto}//${location.host}/ws`);
    sock.binaryType = 'arraybuffer';
    ws = sock;

    sock.onopen = () => {
      if (!running) { sock.close(); return; }
      nextTime = 0; rxBytesWin = 0; rxWinStart = nowPerf();
      syncSamples = []; clockSynced = false;
      wsSend({ type: 'hello' });
      sendTune();
      // Fast 5-ping NTP burst on connect for immediate sub-millisecond clock lock
      for (let i = 0; i < 5; i++) setTimeout(sendSyncPing, i * 65);
      clearInterval(syncTimer);
      syncTimer = setInterval(() => {
        sendSyncPing();
        if (clockSynced) wsSend({ type: 'sync_report', rttMs: Math.round(lastRttMs * 10) / 10, driftMs: Math.round(lastDriftMs * 10) / 10 });
      }, 2000);
      setStatus('live', 'Live');
    };

    sock.onmessage = (ev) => {
      if (typeof ev.data === 'string') {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === 'sync_res') handleSyncRes(msg);
          else if (msg.type === 'welcome') { myClientId = msg.id || 0; }
          else if (msg.type === 'net') {
            if (engine === 'native' && typeof msg.bps === 'number') {
              nativeLiveBps = msg.bps;
              if (msg.bps > 0) {
                rxRateText = formatBps(msg.bps);
                updateFormatLabel();
              }
            }
          }
          else if (msg.type === 'config') {
            sampleRate = msg.sampleRate || 48000;
            currentDevice = msg.device || 'Default Audio';
            roomSourceChannels = msg.channels || 2;
            devName.textContent = currentDevice + ' · ' + (sampleRate / 1000).toFixed(1) + ' kHz' + (roomSourceChannels >= 4 ? ' (4ch)' : '');
            enforceQualityPolicy();
            if (running) { setStatus('live', engine === 'webrtc' ? 'Live · UDP' : (engine === 'native' ? 'Live · Stream' : 'Live · PCM')); updateMediaSession(true); }
            nextTime = 0;
          } else if (msg.type === 'sources') {
            focusPid = Number(msg.focusPid || 0);
            if (typeof msg.sampleRate === 'number' && msg.sampleRate > 0) sampleRate = msg.sampleRate;
            sourceApps = Array.isArray(msg.apps) ? msg.apps : [];
            if (msg.activeSource && typeof msg.activeSource === 'object') activeSource = msg.activeSource;
            renderSourcesUI();
          } else if (msg.type === 'room') {
            roomMode = msg.mode || 'stereo';
            roomDevices = Array.isArray(msg.devices) ? msg.devices : [];
            if (typeof msg.rearGain === 'number') roomRearGain = msg.rearGain;
            if (typeof msg.sourceChannels === 'number') roomSourceChannels = msg.sourceChannels;
            renderRoomState();
          } else if (msg.type === 'chime') {
            chimePulseUntil[msg.targetId] = nowPerf() + 900;
            if (msg.targetId === myClientId) playLocalChime(msg.label);
          } else if (msg.type === 'room_error' && msg.code === 'need_2_devices') {
            requestModeChange('surround');
          }
        } catch (_) {}
      } else if (ev.data instanceof ArrayBuffer) {
        if (ev.data.byteLength >= 33 && new DataView(ev.data, 0, 1).getUint8(0) === 0x31) {
          const bins = new Uint8Array(ev.data, 1, 32);
          let pk = 0;
          for (let i = 0; i < 32; i++) { remoteSpec[i] = bins[i]; if (bins[i] > pk) pk = bins[i]; }
          remoteSpecPeak = pk;
          remoteSpecAt = nowPerf();
          return;
        }
        playAudioFrame(ev.data);
      } else if (typeof Blob !== 'undefined' && ev.data instanceof Blob) {
        ev.data.arrayBuffer().then(buf => {
          if (buf.byteLength >= 33 && new DataView(buf, 0, 1).getUint8(0) === 0x31) {
            const bins = new Uint8Array(buf, 1, 32);
            let pk = 0;
            for (let i = 0; i < 32; i++) { remoteSpec[i] = bins[i]; if (bins[i] > pk) pk = bins[i]; }
            remoteSpecPeak = pk;
            remoteSpecAt = nowPerf();
            return;
          }
          playAudioFrame(buf);
        }).catch(() => {});
      }
    };

    sock.onclose = () => {
      if (ws === sock) ws = null;
      clearInterval(syncTimer);
      if (running) { setStatus('wait', 'Reconnect...'); clearTimeout(reconnectTimer); reconnectTimer = setTimeout(connectWs, 1000); }
      else setStatus('', 'Berhenti');
    };
    sock.onerror = () => { try { sock.close(); } catch (_) {} };
  }

  function start() {
    userStopping = false;
    running = true; playBtn.classList.add('active');
    rxBytesWin = 0; rxWinStart = nowPerf(); rxRateText = ''; lastLiveBufTxt = ''; nativeLiveBps = 0;
    rtcPrevBytes = 0; rtcPrevStatsTs = 0; rtcPrevJbDelay = 0; rtcPrevJbCount = 0;
    if (engine === 'webrtc' && SERVER_HAS_WEBRTC) {
      startWebRtcStream();
    } else if (engine === 'native' && SERVER_HAS_FFMPEG) {
      startNativeStream(false);
    } else {
      if (engine !== 'sync') engine = 'sync';
      setupAudio(true);
    }
    updateMediaSession(true); requestWakeLock(); connectWs();
    clearInterval(bgWatchdogTimer);
    bgWatchdogTimer = setInterval(() => {
      if (!running || userStopping || switchingEngine) return;
      if (audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) {
        audioCtx.resume().catch(() => {});
      }
      if (engine !== 'native' && keepAlive.paused) {
        keepAlive.loop = true;
        keepAlive.muted = false;
        keepAlive.volume = 0.45;
        keepAlive.play().then(() => { if (running) updateMediaSession(true); }).catch(() => {});
      }
    }, 1500);
    clearInterval(statsTimer);
    statsTimer = setInterval(() => {
      if (!running) {
        if (lastLiveBufTxt !== '') { lastLiveBufTxt = ''; liveBufEl.textContent = ''; }
        return;
      }
      if (engine === 'webrtc' && rtcPc && typeof rtcPc.getStats === 'function') {
        rtcPc.getStats().then(stats => {
          if (!running || engine !== 'webrtc' || !rtcPc) return;
          stats.forEach(r => {
            if (r.type === 'inbound-rtp' && (r.kind === 'audio' || r.mediaType === 'audio')) {
              const nowMs = nowPerf();
              const bytes = Number(r.bytesReceived || 0);
              if (rtcPrevStatsTs > 0 && bytes >= rtcPrevBytes) {
                const dt = (nowMs - rtcPrevStatsTs) / 1000;
                if (dt >= 0.8) {
                  const bps = ((bytes - rtcPrevBytes) * 8) / dt;
                  if (bps > 0) { rxRateText = formatBps(bps); updateFormatLabel(); }
                  rtcPrevBytes = bytes; rtcPrevStatsTs = nowMs;
                }
              } else {
                rtcPrevBytes = bytes; rtcPrevStatsTs = nowMs;
              }
              let jbMs = -1;
              if (typeof r.jitterBufferDelay === 'number' && typeof r.jitterBufferEmittedCount === 'number') {
                const dDelay = r.jitterBufferDelay - rtcPrevJbDelay;
                const dCnt = r.jitterBufferEmittedCount - rtcPrevJbCount;
                if (dCnt > 0 && dDelay >= 0) jbMs = Math.round((dDelay / dCnt) * 1000);
                rtcPrevJbDelay = r.jitterBufferDelay;
                rtcPrevJbCount = r.jitterBufferEmittedCount;
              }
              if (jbMs < 0 && typeof r.jitter === 'number') jbMs = Math.round(r.jitter * 1000);
              if (jbMs >= 0) {
                const txt = 'Live: ' + jbMs + ' ms';
                if (txt !== lastLiveBufTxt) { lastLiveBufTxt = txt; liveBufEl.textContent = txt; }
              }
            }
          });
        }).catch(() => {});
        return;
      }
      if (engine === 'native') {
        try {
          if (nativeOut.buffered && nativeOut.buffered.length > 0 && isFinite(nativeOut.currentTime)) {
            const aheadMs = Math.max(0, Math.round((nativeOut.buffered.end(nativeOut.buffered.length - 1) - nativeOut.currentTime) * 1000));
            if (isFinite(aheadMs) && aheadMs < 15000) {
              const txt = 'Live: ' + aheadMs + ' ms';
              if (txt !== lastLiveBufTxt) { lastLiveBufTxt = txt; liveBufEl.textContent = txt; }
            }
          }
        } catch (_) {}
        return;
      }
      if (!audioCtx) {
        if (lastLiveBufTxt !== '') { lastLiveBufTxt = ''; liveBufEl.textContent = ''; }
        return;
      }
      const qMs = Math.max(0, Math.round((nextTime - audioCtx.currentTime) * 1000));
      const txt = 'Live: ' + qMs + ' ms';
      if (txt !== lastLiveBufTxt) { lastLiveBufTxt = txt; liveBufEl.textContent = txt; }
      const nowMs = nowPerf(), dt = (nowMs - rxWinStart) / 1000;
      if (dt >= 1.0) {
        rxRateText = formatBps((rxBytesWin * 8) / dt);
        rxBytesWin = 0; rxWinStart = nowMs; updateFormatLabel();
      }
    }, 500);
    cancelAnimationFrame(rafId);
    if (!document.hidden && activeView === 'home') rafId = requestAnimationFrame(drawDial);
    else drawDial();
  }

  function stop() {
    userStopping = true;
    running = false; playBtn.classList.remove('active');
    clearTimeout(reconnectTimer); clearInterval(statsTimer); clearInterval(syncTimer);
    clearInterval(bgWatchdogTimer); bgWatchdogTimer = null;
    lastLiveBufTxt = ''; liveBufEl.textContent = ''; rxRateText = ''; nativeLiveBps = 0;
    remoteSpec.fill(0); remoteSpecAt = 0; remoteSpecPeak = 0;
    updateFormatLabel();
    stopWebRtcStream();
    if (ws) { try { ws.close(); } catch (_) {} ws = null; }
    for (let i = 0; i < activeSources.length; i++) { try { activeSources[i].node.stop(); } catch (_) {} }
    activeSources = [];
    try { keepAlive.pause(); } catch (_) {}
    updateMediaSession(false); releaseWakeLock();
    cancelAnimationFrame(rafId); smoothBars.fill(0); drawDial();
    setStatus('', 'Berhenti');
    setTimeout(() => { userStopping = false; }, 250);
  }

  keepAlive.addEventListener('playing', () => {
    if (running) updateMediaSession(true);
  });
  keepAlive.addEventListener('timeupdate', () => {
    if (running && audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) {
      audioCtx.resume().catch(() => {});
      nextTime = 0;
    }
  });
  keepAlive.addEventListener('pause', () => {
    if (!running || userStopping || switchingEngine || engine === 'native') return;
    if (nowPerf() - lastVisChangeAt < 1800) {
      setTimeout(() => {
        if (running && !userStopping && engine !== 'native' && keepAlive.paused) {
          keepAlive.play().catch(() => {});
          if (audioCtx && audioCtx.state !== 'running') audioCtx.resume().catch(() => {});
        }
      }, 180);
      return;
    }
    setTimeout(() => {
      if (running && !userStopping && !switchingEngine && engine !== 'native' && keepAlive.paused) {
        if (document.hidden && nowPerf() - lastVisChangeAt < 3500) {
          keepAlive.play().catch(() => {});
          return;
        }
        stop();
      }
    }, 120);
  });
  playBtn.addEventListener('click', () => running ? stop() : start());
  muteBtn.addEventListener('click', toggleMute);
  if (modePopBtn) modePopBtn.addEventListener('click', (e) => { e.stopPropagation(); togglePopMenu('mode'); });
  if (themePopBtn) themePopBtn.addEventListener('click', (e) => { e.stopPropagation(); togglePopMenu('theme'); });
  if (enginePopBtn) enginePopBtn.addEventListener('click', (e) => { e.stopPropagation(); togglePopMenu('engine'); });
  if (srcPopBtn) srcPopBtn.addEventListener('click', (e) => { e.stopPropagation(); togglePopMenu('src'); });
  [modePopMenu, themePopMenu, enginePopMenu, srcPopMenu].forEach(m => { if (m) m.addEventListener('click', (e) => e.stopPropagation()); });
  document.querySelectorAll('.pop-opt[data-mode]').forEach(b => b.addEventListener('click', () => requestModeChange(b.dataset.mode)));
  document.querySelectorAll('.pop-opt[data-engine]').forEach(b => b.addEventListener('click', () => { applyEngine(b.dataset.engine); closePopMenus(); }));
  document.querySelectorAll('.th-opt').forEach(btn => btn.addEventListener('click', () => { applyTheme(btn.dataset.theme); closePopMenus(); }));
  document.addEventListener('click', () => closePopMenus());
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closePopMenus(); });
  ['input', 'change'].forEach(evt => delaySlider.addEventListener(evt, () => applyDelay(delaySlider.value)));

  document.getElementById('eqReset').addEventListener('click', () => applyEqPreset('Flat', [0,0,0,0,0,0,0,0]));
  document.getElementById('eqResetPage').addEventListener('click', () => applyEqPreset('Flat', [0,0,0,0,0,0,0,0]));
  openEqBtn.addEventListener('click', () => navTo('eq'));
  openSurrBtn.addEventListener('click', () => { closePopMenus(); navTo('surround'); });
  document.querySelectorAll('[data-nav]').forEach(b => b.addEventListener('click', () => navTo(b.dataset.nav)));

  savePresetBtn.addEventListener('click', () => {
    const nm = presetNameInp.value.trim();
    if (!nm) { presetNameInp.focus(); return; }
    const existing = customPresets.findIndex(p => p.name.toLowerCase() === nm.toLowerCase());
    const entry = { name: nm, vals: eqGains.slice() };
    if (existing >= 0) customPresets[existing] = entry;
    else customPresets.push(entry);
    activePreset = nm;
    presetNameInp.value = '';
    saveCustomPresetsStorage();
    syncAllEqUI();
    renderPresetButtons();
  });

  autoPosBtn.addEventListener('click', () => wsSend({ type: 'auto_layout' }));
  sweepBtn.addEventListener('click', () => wsSend({ type: 'sweep' }));
  resetCamBtn.addEventListener('click', () => { camYaw = 0.28; camPitch = 0.62; });

  elevSlider.addEventListener('input', () => {
    const dev = roomDevices.find(d => d.id === selectedDevId);
    if (!dev) return;
    dev.y = Math.round(Number(elevSlider.value)) / 100;
    elevVal.textContent = dev.y < 0.38 ? 'Bawah' : (dev.y > 0.62 ? 'Atas' : 'Sejajar');
    wsSend({ type: 'set_pos', id: dev.id, x: dev.x, z: dev.z, y: dev.y });
    updateSpatialShelf();
  });

  rearGainSlider.addEventListener('input', () => {
    roomRearGain = Number(rearGainSlider.value) / 100;
    rearGainVal.textContent = Math.round(roomRearGain * 100) + '%';
    wsSend({ type: 'set_rear_gain', rearGain: roomRearGain });
  });

  document.addEventListener('visibilitychange', () => {
    lastVisChangeAt = nowPerf();
    if (document.hidden) {
      cancelAnimationFrame(rafId);
      cancelAnimationFrame(roomRafId);
      if (running) {
        setTimeout(() => {
          if (!running || userStopping) return;
          if (audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) {
            audioCtx.resume().catch(() => {});
          }
          if (engine !== 'native' && keepAlive.paused) {
            keepAlive.play().catch(() => {});
          }
        }, 150);
      }
      return;
    }
    if (running) {
      if (engine === 'sync' || (engine === 'webrtc' && rtcAudioViaWebAudio) || (engine === 'native' && !!nativeSourceNode)) {
        if (audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) { audioCtx.resume().catch(() => {}); nextTime = 0; }
        if (engine !== 'native') {
          try { keepAlive.play().catch(() => {}); } catch (_) {}
        }
      }
      if (activeView === 'home') { cancelAnimationFrame(rafId); rafId = requestAnimationFrame(drawDial); }
      sendSyncPing(); requestWakeLock();
    }
    if (activeView === 'surround') startRoomLoop();
  });

  let resizeTimer = null;
  function onViewportChange() {
    if (qGlassCtrl) qGlassCtrl.sync(true);
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      drawWoodRings();
      if (qGlassCtrl) qGlassCtrl.sync(true);
      renderVolumeUI();
    }, 90);
  }
  window.addEventListener('resize', onViewportChange);
  window.addEventListener('orientationchange', onViewportChange);

  loadCustomPresets();
  buildEqUI();
  renderPresetButtons();
  qGlassCtrl = bindGlassSegment(document.getElementById('qSeg'), QUALITY_OPTS, () => quality, applyQuality, isQualityAllowed);

  try {
    const st = localStorage.getItem('resonix_theme'); if (st) applyTheme(st);
    const se_eng = localStorage.getItem('resonix_engine_v50');
    if (se_eng) {
      if (se_eng === 'webrtc' && SERVER_HAS_WEBRTC) engine = 'webrtc';
      else if (se_eng === 'native' && SERVER_HAS_FFMPEG) engine = 'native';
      else engine = 'sync';
    }
    const sq = localStorage.getItem('resonix_quality_v30'); if (sq) quality = LEGACY_Q[sq] || sq;
    const sd = localStorage.getItem('resonix_delay_v30'); if (sd) { delaySlider.value = sd; applyDelay(sd); }
    const se = localStorage.getItem('resonix_eq8');
    const sp = localStorage.getItem('resonix_eq_preset_name');
    if (se) {
      const arr = JSON.parse(se);
      if (Array.isArray(arr) && arr.length === EQ_BANDS.length) {
        eqGains = arr.map(v => clamp(Number(v) || 0, -12, 12));
        activePreset = sp || 'Custom';
      }
    }
  } catch (_) {}

  applyDelay(delaySlider.value);
  renderSourcesUI();
  updateFormatLabel();
  renderVolumeUI();
  updateMuteIcon();
  syncAllEqUI();
  renderPresetButtons();
  renderRoomState();
  drawWoodRings();
  drawDial();
  showView((location.hash || '#home').replace('#', ''));
})();
</script>
</body>
</html>
"""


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
