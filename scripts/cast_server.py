#!/usr/bin/env python3
"""Resonix - Laptop to HP live audio bridge via QR code (100% Python stdlib)."""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import queue
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib
from typing import Dict, List, Optional, Tuple

WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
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
  [data-theme="walnut"]{
    --bg-a:#261a12;--bg-b:#120d0a;
    --deck:#1a130e;--deck-2:#241a13;--wood-trim:#5c3d26;
    --line:rgba(207,211,217,0.14);--line-strong:rgba(199,146,86,0.52);
    --ink:#ebe7df;--muted:#9e958a;--silver-hi:#eceef1;--bronze:#c79256;
    --live:#6fa87a;--wait:#c79256;--off:#72695f;
    --spec-a:#cfd3d9;--spec-b:#c79256;--shadow:rgba(0,0,0,0.58);
    --fader-track:#0e0a07;--chip:#211812;
    --ring-dark:#0d0805;--ring-light:#875a38;--bg-ring-op:0.36;
    --glass-well:rgba(10,7,5,0.64);
    --glass-bg:linear-gradient(180deg,rgba(242,243,245,0.22) 0%,rgba(199,146,86,0.16) 100%);
    --glass-pop-bg:linear-gradient(160deg,rgba(255,255,255,0.40) 0%,rgba(232,226,218,0.16) 46%,rgba(199,146,86,0.24) 100%);
    --glass-edge:rgba(242,243,245,0.34);
    --glass-ink:#f6f4ef;
  }
  [data-theme="mahogany"]{
    --bg-a:#2c1714;--bg-b:#120908;
    --deck:#1c100e;--deck-2:#291613;--wood-trim:#6a3228;
    --line:rgba(218,205,198,0.14);--line-strong:rgba(206,142,96,0.52);
    --ink:#f0e6de;--muted:#a49087;--silver-hi:#f2ece7;--bronze:#ce8e60;
    --live:#76ad82;--wait:#ce8e60;--off:#77645e;
    --spec-a:#d4ccc6;--spec-b:#ce8e60;--shadow:rgba(0,0,0,0.62);
    --fader-track:#100807;--chip:#241411;
    --ring-dark:#0f0504;--ring-light:#8a4536;--bg-ring-op:0.36;
    --glass-well:rgba(12,6,5,0.66);
    --glass-bg:linear-gradient(180deg,rgba(244,236,232,0.21) 0%,rgba(206,142,96,0.16) 100%);
    --glass-pop-bg:linear-gradient(160deg,rgba(255,248,244,0.38) 0%,rgba(234,218,210,0.16) 46%,rgba(206,142,96,0.24) 100%);
    --glass-edge:rgba(244,236,232,0.32);
    --glass-ink:#f7efe9;
  }
  [data-theme="marantz"]{
    --bg-a:#d9cfc0;--bg-b:#bfb29e;
    --deck:#e8e1d5;--deck-2:#dcd3c3;--wood-trim:#5e3e27;
    --line:rgba(52,38,26,0.16);--line-strong:rgba(138,94,50,0.55);
    --ink:#261c14;--muted:#685b4c;--silver-hi:#241a12;--bronze:#9c6b36;
    --live:#4b7d57;--wait:#9c6b36;--off:#8c8071;
    --spec-a:#5b5e63;--spec-b:#9c6b36;--shadow:rgba(38,26,15,0.26);
    --fader-track:#c7bba8;--chip:#dfd7c9;
    --ring-dark:#8d7154;--ring-light:#f8f3ea;--bg-ring-op:0.34;
    --glass-well:rgba(176,162,142,0.56);
    --glass-bg:linear-gradient(180deg,rgba(255,252,247,0.72) 0%,rgba(232,222,208,0.54) 100%);
    --glass-pop-bg:linear-gradient(160deg,rgba(255,255,255,0.82) 0%,rgba(242,235,224,0.44) 50%,rgba(196,152,102,0.28) 100%);
    --glass-edge:rgba(255,255,255,0.82);
    --glass-ink:#241a12;
  }
  [data-theme="graphite"]{
    --bg-a:#26282d;--bg-b:#111215;
    --deck:#17181b;--deck-2:#202226;--wood-trim:#6f4b30;
    --line:rgba(220,224,230,0.13);--line-strong:rgba(195,148,96,0.50);
    --ink:#eceef0;--muted:#90969e;--silver-hi:#f2f4f6;--bronze:#c39460;
    --live:#6fa87a;--wait:#c39460;--off:#686e77;
    --spec-a:#cfd4da;--spec-b:#c39460;--shadow:rgba(0,0,0,0.62);
    --fader-track:#0d0e10;--chip:#1d1f23;
    --ring-dark:#07080a;--ring-light:#60646c;--bg-ring-op:0.28;
    --glass-well:rgba(9,10,12,0.66);
    --glass-bg:linear-gradient(180deg,rgba(236,240,245,0.20) 0%,rgba(195,148,96,0.14) 100%);
    --glass-pop-bg:linear-gradient(160deg,rgba(255,255,255,0.38) 0%,rgba(216,220,226,0.16) 46%,rgba(195,148,96,0.22) 100%);
    --glass-edge:rgba(236,240,245,0.32);
    --glass-ink:#f4f5f7;
  }

  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent;margin:0;padding:0}
  button{touch-action:manipulation;font-family:inherit}
  body{
    min-height:100vh;
    min-height:100dvh;
    background:radial-gradient(ellipse at 50% 10%,var(--bg-a) 0%,var(--bg-b) 74%);
    color:var(--ink);
    font-family:Georgia,"Times New Roman",serif;
    display:flex;flex-direction:column;align-items:center;
    padding:calc(env(safe-area-inset-top,0px) + 16px) 12px calc(env(safe-area-inset-bottom,0px) + 26px);
    transition:background .3s ease,color .25s ease;
    overflow-x:hidden;
    position:relative;
  }
  .sans{font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}

  /* Blurred tree-trunk cross-section growth rings background */
  #woodBg{
    position:fixed;top:0;right:0;bottom:0;left:0;inset:0;
    width:100%;height:100%;
    pointer-events:none;z-index:0;
    -webkit-filter:blur(3.5px);filter:blur(3.5px);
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
  .deck-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px}
  .brand{font-size:19px;font-weight:700;letter-spacing:.20em;color:var(--silver-hi)}
  .status-pill{
    display:flex;align-items:center;gap:6px;padding:4px 11px;border-radius:999px;
    background:var(--chip);border:1px solid var(--line);font-size:11px;color:var(--muted);
  }
  .dot{width:7px;height:7px;border-radius:50%;background:var(--off)}
  .dot.live{background:var(--live);box-shadow:0 0 8px var(--live)}
  .dot.wait{background:var(--wait)}

  .themes{display:flex;align-items:center;gap:5px;justify-content:center;margin-bottom:8px;flex-wrap:wrap}
  .th-btn{
    display:flex;align-items:center;gap:5px;padding:4px 9px;border-radius:999px;
    border:1px solid var(--line);background:transparent;color:var(--muted);
    font-size:10px;letter-spacing:.05em;cursor:pointer;transition:all .15s ease;
  }
  .th-btn.on{border-color:var(--line-strong);color:var(--ink);background:var(--chip)}
  .swatch{width:9px;height:9px;border-radius:50%;border:1px solid rgba(255,255,255,0.28)}

  /* Hero Stage: Radial Spectrum + Wood R Button + Right Vertical Level Rail (no label) */
  .hero-stage{
    display:flex;align-items:center;justify-content:center;gap:12px;
    margin:2px auto 12px;
  }
  .dial-wrap{
    position:relative;
    width:clamp(214px,61vw,244px);height:clamp(214px,61vw,244px);
    flex-shrink:0;
    display:flex;align-items:center;justify-content:center;
  }
  #spec{
    position:absolute;top:0;right:0;bottom:0;left:0;inset:0;
    width:100%;height:100%;display:block;pointer-events:none;
  }
  .wood-btn{
    position:relative;z-index:2;
    width:clamp(112px,31vw,128px);height:clamp(112px,31vw,128px);
    border-radius:50%;border:none;background:transparent;padding:0;cursor:pointer;
    box-shadow:0 14px 32px rgba(0,0,0,0.46),0 0 0 1px rgba(255,255,255,0.06);
    transition:transform .14s ease,box-shadow .24s ease;
  }
  .wood-btn:active{transform:scale(0.95)}
  .wood-btn.active{
    box-shadow:0 14px 32px rgba(0,0,0,0.52),0 0 0 4px rgba(199,146,86,0.24),0 0 26px rgba(199,146,86,0.28);
  }
  .wood-btn svg{width:100%;height:100%;display:block;border-radius:50%}

  .vol-col{
    display:flex;flex-direction:column;align-items:center;gap:7px;
    width:44px;flex-shrink:0;
  }
  .vol-pct{
    font-size:10px;font-weight:600;color:var(--silver-hi);
    font-variant-numeric:tabular-nums;min-height:14px;line-height:14px;
    letter-spacing:.02em;
  }
  .vol-rail{
    position:relative;width:38px;height:172px;border-radius:19px;
    background:var(--glass-well);
    border:1px solid var(--line);
    box-shadow:inset 0 2px 7px rgba(0,0,0,0.34),0 1px 0 rgba(255,255,255,0.06);
    overflow:hidden;
    touch-action:none;
    -webkit-user-select:none;user-select:none;
    -webkit-touch-callout:none;
    cursor:ns-resize;
    outline:none;
    transition:transform .16s cubic-bezier(.22,1.3,.36,1),border-color .16s ease,box-shadow .16s ease;
  }
  .vol-rail.sliding{
    transform:scale(1.06,1.02);
    border-color:var(--line-strong);
    box-shadow:inset 0 2px 7px rgba(0,0,0,0.32),0 0 0 2px rgba(199,146,86,0.22),0 8px 18px rgba(0,0,0,0.32);
  }
  .vol-rail:focus-visible{border-color:var(--line-strong)}
  .vol-fill{
    position:absolute;left:0;right:0;bottom:0;height:66.67%;
    background:linear-gradient(0deg,rgba(199,146,86,0.68) 0%,rgba(222,226,232,0.48) 100%);
    pointer-events:none;
    border-radius:0 0 18px 18px;
  }
  .vol-rail.muted .vol-fill{opacity:0.22}
  .vol-unity{
    position:absolute;left:6px;right:6px;bottom:66.67%;height:1px;
    background:var(--line-strong);opacity:.65;pointer-events:none;z-index:2;
  }
  .vol-handle{
    position:absolute;left:6px;right:6px;height:5px;border-radius:999px;
    background:linear-gradient(180deg,#f5f6f8 0%,#b8bcc4 100%);
    box-shadow:0 1px 4px rgba(0,0,0,0.52);
    bottom:calc(66.67% - 2.5px);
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
    padding:11px 12px 10px;margin-bottom:10px;
    overflow:visible;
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

  /* iOS Liquid Glass Hold-Pop-Slide Segmented Controls */
  .glass-block{margin-top:10px;padding-top:9px;border-top:1px solid var(--line);overflow:visible}
  .glass-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:6px}
  .glass-title{font-size:10px;letter-spacing:.10em;text-transform:uppercase;color:var(--muted)}
  .glass-spec{font-size:10px;color:var(--silver-hi);font-weight:500;font-variant-numeric:tabular-nums;white-space:nowrap}

  .glass-seg{
    position:relative;
    display:grid;
    width:100%;
    padding:3px;
    border-radius:12px;
    background:var(--glass-well);
    border:1px solid var(--line);
    box-shadow:inset 0 1px 4px rgba(0,0,0,0.34);
    overflow:visible;
    -webkit-user-select:none;user-select:none;
    -webkit-touch-callout:none;
    touch-action:pan-y;
    cursor:pointer;
  }
  .glass-seg.cols-4{grid-template-columns:repeat(4,1fr)}
  .glass-seg.cols-3{grid-template-columns:repeat(3,1fr)}
  .glass-seg.is-popped{z-index:20}

  .glass-thumb{
    position:absolute;top:3px;bottom:3px;left:3px;
    width:calc((100% - 6px) / var(--seg-count,4));
    border-radius:9px;
    background:var(--glass-bg);
    border:1px solid var(--glass-edge);
    -webkit-backdrop-filter:blur(12px) saturate(1.4);
    backdrop-filter:blur(12px) saturate(1.4);
    box-shadow:0 3px 10px rgba(0,0,0,0.32),inset 0 1px 0 rgba(255,255,255,0.44),inset 0 -1px 0 rgba(0,0,0,0.18);
    transform-origin:center center;
    transform:translate3d(var(--tx,0px),var(--ty,0px),0) scale(var(--scx,1),var(--scy,1)) scaleX(var(--sx,1));
    transition:transform .28s cubic-bezier(.22,1.32,.36,1),background .18s ease,box-shadow .20s ease,border-color .18s ease;
    pointer-events:none;
    z-index:2;
    overflow:hidden;
  }
  .glass-thumb::before{
    content:"";position:absolute;top:-20%;left:0;right:0;height:66%;
    background:radial-gradient(ellipse 68% 90% at var(--shine-x,50%) 0%,rgba(255,255,255,0.52) 0%,rgba(255,255,255,0.10) 58%,rgba(255,255,255,0) 100%);
    pointer-events:none;
    transition:opacity .18s ease;
    opacity:0.65;
  }
  .glass-thumb.dragging{
    transition:background .16s ease,box-shadow .16s ease,border-color .16s ease;
  }
  .glass-thumb.popped{
    background:var(--glass-pop-bg);
    -webkit-backdrop-filter:blur(18px) saturate(1.9) brightness(1.16);
    backdrop-filter:blur(18px) saturate(1.9) brightness(1.16);
    border-color:rgba(255,255,255,0.74);
    box-shadow:0 12px 28px rgba(0,0,0,0.48),inset 0 1.5px 1px rgba(255,255,255,0.88),inset 0 -2px 6px rgba(255,255,255,0.20),0 0 16px rgba(236,238,241,0.22);
    z-index:6;
  }
  .glass-thumb.popped::before{opacity:1}

  .glass-opt{
    position:relative;z-index:3;
    display:flex;align-items:center;justify-content:center;
    height:32px;padding:0 4px;
    font-size:11px;font-weight:600;letter-spacing:.03em;
    color:var(--muted);white-space:nowrap;
    transition:color .14s ease,transform .16s ease;
    pointer-events:none;
  }
  .glass-opt.on{color:var(--glass-ink)}
  .glass-opt.hover{color:var(--silver-hi);transform:scale(1.07)}

  /* 12-Band Hold-then-Slide Graphic EQ (No <input>, Native Scroll Unless Held) */
  .eq-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}
  .eq-reset{
    border:1px solid var(--line);background:transparent;color:var(--muted);
    font-size:10px;letter-spacing:.08em;text-transform:uppercase;border-radius:6px;padding:3px 9px;cursor:pointer;
  }
  .eq-reset:active{color:var(--ink);border-color:var(--line-strong)}

  .eq-scroll{
    position:relative;
    overflow-x:auto;overflow-y:visible;
    -webkit-overflow-scrolling:touch;
    scrollbar-width:thin;
    scrollbar-color:rgba(199,146,86,0.28) transparent;
    padding:4px 0 6px;
  }
  .eq-scroll::-webkit-scrollbar{height:3px}
  .eq-scroll::-webkit-scrollbar-thumb{background:rgba(199,146,86,0.28);border-radius:999px}
  .eq-inner{
    position:relative;
    display:flex;align-items:stretch;
    width:480px;min-width:100%;
  }
  .eq-curve{
    position:absolute;left:0;right:0;top:18px;
    width:100%;height:124px;
    pointer-events:none;z-index:1;
  }
  .eq-band{
    flex:1 0 40px;
    display:flex;flex-direction:column;align-items:center;gap:4px;
    position:relative;z-index:2;
  }
  .eq-db{
    font-size:9.5px;color:var(--muted);font-variant-numeric:tabular-nums;
    min-height:14px;line-height:14px;
    transition:transform .14s ease,color .14s ease;
  }
  .eq-band.nonzero .eq-db{color:var(--silver-hi)}
  .eq-band.armed .eq-db{color:var(--bronze);transform:scale(1.18);font-weight:700}

  .eq-track{
    position:relative;width:32px;height:124px;
    display:flex;align-items:center;justify-content:center;
    touch-action:pan-x pan-y;
    -webkit-user-select:none;user-select:none;
    -webkit-touch-callout:none;
    cursor:ns-resize;
  }
  .eq-rail{
    position:absolute;left:50%;top:10px;bottom:10px;width:4px;
    transform:translateX(-50%);border-radius:999px;
    background:var(--fader-track);border:1px solid var(--line);
    pointer-events:none;
  }
  .eq-zero{
    position:absolute;left:7px;right:7px;top:50%;height:1px;
    background:var(--line-strong);opacity:.55;pointer-events:none;
  }
  .eq-fill{
    position:absolute;left:50%;width:3px;transform:translateX(-50%);
    top:50%;height:0px;border-radius:999px;
    background:linear-gradient(180deg,var(--spec-a) 0%,var(--bronze) 100%);
    pointer-events:none;
  }
  .eq-knob{
    position:absolute;left:50%;top:50%;
    width:18px;height:18px;border-radius:50%;
    transform:translate(-50%,-50%);
    background:radial-gradient(circle at 35% 32%,#f0f1f3 0%,#b8bcc2 55%,#6b6f76 100%);
    border:1.5px solid #3a291c;
    box-shadow:0 2px 5px rgba(0,0,0,0.46);
    pointer-events:none;
    transition:transform .14s cubic-bezier(.22,1.35,.36,1),box-shadow .14s ease,border-color .14s ease;
  }
  .eq-track.armed .eq-knob{
    transform:translate(-50%,-50%) scale(1.28);
    border-color:rgba(255,255,255,0.85);
    box-shadow:0 0 0 4px rgba(199,146,86,0.28),0 6px 14px rgba(0,0,0,0.52);
  }
  .eq-hz{font-size:9.5px;color:var(--muted);letter-spacing:.02em;margin-top:1px}

  .foot{
    border-top:1px solid var(--line);padding-top:9px;margin-top:2px;
    display:flex;flex-direction:column;gap:4px;font-size:11px;color:var(--muted);
  }
  .foot-row{display:flex;justify-content:space-between;gap:12px}
  .foot-row span:last-child{color:var(--ink);text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:236px}
</style>
</head>
<body>

<canvas id="woodBg" aria-hidden="true"></canvas>

<main class="deck">
  <header class="deck-head">
    <div class="brand">RESONIX</div>
    <div class="status-pill sans">
      <span id="dot" class="dot"></span>
      <span id="statusText">Siap</span>
    </div>
  </header>

  <nav class="themes sans" aria-label="Gaya">
    <button class="th-btn on" data-theme="walnut"><span class="swatch" style="background:linear-gradient(135deg,#6f482c,#c79256)"></span>Walnut</button>
    <button class="th-btn" data-theme="mahogany"><span class="swatch" style="background:linear-gradient(135deg,#6a2d24,#ce8e60)"></span>Mahogany</button>
    <button class="th-btn" data-theme="marantz"><span class="swatch" style="background:linear-gradient(135deg,#e8e1d5,#5e3e27)"></span>Marantz</button>
    <button class="th-btn" data-theme="graphite"><span class="swatch" style="background:linear-gradient(135deg,#3b3e45,#cfd4da)"></span>Graphite</button>
  </nav>

  <section class="hero-stage" aria-label="Spektrum dan tombol daya">
    <div class="dial-wrap">
      <canvas id="spec" width="504" height="504"></canvas>
      <button id="playBtn" class="wood-btn" aria-label="Play / Stop">
        <svg id="mainLogo" viewBox="0 0 200 200"></svg>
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

  <!-- Stabilitas / Buffer + Liquid Glass Kualitas & Mode -->
  <div class="ctrl-box sans">
    <div class="ctrl-top">
      <span class="ctrl-label">Stabilitas / Buffer</span>
      <span class="ctrl-read"><span id="delayMs">80</span> ms<span id="delayTier" class="acc">&middot; Cepat</span><span id="liveBuf" class="live-buf"></span></span>
    </div>
    <input id="delaySlider" class="hifi" type="range" min="20" max="240" step="5" value="80">
    <div class="scale">
      <span>Super Ultra</span>
      <span>Seimbang</span>
      <span>Super Stabil</span>
    </div>

    <div class="glass-block">
      <div class="glass-head">
        <span class="glass-title">Kualitas</span>
        <span id="qSpec" class="glass-spec">48.0 kHz &middot; 16-bit &middot; 1.54 Mbps</span>
      </div>
      <div id="qSeg" class="glass-seg cols-4" style="--seg-count:4" role="radiogroup" aria-label="Kualitas audio">
        <div class="glass-thumb"></div>
        <span class="glass-opt" data-q="low">Low</span>
        <span class="glass-opt" data-q="std">Std</span>
        <span class="glass-opt on" data-q="cd">CD</span>
        <span class="glass-opt" data-q="hires">Hi-Res</span>
      </div>
    </div>

    <div class="glass-block">
      <div class="glass-head">
        <span class="glass-title">Mode</span>
      </div>
      <div id="mSeg" class="glass-seg cols-3" style="--seg-count:3" role="radiogroup" aria-label="Mode suara">
        <div class="glass-thumb"></div>
        <span class="glass-opt" data-mode="mono">Mono</span>
        <span class="glass-opt on" data-mode="stereo">Stereo</span>
        <span class="glass-opt" data-mode="super">Super Stereo</span>
      </div>
    </div>

    <div class="glass-block">
      <div class="glass-head">
        <span class="glass-title">Speaker</span>
        <span id="chBadge" class="glass-spec">L + R</span>
      </div>
      <div id="cSeg" class="glass-seg cols-3" style="--seg-count:3" role="radiogroup" aria-label="Posisi speaker HP">
        <div class="glass-thumb"></div>
        <span class="glass-opt" data-ch="left">Kiri &middot; L</span>
        <span class="glass-opt on" data-ch="both">L + R</span>
        <span class="glass-opt" data-ch="right">Kanan &middot; R</span>
      </div>
    </div>
  </div>

  <!-- 12-Band Graphic EQ (Hold-then-Slide Only) -->
  <div class="ctrl-box sans">
    <div class="eq-head">
      <span class="ctrl-label" style="font-size:11px">Equalizer</span>
      <button id="eqReset" class="eq-reset">Reset</button>
    </div>
    <div id="eqScroll" class="eq-scroll">
      <div id="eqInner" class="eq-inner">
        <svg id="eqCurve" class="eq-curve" viewBox="0 0 480 124" preserveAspectRatio="none"></svg>
      </div>
    </div>
  </div>

  <footer class="foot sans">
    <div class="foot-row"><span>Sumber</span><span id="devName">Menunggu koneksi</span></div>
    <div class="foot-row"><span>Format</span><span id="fmtInfo">CD &middot; 48.0 kHz &middot; 16-bit &middot; 1.54 Mbps</span></div>
    <div class="foot-row"><span>Pendengar</span><span id="listenerCnt">-</span></div>
  </footer>
</main>

<!-- Hidden native media anchors for iOS Dynamic Island / Chrome Notification / Samsung Now Bar -->
<audio id="mediaOut" playsinline webkit-playsinline autoplay style="display:none"></audio>
<audio id="keepAlive" src="/keepalive.wav" playsinline webkit-playsinline loop preload="auto" style="display:none"></audio>

<script>
(() => {
  const WAVE_PATHS = [
    { d: 'M67.5,63 C82,86 82,114 67.5,137', g: 'sl', w: 6.6 },
    { d: 'M104,66 C129.5,63 136.5,78.5 128.5,91 C124,97 114,98.5 107,98.5', g: 'sl', w: 6.4 },
    { d: 'M106.5,107 C116,112 123,122 130.5,135.5', g: 'pw', w: 6.2 },
  ];

  function medallionInner(uid) {
    const sh = WAVE_PATHS.map(p => '<path d="' + p.d + '" stroke-width="' + (p.w + 0.6).toFixed(1) + '"/>').join('')
      + '<circle cx="90.5" cy="84.5" r="4.2" fill="#140b06" stroke="none"/>'
      + '<polygon points="87.0,109.5 97.5,126.5 82.5,116.5 87.5,115.2" fill="#140b06" stroke="none"/>';
    const fg = WAVE_PATHS.map(p => '<path d="' + p.d + '" stroke="url(#' + p.g + uid + ')" stroke-width="' + p.w.toFixed(1) + '"/>').join('')
      + '<circle cx="90.5" cy="84.5" r="4.2" fill="url(#ch' + uid + ')" stroke="none"/>'
      + '<polygon points="87.0,109.5 97.5,126.5 82.5,116.5 87.5,115.2" fill="url(#ch' + uid + ')" stroke="none"/>';
    return (
      '<defs>' +
        '<radialGradient id="bz' + uid + '" cx="28%" cy="22%" r="78%">' +
          '<stop offset="0%" stop-color="#e9ebee"/><stop offset="42%" stop-color="#9ca0a7"/>' +
          '<stop offset="78%" stop-color="#5d6066"/><stop offset="100%" stop-color="#c9ccd1"/>' +
        '</radialGradient>' +
        '<radialGradient id="wd' + uid + '" cx="34%" cy="28%" r="74%">' +
          '<stop offset="0%" stop-color="#6b472d"/><stop offset="56%" stop-color="#3f2718"/>' +
          '<stop offset="100%" stop-color="#22150d"/>' +
        '</radialGradient>' +
        '<linearGradient id="sl' + uid + '" x1="0%" y1="0%" x2="80%" y2="100%">' +
          '<stop offset="0%" stop-color="#f2f3f5"/><stop offset="58%" stop-color="#cfd3d8"/>' +
          '<stop offset="100%" stop-color="#9fa4ac"/>' +
        '</linearGradient>' +
        '<linearGradient id="pw' + uid + '" x1="0%" y1="0%" x2="80%" y2="100%">' +
          '<stop offset="0%" stop-color="#d8d4cc"/><stop offset="100%" stop-color="#9e9990"/>' +
        '</linearGradient>' +
        '<linearGradient id="ch' + uid + '" x1="0%" y1="0%" x2="100%" y2="100%">' +
          '<stop offset="0%" stop-color="#e6c496"/><stop offset="100%" stop-color="#b9864e"/>' +
        '</linearGradient>' +
        '<linearGradient id="br' + uid + '" x1="0%" y1="0%" x2="100%" y2="100%">' +
          '<stop offset="0%" stop-color="#d2a06c"/><stop offset="100%" stop-color="#9e6d3d"/>' +
        '</linearGradient>' +
        '<clipPath id="cl' + uid + '"><circle cx="100" cy="100" r="82"/></clipPath>' +
      '</defs>' +
      '<circle cx="100" cy="100" r="97" fill="url(#bz' + uid + ')"/>' +
      '<circle cx="100" cy="100" r="84" fill="#170f0a"/>' +
      '<circle cx="100" cy="100" r="82" fill="url(#wd' + uid + ')"/>' +
      '<g clip-path="url(#cl' + uid + ')" fill="none" stroke-linecap="round" opacity="0.44">' +
        '<ellipse cx="96" cy="96" rx="68" ry="62" stroke="#1e1109" stroke-width="3.6"/>' +
        '<ellipse cx="96" cy="96" rx="54" ry="49" stroke="#855a3b" stroke-width="2.1"/>' +
        '<ellipse cx="96" cy="96" rx="40" ry="36" stroke="#1c1009" stroke-width="3.0"/>' +
        '<ellipse cx="96" cy="96" rx="26" ry="23" stroke="#7f5639" stroke-width="1.8"/>' +
        '<ellipse cx="96" cy="96" rx="13" ry="11" stroke="#1f120a" stroke-width="2.0"/>' +
      '</g>' +
      '<g transform="translate(1.4,2.6)" fill="none" stroke="#140b06" stroke-linecap="round" stroke-linejoin="round" opacity="0.62">' + sh + '</g>' +
      '<g fill="none" stroke-linecap="round" stroke-linejoin="round">' + fg + '</g>'
    );
  }
  document.getElementById('mainLogo').innerHTML = medallionInner('m');

  const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent) ||
                (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

  const EQ_BANDS = [
    { freq: 32,    label: '32',  type: 'lowshelf',  q: 1.0 },
    { freq: 64,    label: '64',  type: 'peaking',   q: 1.4 },
    { freq: 125,   label: '125', type: 'peaking',   q: 1.4 },
    { freq: 250,   label: '250', type: 'peaking',   q: 1.4 },
    { freq: 500,   label: '500', type: 'peaking',   q: 1.4 },
    { freq: 1000,  label: '1k',  type: 'peaking',   q: 1.4 },
    { freq: 2000,  label: '2k',  type: 'peaking',   q: 1.4 },
    { freq: 4000,  label: '4k',  type: 'peaking',   q: 1.5 },
    { freq: 6000,  label: '6k',  type: 'peaking',   q: 1.8 },
    { freq: 8000,  label: '8k',  type: 'peaking',   q: 1.8 },
    { freq: 12000, label: '12k', type: 'peaking',   q: 1.6 },
    { freq: 16000, label: '16k', type: 'highshelf', q: 1.0 },
  ];

  const QUALITY_OPTS = ['low', 'std', 'cd', 'hires'];
  const MODE_OPTS = ['mono', 'stereo', 'super'];
  const CH_OPTS = ['left', 'both', 'right'];
  const CH_LABELS = { left: 'Kiri (L)', both: 'L + R', right: 'Kanan (R)' };
  const LEGACY_Q = { sd: 'std', hd: 'hires' };
  const QUALITY_INFO = {
    low:   { name: 'Low',    div: 3, bits: '16-bit',       nom: '512 kbps' },
    std:   { name: 'Std',    div: 2, bits: '16-bit',       nom: '768 kbps' },
    cd:    { name: 'CD',     div: 1, bits: '16-bit',       nom: '1.54 Mbps' },
    hires: { name: 'Hi-Res', div: 1, bits: '32-bit float', nom: '3.07 Mbps' },
  };

  function delayTierName(ms) {
    if (ms <= 45)  return 'Super Ultra';
    if (ms <= 85)  return 'Cepat';
    if (ms <= 140) return 'Seimbang';
    if (ms <= 190) return 'Stabil';
    return 'Super Stabil';
  }

  function vibe(ms) {
    try { if (navigator.vibrate) navigator.vibrate(ms); } catch (_) {}
  }

  const root = document.documentElement;
  const woodBg = document.getElementById('woodBg');
  const playBtn = document.getElementById('playBtn');
  const dot = document.getElementById('dot');
  const statusText = document.getElementById('statusText');
  const devName = document.getElementById('devName');
  const fmtInfo = document.getElementById('fmtInfo');
  const qSpec = document.getElementById('qSpec');
  const chBadge = document.getElementById('chBadge');
  const listenerCnt = document.getElementById('listenerCnt');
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
  const eqInner = document.getElementById('eqInner');
  const eqCurve = document.getElementById('eqCurve');
  const eqReset = document.getElementById('eqReset');
  const canvas = document.getElementById('spec');
  const ctx2d = canvas.getContext('2d');
  const mediaOut = document.getElementById('mediaOut');
  const keepAlive = document.getElementById('keepAlive');

  let running = false;
  let muted = false;
  let volumePct = 100;
  let lastVolume = 100;
  let quality = 'cd';
  let spatialMode = 'stereo';
  let channel = 'both';
  let bufferMs = Number(delaySlider.value) || 80;
  let targetDelay = bufferMs / 1000;
  let eqGains = new Array(EQ_BANDS.length).fill(0);
  let currentDevice = 'Laptop Audio';
  let sampleRate = 48000;

  let ws = null;
  let reconnectTimer = null;
  let wakeLock = null;
  let rafId = 0;
  let statsTimer = null;
  let rxBytesWin = 0;
  let rxWinStart = 0;
  let rxRateText = '';

  // Web Audio graph
  let audioCtx = null;
  let inputBus = null;
  let mLL = null, mLR = null, mRL = null, mRR = null;
  let haasGain = null;
  let eqNodes = [];
  let limiter = null;
  let gainNode = null;
  let analyser = null;
  let freqData = null;
  let mediaStreamDest = null;
  let usingMediaStream = false;

  let nextTime = 0;
  let activeSources = [];

  const BARS = 64;
  const smoothBars = new Float32Array(BARS);

  function getCssVar(name) {
    return getComputedStyle(root).getPropertyValue(name).trim();
  }

  // ---- Blurred Tree Cross-Section Growth-Ring Background ----
  function drawWoodRings() {
    if (!woodBg) return;
    const vw = Math.max(320, window.innerWidth || 360);
    const vh = Math.max(480, window.innerHeight || 640);
    const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    const cw = Math.round(vw * dpr);
    const ch = Math.round(vh * dpr);
    if (woodBg.width !== cw || woodBg.height !== ch) {
      woodBg.width = cw;
      woodBg.height = ch;
    }
    const g = woodBg.getContext('2d');
    if (!g) return;
    g.save();
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, vw, vh);

    const dark = getCssVar('--ring-dark') || '#0d0805';
    const light = getCssVar('--ring-light') || '#875a38';

    function drawWhorl(cx, cy, maxR, count, seed, alphaScale) {
      // Subtle radial wood rays
      g.strokeStyle = light;
      g.lineWidth = 0.8;
      for (let k = 0; k < 28; k++) {
        const ang = (k / 28) * Math.PI * 2 + seed * 0.3;
        g.globalAlpha = alphaScale * (0.06 + 0.04 * Math.sin(k * 1.9 + seed));
        g.beginPath();
        g.moveTo(cx + Math.cos(ang) * 8, cy + Math.sin(ang) * 8);
        g.lineTo(cx + Math.cos(ang) * maxR, cy + Math.sin(ang) * maxR);
        g.stroke();
      }
      // Organic non-uniform concentric growth rings
      let rad = 9;
      for (let i = 0; i < count && rad < maxR; i++) {
        const step = 10 + 7.5 * (0.5 + 0.5 * Math.sin(i * 0.72 + seed)) + i * 0.36;
        rad += step;
        const steps = 120;
        g.beginPath();
        for (let s = 0; s <= steps; s++) {
          const th = (s / steps) * Math.PI * 2;
          const warp =
            1.0
            + 0.055 * Math.sin(2 * th + seed + i * 0.03)
            + 0.034 * Math.cos(3 * th - seed * 0.7 + i * 0.04)
            + 0.018 * Math.sin(5 * th + i * 0.06)
            + 0.010 * Math.cos(7 * th - i * 0.05);
          const rr = rad * warp;
          const x = cx + Math.cos(th) * rr * 1.06;
          const y = cy + Math.sin(th) * rr * 0.96;
          if (s === 0) g.moveTo(x, y);
          else g.lineTo(x, y);
        }
        g.closePath();
        const isDark = (i % 2 === 0);
        g.strokeStyle = isDark ? dark : light;
        g.lineWidth = isDark ? (2.2 + (i % 3) * 0.65) : (1.1 + (i % 2) * 0.55);
        g.globalAlpha = alphaScale * (isDark ? 0.64 : 0.36);
        g.stroke();
      }
      // Soft tree pith heartwood dot
      g.fillStyle = dark;
      g.globalAlpha = alphaScale * 0.45;
      g.beginPath();
      g.arc(cx, cy, 7.5, 0, Math.PI * 2);
      g.fill();
    }

    const diag = Math.hypot(vw, vh);
    drawWhorl(vw * 0.42, vh * 0.27, diag * 0.88, 40, 0.4, 1.0);
    drawWhorl(vw * 0.92, vh * 0.88, diag * 0.42, 20, 2.3, 0.62);
    g.restore();
  }

  function applyTheme(name) {
    const allowed = ['walnut', 'mahogany', 'marantz', 'graphite'];
    const th = allowed.includes(name) ? name : 'walnut';
    root.setAttribute('data-theme', th);
    document.querySelectorAll('.th-btn').forEach(b => b.classList.toggle('on', b.dataset.theme === th));
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute('content', th === 'marantz' ? '#d9cfc0' : th === 'mahogany' ? '#1c100e' : th === 'graphite' ? '#17181b' : '#17110d');
    }
    try { localStorage.setItem('resonix_theme', th); } catch (_) {}
    drawWoodRings();
    drawDial();
  }

  function setStatus(mode, text) {
    const cls = mode === 'live' ? 'live' : mode === 'wait' ? 'wait' : '';
    dot.className = 'dot ' + cls;
    statusText.textContent = text;
  }

  function updateFormatLabel() {
    const info = QUALITY_INFO[quality] || QUALITY_INFO.cd;
    const effKhz = (sampleRate / info.div / 1000).toFixed(1);
    const rateStr = (running && rxRateText) ? rxRateText : info.nom;
    const spec = effKhz + ' kHz · ' + info.bits + ' · ' + rateStr;
    qSpec.textContent = spec;
    fmtInfo.textContent = info.name + ' · ' + spec;
  }

  function renderListeners(count, chCounts) {
    if (typeof count !== 'number') return;
    if (chCounts && (chCounts.left > 0 || chCounts.right > 0)) {
      listenerCnt.textContent = count + ' (L:' + chCounts.left + ' · R:' + chCounts.right + ')';
    } else {
      listenerCnt.textContent = String(count);
    }
  }

  function sendTune() {
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: 'tune', bufferMs: bufferMs, quality: quality, channel: channel }));
      } catch (_) {}
    }
  }

  function applyDelay(ms) {
    const v = Math.max(20, Math.min(240, Math.round(Number(ms))));
    bufferMs = v;
    targetDelay = v / 1000;
    delayMsEl.textContent = String(v);
    delayTierEl.textContent = ' · ' + delayTierName(v);
    try { localStorage.setItem('resonix_delay', String(v)); } catch (_) {}

    if (audioCtx && running) {
      const now = audioCtx.currentTime;
      const maxEnd = now + targetDelay + 0.04;
      const kept = [];
      for (let i = 0; i < activeSources.length; i++) {
        const entry = activeSources[i];
        if (entry.end <= now) continue;
        if (entry.start > maxEnd) {
          try { entry.node.stop(); } catch (_) {}
        } else {
          kept.push(entry);
        }
      }
      activeSources = kept;
      if (nextTime > maxEnd || nextTime < now + 0.006) {
        nextTime = now + targetDelay;
      }
    }
    sendTune();
  }

  function applyLimiterForQuality() {
    if (!limiter || !audioCtx) return;
    const t = audioCtx.currentTime;
    if (quality === 'hires') {
      // Transparent peak-only protection preserves full Hi-Res dynamic range
      limiter.threshold.setTargetAtTime(-0.5, t, 0.02);
      limiter.knee.setTargetAtTime(2, t, 0.02);
      limiter.ratio.setTargetAtTime(12, t, 0.02);
    } else {
      limiter.threshold.setTargetAtTime(-2.0, t, 0.02);
      limiter.knee.setTargetAtTime(8, t, 0.02);
      limiter.ratio.setTargetAtTime(6, t, 0.02);
    }
  }

  let qGlassCtrl = null;
  let mGlassCtrl = null;
  let cGlassCtrl = null;

  function applyQuality(q) {
    q = LEGACY_Q[q] || q;
    if (!QUALITY_INFO[q]) q = 'cd';
    quality = q;
    document.querySelectorAll('[data-q]').forEach(el => el.classList.toggle('on', el.dataset.q === q));
    if (qGlassCtrl) qGlassCtrl.sync();
    applyLimiterForQuality();
    updateFormatLabel();
    try { localStorage.setItem('resonix_quality', q); } catch (_) {}
    sendTune();
  }

  function applyAudioMatrix() {
    if (!audioCtx || !mLL) return;
    const t = audioCtx.currentTime;
    const tc = 0.015;
    if (channel === 'left') {
      // Discrete Left speaker (true 2-phone stereo/surround, zero Right crosstalk)
      mLL.gain.setTargetAtTime(1.0, t, tc);
      mLR.gain.setTargetAtTime(0.0, t, tc);
      mRL.gain.setTargetAtTime(1.0, t, tc);
      mRR.gain.setTargetAtTime(0.0, t, tc);
      haasGain.gain.setTargetAtTime(0.0, t, tc);
      return;
    }
    if (channel === 'right') {
      // Discrete Right speaker (true 2-phone stereo/surround, zero Left crosstalk)
      mLL.gain.setTargetAtTime(0.0, t, tc);
      mLR.gain.setTargetAtTime(1.0, t, tc);
      mRL.gain.setTargetAtTime(0.0, t, tc);
      mRR.gain.setTargetAtTime(1.0, t, tc);
      haasGain.gain.setTargetAtTime(0.0, t, tc);
      return;
    }
    if (spatialMode === 'mono') {
      mLL.gain.setTargetAtTime(0.5, t, tc);
      mLR.gain.setTargetAtTime(0.5, t, tc);
      mRL.gain.setTargetAtTime(0.5, t, tc);
      mRR.gain.setTargetAtTime(0.5, t, tc);
      haasGain.gain.setTargetAtTime(0.0, t, tc);
    } else if (spatialMode === 'stereo') {
      mLL.gain.setTargetAtTime(1.0, t, tc);
      mLR.gain.setTargetAtTime(0.0, t, tc);
      mRL.gain.setTargetAtTime(0.0, t, tc);
      mRR.gain.setTargetAtTime(1.0, t, tc);
      haasGain.gain.setTargetAtTime(0.0, t, tc);
    } else {
      mLL.gain.setTargetAtTime(1.405, t, tc);
      mLR.gain.setTargetAtTime(-0.545, t, tc);
      mRL.gain.setTargetAtTime(-0.545, t, tc);
      mRR.gain.setTargetAtTime(1.405, t, tc);
      haasGain.gain.setTargetAtTime(0.24, t, tc);
    }
  }

  function applySpatialMode(mode) {
    if (!MODE_OPTS.includes(mode)) mode = 'stereo';
    spatialMode = mode;
    document.querySelectorAll('[data-mode]').forEach(el => el.classList.toggle('on', el.dataset.mode === mode));
    if (mGlassCtrl) mGlassCtrl.sync();
    try { localStorage.setItem('resonix_mode', mode); } catch (_) {}
    applyAudioMatrix();
  }

  function applyChannel(ch) {
    if (!CH_OPTS.includes(ch)) ch = 'both';
    channel = ch;
    document.querySelectorAll('[data-ch]').forEach(el => el.classList.toggle('on', el.dataset.ch === ch));
    if (chBadge) chBadge.textContent = CH_LABELS[ch] || 'L + R';
    if (cGlassCtrl) cGlassCtrl.sync();
    try { localStorage.setItem('resonix_channel', ch); } catch (_) {}
    applyAudioMatrix();
    sendTune();
  }

  // ---- iOS Liquid Glass Hold-Pop-Slide Segmented Control ----
  function bindGlassSegment(segEl, values, getValue, onCommit) {
    const thumb = segEl.querySelector('.glass-thumb');
    const items = Array.from(segEl.querySelectorAll('.glass-opt'));
    const count = values.length;
    let holdTimer = null;
    let pulseTimer = null;
    let popped = false;
    let activeInput = null; // 'touch' | 'mouse' | null
    let startX = 0, startY = 0, lastX = 0;
    let hoverIdx = Math.max(0, values.indexOf(getValue()));
    let curTx = 0;

    function metrics() {
      const innerW = Math.max(1, segEl.clientWidth - 6);
      const segW = innerW / count;
      return { innerW, segW, maxTx: Math.max(0, innerW - segW) };
    }

    function applyThumb(tx, ty, scx, scy, sx, shinePct) {
      curTx = tx;
      thumb.style.setProperty('--tx', tx.toFixed(1) + 'px');
      thumb.style.setProperty('--ty', ty.toFixed(1) + 'px');
      thumb.style.setProperty('--scx', String(scx));
      thumb.style.setProperty('--scy', String(scy));
      thumb.style.setProperty('--sx', String(sx));
      if (typeof shinePct === 'number') {
        thumb.style.setProperty('--shine-x', shinePct.toFixed(1) + '%');
      }
    }

    function clearHover() {
      items.forEach(el => el.classList.remove('hover'));
    }

    function sync() {
      if (popped) return;
      const idx = Math.max(0, values.indexOf(getValue()));
      hoverIdx = idx;
      const { segW } = metrics();
      clearHover();
      applyThumb(idx * segW, 0, 1, 1, 1, 50);
    }

    function movePopped(clientX) {
      const rect = segEl.getBoundingClientRect();
      const { innerW, segW, maxTx } = metrics();
      const relX = clientX - rect.left - 3;
      const tx = Math.max(0, Math.min(maxTx, relX - segW / 2));
      const vel = Math.min(0.08, Math.abs(clientX - lastX) * 0.005);
      lastX = clientX;
      const shine = Math.max(10, Math.min(90, (relX / innerW) * 100));
      applyThumb(tx, -2, 1.13, 1.26, 1 + vel, shine);

      const newIdx = Math.max(0, Math.min(count - 1, Math.floor(relX / segW)));
      if (newIdx !== hoverIdx) {
        hoverIdx = newIdx;
        vibe(6);
      }
      items.forEach((el, i) => el.classList.toggle('hover', i === hoverIdx));
    }

    function endInteraction(shouldCommit) {
      clearTimeout(holdTimer);
      holdTimer = null;
      if (!activeInput) return;
      const wasPopped = popped;
      popped = false;
      activeInput = null;
      thumb.classList.remove('dragging', 'popped');
      segEl.classList.remove('is-popped');
      clearHover();

      if (wasPopped && shouldCommit) {
        const chosen = values[hoverIdx];
        const { segW } = metrics();
        applyThumb(hoverIdx * segW, 0, 1, 1, 1, 50);
        if (chosen !== getValue()) onCommit(chosen);
      } else if (!wasPopped && shouldCommit) {
        // Quick tap does NOT change option; subtle tactile bounce only
        const idx = Math.max(0, values.indexOf(getValue()));
        const { segW } = metrics();
        applyThumb(idx * segW, 0, 1.05, 1.08, 1, 50);
        clearTimeout(pulseTimer);
        pulseTimer = setTimeout(sync, 130);
      } else {
        sync();
      }
    }

    function begin(kind, clientX, clientY) {
      if (activeInput) return;
      activeInput = kind;
      startX = lastX = clientX;
      startY = clientY;
      hoverIdx = Math.max(0, values.indexOf(getValue()));
      clearTimeout(holdTimer);
      holdTimer = setTimeout(() => {
        popped = true;
        thumb.classList.add('popped', 'dragging');
        segEl.classList.add('is-popped');
        vibe(10);
        movePopped(lastX);
      }, 135);
    }

    segEl.addEventListener('contextmenu', e => e.preventDefault());

    segEl.addEventListener('touchstart', e => {
      if (e.touches.length !== 1) return;
      const t = e.touches[0];
      begin('touch', t.clientX, t.clientY);
    }, { passive: true });

    segEl.addEventListener('touchmove', e => {
      if (activeInput !== 'touch' || e.touches.length !== 1) return;
      const t = e.touches[0];
      if (!popped) {
        const dx = Math.abs(t.clientX - startX);
        const dy = Math.abs(t.clientY - startY);
        if (dy > 8 || dx > 10) {
          endInteraction(false);
        }
        return;
      }
      e.preventDefault();
      movePopped(t.clientX);
    }, { passive: false });

    segEl.addEventListener('touchend', () => {
      if (activeInput === 'touch') endInteraction(true);
    });
    segEl.addEventListener('touchcancel', () => {
      if (activeInput === 'touch') endInteraction(false);
    });

    segEl.addEventListener('mousedown', e => {
      if (e.button !== 0) return;
      begin('mouse', e.clientX, e.clientY);
    });
    window.addEventListener('mousemove', e => {
      if (activeInput !== 'mouse') return;
      if (!popped) {
        if (Math.abs(e.clientY - startY) > 10) endInteraction(false);
        else lastX = e.clientX;
        return;
      }
      movePopped(e.clientX);
    });
    window.addEventListener('mouseup', () => {
      if (activeInput === 'mouse') endInteraction(true);
    });
    window.addEventListener('blur', () => endInteraction(false));

    sync();
    return { sync };
  }

  // ---- Right-Side Vertical Level Rail (Relative Drag, No Label) ----
  function renderVolumeUI() {
    const pct = Math.max(0, Math.min(150, volumePct));
    const ratio = (pct / 150) * 100;
    volVal.textContent = pct + '%';
    volFill.style.height = ratio.toFixed(2) + '%';
    const railH = volRail.clientHeight || 172;
    const handlePx = Math.max(8, Math.min(railH - 12, (pct / 150) * (railH - 12) + 6));
    volHandle.style.bottom = (handlePx - 2.5).toFixed(1) + 'px';
    volRail.classList.toggle('muted', muted || pct === 0);
    volRail.setAttribute('aria-valuenow', String(pct));
  }

  function setVolume(valPct) {
    const v = Math.max(0, Math.min(150, Math.round(Number(valPct))));
    volumePct = v;
    if (v > 0) {
      lastVolume = v;
      if (muted) {
        muted = false;
        muteBtn.classList.remove('muted');
      }
    }
    renderVolumeUI();
    updateMuteIcon();
    if (gainNode && audioCtx) {
      gainNode.gain.setTargetAtTime(muted ? 0 : (v / 100), audioCtx.currentTime, 0.012);
    }
  }

  function updateMuteIcon() {
    const isSilenced = muted || volumePct === 0;
    muteIcon.innerHTML = isSilenced
      ? '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/>'
      : '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>';
  }

  function toggleMute() {
    muted = !muted;
    muteBtn.classList.toggle('muted', muted);
    if (!muted && volumePct === 0) setVolume(lastVolume || 100);
    renderVolumeUI();
    updateMuteIcon();
    if (gainNode && audioCtx) {
      gainNode.gain.setTargetAtTime(muted ? 0 : (volumePct / 100), audioCtx.currentTime, 0.012);
    }
  }

  (() => {
    let input = null;
    let armed = false;
    let timer = null;
    let startY = 0;
    let startVol = 100;

    function begin(kind, y) {
      if (input) return;
      input = kind;
      armed = false;
      startY = y;
      startVol = volumePct;
      clearTimeout(timer);
      timer = setTimeout(() => {
        armed = true;
        volRail.classList.add('sliding');
      }, 100);
    }

    function move(y) {
      if (!input) return;
      const dy = y - startY;
      if (!armed) {
        if (Math.abs(dy) > 4) {
          clearTimeout(timer);
          armed = true;
          volRail.classList.add('sliding');
        } else {
          return;
        }
      }
      const h = Math.max(80, volRail.clientHeight || 172);
      const next = startVol + (-dy / h) * 150;
      setVolume(next);
    }

    function end() {
      clearTimeout(timer);
      timer = null;
      input = null;
      armed = false;
      volRail.classList.remove('sliding');
    }

    volRail.addEventListener('contextmenu', e => e.preventDefault());
    volRail.addEventListener('touchstart', e => {
      if (e.touches.length !== 1) return;
      begin('touch', e.touches[0].clientY);
    }, { passive: true });
    volRail.addEventListener('touchmove', e => {
      if (input !== 'touch' || e.touches.length !== 1) return;
      e.preventDefault();
      move(e.touches[0].clientY);
    }, { passive: false });
    volRail.addEventListener('touchend', end);
    volRail.addEventListener('touchcancel', end);

    volRail.addEventListener('mousedown', e => {
      if (e.button !== 0) return;
      e.preventDefault();
      begin('mouse', e.clientY);
    });
    window.addEventListener('mousemove', e => {
      if (input === 'mouse') move(e.clientY);
    });
    window.addEventListener('mouseup', () => {
      if (input === 'mouse') end();
    });
    volRail.addEventListener('keydown', e => {
      if (e.key === 'ArrowUp' || e.key === 'ArrowRight') { e.preventDefault(); setVolume(volumePct + 5); }
      else if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') { e.preventDefault(); setVolume(volumePct - 5); }
    });
  })();

  // ---- 12-Band Hold-then-Slide Graphic EQ (No <input>, Auto-Scroll Otherwise) ----
  const eqBandEls = [];
  const eqTrackEls = [];
  const eqDbEls = [];
  const eqFillEls = [];
  const eqKnobEls = [];

  function formatDb(v) {
    const n = Number(v);
    if (Math.abs(n) < 0.05) return '0';
    return (n > 0 ? '+' : '') + (Number.isInteger(n) ? String(n) : n.toFixed(1));
  }

  function updateEqCurve() {
    const pts = [];
    const totalW = 480;
    const step = totalW / EQ_BANDS.length;
    const trackH = 124;
    const padY = 12;
    const usable = trackH - padY * 2;
    for (let i = 0; i < EQ_BANDS.length; i++) {
      const x = i * step + step / 2;
      const y = padY + ((12 - eqGains[i]) / 24) * usable;
      pts.push({ x, y });
    }
    let d = 'M' + pts[0].x.toFixed(1) + ',' + pts[0].y.toFixed(1);
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[Math.max(0, i - 1)];
      const p1 = pts[i];
      const p2 = pts[i + 1];
      const p3 = pts[Math.min(pts.length - 1, i + 2)];
      const c1x = p1.x + (p2.x - p0.x) / 6;
      const c1y = p1.y + (p2.y - p0.y) / 6;
      const c2x = p2.x - (p3.x - p1.x) / 6;
      const c2y = p2.y - (p3.y - p1.y) / 6;
      d += ' C' + c1x.toFixed(1) + ',' + c1y.toFixed(1) + ' ' + c2x.toFixed(1) + ',' + c2y.toFixed(1) + ' ' + p2.x.toFixed(1) + ',' + p2.y.toFixed(1);
    }
    const area = d + ' L' + pts[pts.length - 1].x.toFixed(1) + ',' + (trackH / 2) + ' L' + pts[0].x.toFixed(1) + ',' + (trackH / 2) + ' Z';
    const bronze = getCssVar('--bronze') || '#c79256';
    eqCurve.innerHTML =
      '<path d="' + area + '" fill="' + bronze + '" opacity="0.10"/>' +
      '<path d="' + d + '" fill="none" stroke="' + bronze + '" stroke-width="1.8" opacity="0.62" stroke-linecap="round"/>';
  }

  function applyEqBand(idx, valDb) {
    let v = Math.max(-12, Math.min(12, Math.round(Number(valDb) * 2) / 2));
    if (Math.abs(v) <= 0.45) v = 0;
    eqGains[idx] = v;

    eqDbEls[idx].textContent = formatDb(v);
    eqBandEls[idx].classList.toggle('nonzero', v !== 0);

    const trackH = 124;
    const padY = 12;
    const usable = trackH - padY * 2;
    const y = padY + ((12 - v) / 24) * usable;
    const mid = trackH / 2;
    eqKnobEls[idx].style.top = y.toFixed(1) + 'px';
    if (v >= 0) {
      eqFillEls[idx].style.top = y.toFixed(1) + 'px';
      eqFillEls[idx].style.height = Math.max(0, mid - y).toFixed(1) + 'px';
    } else {
      eqFillEls[idx].style.top = mid.toFixed(1) + 'px';
      eqFillEls[idx].style.height = Math.max(0, y - mid).toFixed(1) + 'px';
    }

    if (eqNodes[idx] && audioCtx) {
      eqNodes[idx].gain.setTargetAtTime(v, audioCtx.currentTime, 0.012);
    }
    updateEqCurve();
    try { localStorage.setItem('resonix_eq12', JSON.stringify(eqGains)); } catch (_) {}
  }

  function buildEqUI() {
    EQ_BANDS.forEach((band, idx) => {
      const col = document.createElement('div');
      col.className = 'eq-band';

      const db = document.createElement('span');
      db.className = 'eq-db';
      db.textContent = '0';

      const track = document.createElement('div');
      track.className = 'eq-track';
      track.setAttribute('data-eq', String(idx));
      track.setAttribute('role', 'slider');
      track.setAttribute('aria-label', band.label + ' Hz');
      track.setAttribute('aria-valuemin', '-12');
      track.setAttribute('aria-valuemax', '12');
      track.setAttribute('aria-valuenow', '0');

      const rail = document.createElement('div'); rail.className = 'eq-rail';
      const zero = document.createElement('div'); zero.className = 'eq-zero';
      const fill = document.createElement('div'); fill.className = 'eq-fill';
      const knob = document.createElement('div'); knob.className = 'eq-knob';
      track.appendChild(rail);
      track.appendChild(zero);
      track.appendChild(fill);
      track.appendChild(knob);

      const hz = document.createElement('span');
      hz.className = 'eq-hz';
      hz.textContent = band.label;

      col.appendChild(db);
      col.appendChild(track);
      col.appendChild(hz);
      eqInner.appendChild(col);

      eqBandEls.push(col);
      eqTrackEls.push(track);
      eqDbEls.push(db);
      eqFillEls.push(fill);
      eqKnobEls.push(knob);

      // Hold-then-slide controller (quick tap = no change; immediate swipe = native scroll)
      let holdTimer = null;
      let armed = false;
      let input = null; // 'touch' | 'mouse' | null
      let startX = 0, startY = 0, startVal = 0;

      function disarm() {
        clearTimeout(holdTimer);
        holdTimer = null;
        armed = false;
        input = null;
        track.classList.remove('armed');
        col.classList.remove('armed');
      }

      function armNow() {
        armed = true;
        track.classList.add('armed');
        col.classList.add('armed');
        vibe(12);
      }

      function applyDrag(y) {
        const dy = y - startY;
        const usable = (track.clientHeight || 124) - 24;
        const raw = startVal + (-dy / usable) * 24;
        applyEqBand(idx, raw);
        track.setAttribute('aria-valuenow', String(eqGains[idx]));
      }

      track.addEventListener('contextmenu', e => e.preventDefault());

      track.addEventListener('touchstart', e => {
        if (e.touches.length !== 1 || input) return;
        const t = e.touches[0];
        input = 'touch';
        armed = false;
        startX = t.clientX;
        startY = t.clientY;
        startVal = eqGains[idx];
        clearTimeout(holdTimer);
        holdTimer = setTimeout(armNow, 190);
      }, { passive: true });

      track.addEventListener('touchmove', e => {
        if (input !== 'touch' || e.touches.length !== 1) return;
        const t = e.touches[0];
        if (!armed) {
          if (Math.abs(t.clientX - startX) > 7 || Math.abs(t.clientY - startY) > 7) {
            disarm();
          }
          return;
        }
        e.preventDefault();
        applyDrag(t.clientY);
      }, { passive: false });

      track.addEventListener('touchend', () => { if (input === 'touch') disarm(); });
      track.addEventListener('touchcancel', () => { if (input === 'touch') disarm(); });

      track.addEventListener('mousedown', e => {
        if (e.button !== 0 || input) return;
        input = 'mouse';
        armed = false;
        startX = e.clientX;
        startY = e.clientY;
        startVal = eqGains[idx];
        clearTimeout(holdTimer);
        holdTimer = setTimeout(armNow, 160);
      });
      window.addEventListener('mousemove', e => {
        if (input !== 'mouse') return;
        if (!armed) {
          if (Math.abs(e.clientX - startX) > 7 || Math.abs(e.clientY - startY) > 7) {
            disarm();
          }
          return;
        }
        applyDrag(e.clientY);
      });
      window.addEventListener('mouseup', () => { if (input === 'mouse') disarm(); });
      window.addEventListener('blur', disarm);
    });
    updateEqCurve();
  }

  // ---- Circular 64-Bar Radial Spectrum ----
  function drawDial() {
    const w = canvas.width, h = canvas.height;
    const cx = w / 2, cy = h / 2;
    const baseR = 148;
    const maxLen = 78;
    const specA = getCssVar('--spec-a') || '#cfd3d9';
    const specB = getCssVar('--spec-b') || '#c79256';
    const mutedCol = getCssVar('--muted') || '#9e958a';

    ctx2d.clearRect(0, 0, w, h);

    ctx2d.strokeStyle = 'rgba(207,211,217,0.16)';
    ctx2d.lineWidth = 2;
    ctx2d.beginPath();
    ctx2d.arc(cx, cy, baseR - 6, 0, Math.PI * 2);
    ctx2d.stroke();

    if (running && analyser && freqData) {
      analyser.getByteFrequencyData(freqData);
    }

    for (let i = 0; i < BARS; i++) {
      let target = 0;
      if (running && freqData) {
        const halfIdx = i < BARS / 2 ? i : (BARS - 1 - i);
        const bin = Math.min(freqData.length - 1, Math.floor(halfIdx * 2.2) + 1);
        target = freqData[bin] / 255.0;
      }
      smoothBars[i] = smoothBars[i] * 0.72 + target * 0.28;
      if (smoothBars[i] < 0.008) smoothBars[i] = 0;

      const angle = (i / BARS) * Math.PI * 2 - Math.PI / 2;
      const cos = Math.cos(angle), sin = Math.sin(angle);
      const isMajor = (i % 8 === 0);
      const len = running
        ? (9 + Math.pow(smoothBars[i], 1.15) * maxLen)
        : (isMajor ? 13 : 5);

      const x1 = cx + cos * baseR, y1 = cy + sin * baseR;
      const x2 = cx + cos * (baseR + len), y2 = cy + sin * (baseR + len);

      ctx2d.beginPath();
      ctx2d.moveTo(x1, y1);
      ctx2d.lineTo(x2, y2);
      ctx2d.lineCap = 'round';
      ctx2d.lineWidth = running ? 4.1 : (isMajor ? 2.7 : 1.8);
      if (running) {
        const g = ctx2d.createLinearGradient(x1, y1, x2, y2);
        g.addColorStop(0, specA);
        g.addColorStop(1, specB);
        ctx2d.strokeStyle = g;
        ctx2d.globalAlpha = 0.42 + smoothBars[i] * 0.58;
      } else {
        ctx2d.strokeStyle = mutedCol;
        ctx2d.globalAlpha = isMajor ? 0.52 : 0.26;
      }
      ctx2d.stroke();
    }
    ctx2d.globalAlpha = 1;

    if (running) rafId = requestAnimationFrame(drawDial);
  }

  // ---- Web Audio Graph & Real-Time DSP ----
  function setupAudio() {
    try {
      if (navigator.audioSession && 'type' in navigator.audioSession) {
        navigator.audioSession.type = 'playback';
      }
    } catch (_) {}

    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      try { audioCtx = new AC({ latencyHint: 'interactive' }); }
      catch (_) { audioCtx = new AC(); }

      inputBus = audioCtx.createGain();
      const splitter = audioCtx.createChannelSplitter(2);
      const merger = audioCtx.createChannelMerger(2);

      mLL = audioCtx.createGain();
      mLR = audioCtx.createGain();
      mRL = audioCtx.createGain();
      mRR = audioCtx.createGain();

      inputBus.connect(splitter);
      splitter.connect(mLL, 0); mLL.connect(merger, 0, 0);
      splitter.connect(mLR, 1); mLR.connect(merger, 0, 0);
      splitter.connect(mRL, 0); mRL.connect(merger, 0, 1);
      splitter.connect(mRR, 1); mRR.connect(merger, 0, 1);

      // High-passed 9 ms Haas cross-side stage keeps bass solid & centered
      const hpL = audioCtx.createBiquadFilter(); hpL.type = 'highpass'; hpL.frequency.value = 220;
      const hpR = audioCtx.createBiquadFilter(); hpR.type = 'highpass'; hpR.frequency.value = 220;
      const negR = audioCtx.createGain(); negR.gain.value = -1.0;
      const sideIn = audioCtx.createGain();
      const sideDly = audioCtx.createDelay(0.05); sideDly.delayTime.value = 0.009;
      haasGain = audioCtx.createGain(); haasGain.gain.value = 0.0;
      const haasNeg = audioCtx.createGain(); haasNeg.gain.value = -1.0;

      splitter.connect(hpL, 0);
      splitter.connect(hpR, 1);
      hpL.connect(sideIn);
      hpR.connect(negR); negR.connect(sideIn);
      sideIn.connect(sideDly); sideDly.connect(haasGain);
      haasGain.connect(merger, 0, 0);
      haasGain.connect(haasNeg); haasNeg.connect(merger, 0, 1);

      // 12-band ISO graphic EQ
      eqNodes = EQ_BANDS.map((b, i) => {
        const f = audioCtx.createBiquadFilter();
        f.type = b.type;
        f.frequency.value = b.freq;
        f.Q.value = b.q;
        f.gain.value = eqGains[i];
        return f;
      });
      merger.connect(eqNodes[0]);
      for (let i = 0; i < eqNodes.length - 1; i++) eqNodes[i].connect(eqNodes[i + 1]);

      limiter = audioCtx.createDynamicsCompressor();
      limiter.attack.value = 0.003;
      limiter.release.value = 0.12;
      applyLimiterForQuality();

      gainNode = audioCtx.createGain();
      gainNode.gain.value = muted ? 0 : (volumePct / 100);

      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.72;
      freqData = new Uint8Array(analyser.frequencyBinCount);

      eqNodes[eqNodes.length - 1].connect(limiter);
      limiter.connect(gainNode);
      gainNode.connect(analyser);

      usingMediaStream = false;
      if (!isIOS && typeof audioCtx.createMediaStreamDestination === 'function') {
        try {
          mediaStreamDest = audioCtx.createMediaStreamDestination();
          analyser.connect(mediaStreamDest);
          mediaOut.srcObject = mediaStreamDest.stream;
          usingMediaStream = true;
        } catch (_) {
          analyser.connect(audioCtx.destination);
        }
      } else {
        analyser.connect(audioCtx.destination);
      }

      applySpatialMode(spatialMode);

      audioCtx.onstatechange = () => {
        if (running && audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) {
          audioCtx.resume().catch(() => {});
          nextTime = 0;
        }
      };
    }

    if (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted') {
      audioCtx.resume().catch(() => {});
    }

    try {
      const uBuf = audioCtx.createBuffer(1, 1, audioCtx.sampleRate || 48000);
      const uSrc = audioCtx.createBufferSource();
      uSrc.buffer = uBuf;
      uSrc.connect(audioCtx.destination);
      uSrc.start(0);
    } catch (_) {}

    keepAlive.volume = 0.01;
    try { keepAlive.play().catch(() => {}); } catch (_) {}
    if (usingMediaStream && mediaOut.srcObject) {
      mediaOut.volume = 1.0;
      const p = mediaOut.play();
      if (p && typeof p.catch === 'function') {
        p.catch(() => {
          try {
            analyser.disconnect(mediaStreamDest);
            analyser.connect(audioCtx.destination);
            usingMediaStream = false;
          } catch (_) {}
        });
      }
    }
    nextTime = 0;
  }

  function updateMediaSession(playing) {
    try {
      if (!('mediaSession' in navigator)) return;
      if (playing) {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: 'Resonix',
          artist: currentDevice || 'Laptop Audio',
          album: 'Live Audio',
          artwork: [{ src: location.origin + '/icon.png', sizes: '256x256', type: 'image/png' }],
        });
        navigator.mediaSession.playbackState = 'playing';
      } else {
        navigator.mediaSession.playbackState = 'paused';
      }
      navigator.mediaSession.setActionHandler('play', () => { if (!running) start(); });
      navigator.mediaSession.setActionHandler('pause', () => { if (running) stop(); });
      ['previoustrack', 'nexttrack', 'seekbackward', 'seekforward', 'seekto'].forEach(act => {
        try { navigator.mediaSession.setActionHandler(act, null); } catch (_) {}
      });
    } catch (_) {}
  }

  function playAudioFrame(arrayBuf) {
    if (!audioCtx || !running || !arrayBuf || arrayBuf.byteLength < 5) return;
    rxBytesWin += arrayBuf.byteLength;
    const tag = new Uint8Array(arrayBuf, 0, 1)[0];
    const payload = arrayBuf.slice(1); // guaranteed 4-byte aligned

    let frameRate = sampleRate;
    let frames = 0;
    let buf = null;

    if (tag === 0x03) {
      // Hi-Res: native sampleRate stereo IEEE float32
      const f32 = new Float32Array(payload, 0, Math.floor(payload.byteLength / 8) * 2);
      frames = f32.length >> 1;
      if (frames <= 0) return;
      buf = audioCtx.createBuffer(2, frames, frameRate);
      const chL = buf.getChannelData(0), chR = buf.getChannelData(1);
      for (let i = 0, j = 0; i < frames; i++, j += 2) {
        chL[i] = f32[j];
        chR[i] = f32[j + 1];
      }
    } else if (tag === 0x04 || tag === 0x02 || tag === 0x01) {
      // Low (0x04): sr/3 i16 | Std (0x02): sr/2 i16 | CD (0x01): sr i16
      frameRate = (tag === 0x04) ? Math.round(sampleRate / 3)
                : (tag === 0x02) ? Math.round(sampleRate / 2)
                : sampleRate;
      const i16 = new Int16Array(payload, 0, Math.floor(payload.byteLength / 4) * 2);
      frames = i16.length >> 1;
      if (frames <= 0) return;
      buf = audioCtx.createBuffer(2, frames, frameRate);
      const chL = buf.getChannelData(0), chR = buf.getChannelData(1);
      const inv = 1 / 32768;
      for (let i = 0, j = 0; i < frames; i++, j += 2) {
        chL[i] = i16[j] * inv;
        chR[i] = i16[j + 1] * inv;
      }
    } else {
      return;
    }

    const now = audioCtx.currentTime;
    if (nextTime < now + 0.008) {
      nextTime = now + targetDelay;
    } else if (nextTime > now + targetDelay + 0.045) {
      nextTime = now + targetDelay;
      return;
    }

    const src = audioCtx.createBufferSource();
    src.buffer = buf;
    src.connect(inputBus);
    const startAt = nextTime;
    const endAt = startAt + buf.duration;
    src.start(startAt);
    nextTime = endAt;
    activeSources.push({ node: src, start: startAt, end: endAt });
    if (activeSources.length > 60) {
      activeSources = activeSources.filter(e => e.end > now);
    }
  }

  function requestWakeLock() {
    try {
      if (navigator.wakeLock && navigator.wakeLock.request) {
        navigator.wakeLock.request('screen').then(lk => { wakeLock = lk; }).catch(() => {});
      }
    } catch (_) {}
  }

  function releaseWakeLock() {
    try {
      if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
    } catch (_) {}
  }

  function connectWs() {
    if (!running) return;
    setStatus('wait', 'Menyambung...');
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const sock = new WebSocket(`${proto}//${location.host}/ws`);
    sock.binaryType = 'arraybuffer';
    ws = sock;

    sock.onopen = () => {
      if (!running) { sock.close(); return; }
      nextTime = 0;
      rxBytesWin = 0;
      rxWinStart = performance.now ? performance.now() : Date.now();
      sendTune();
      setStatus('live', 'Live');
    };

    sock.onmessage = (ev) => {
      if (typeof ev.data === 'string') {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === 'config') {
            sampleRate = msg.sampleRate || 48000;
            currentDevice = msg.device || 'Default Audio';
            devName.textContent = currentDevice;
            if (typeof msg.listeners === 'number') renderListeners(msg.listeners, msg.channelCounts);
            updateFormatLabel();
            if (running) {
              setStatus('live', 'Live');
              updateMediaSession(true);
            }
            nextTime = 0;
          } else if (msg.type === 'stats' && typeof msg.listeners === 'number') {
            renderListeners(msg.listeners, msg.channelCounts);
          }
        } catch (_) {}
      } else if (ev.data instanceof ArrayBuffer) {
        playAudioFrame(ev.data);
      } else if (typeof Blob !== 'undefined' && ev.data instanceof Blob) {
        ev.data.arrayBuffer().then(playAudioFrame).catch(() => {});
      }
    };

    sock.onclose = () => {
      if (ws === sock) ws = null;
      if (running) {
        setStatus('wait', 'Reconnect...');
        clearTimeout(reconnectTimer);
        reconnectTimer = setTimeout(connectWs, 1000);
      } else {
        setStatus('', 'Berhenti');
      }
    };

    sock.onerror = () => {
      try { sock.close(); } catch (_) {}
    };
  }

  function start() {
    running = true;
    playBtn.classList.add('active');
    rxBytesWin = 0;
    rxWinStart = performance.now ? performance.now() : Date.now();
    rxRateText = '';
    setupAudio();
    updateMediaSession(true);
    requestWakeLock();
    connectWs();
    clearInterval(statsTimer);
    statsTimer = setInterval(() => {
      if (!running || !audioCtx) { liveBufEl.textContent = ''; return; }
      const qMs = Math.max(0, Math.round((nextTime - audioCtx.currentTime) * 1000));
      liveBufEl.textContent = 'Live: ' + qMs + ' ms';
      const nowMs = performance.now ? performance.now() : Date.now();
      const dt = (nowMs - rxWinStart) / 1000;
      if (dt >= 1.0) {
        const bps = (rxBytesWin * 8) / dt;
        rxRateText = bps >= 1000000
          ? (bps / 1000000).toFixed(2) + ' Mbps'
          : Math.round(bps / 1000) + ' kbps';
        rxBytesWin = 0;
        rxWinStart = nowMs;
        updateFormatLabel();
      }
    }, 200);
    cancelAnimationFrame(rafId);
    rafId = requestAnimationFrame(drawDial);
  }

  function stop() {
    running = false;
    playBtn.classList.remove('active');
    clearTimeout(reconnectTimer);
    clearInterval(statsTimer);
    liveBufEl.textContent = '';
    rxRateText = '';
    updateFormatLabel();
    if (ws) { try { ws.close(); } catch (_) {} ws = null; }
    for (let i = 0; i < activeSources.length; i++) {
      try { activeSources[i].node.stop(); } catch (_) {}
    }
    activeSources = [];
    try { keepAlive.pause(); } catch (_) {}
    try { if (usingMediaStream) mediaOut.pause(); } catch (_) {}
    updateMediaSession(false);
    releaseWakeLock();
    cancelAnimationFrame(rafId);
    smoothBars.fill(0);
    drawDial();
    setStatus('', 'Berhenti');
  }

  mediaOut.addEventListener('pause', () => { if (running && usingMediaStream) stop(); });
  keepAlive.addEventListener('pause', () => { if (running && !usingMediaStream) stop(); });

  playBtn.addEventListener('click', () => running ? stop() : start());
  muteBtn.addEventListener('click', toggleMute);

  ['input', 'change'].forEach(evt => {
    delaySlider.addEventListener(evt, () => applyDelay(delaySlider.value));
  });

  eqReset.addEventListener('click', () => {
    for (let i = 0; i < EQ_BANDS.length; i++) applyEqBand(i, 0);
  });

  document.querySelectorAll('.th-btn').forEach(btn => {
    btn.addEventListener('click', () => applyTheme(btn.dataset.theme));
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && running) {
      if (audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) {
        audioCtx.resume().catch(() => {});
        nextTime = 0;
      }
      try { keepAlive.play().catch(() => {}); } catch (_) {}
      if (usingMediaStream && mediaOut.paused) {
        try { mediaOut.play().catch(() => {}); } catch (_) {}
      }
      requestWakeLock();
    }
  });

  let resizeTimer = null;
  function onViewportChange() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      drawWoodRings();
      if (qGlassCtrl) qGlassCtrl.sync();
      if (mGlassCtrl) mGlassCtrl.sync();
      if (cGlassCtrl) cGlassCtrl.sync();
      renderVolumeUI();
    }, 90);
  }
  window.addEventListener('resize', onViewportChange);
  window.addEventListener('orientationchange', onViewportChange);

  // Initialize dynamic controls
  buildEqUI();
  qGlassCtrl = bindGlassSegment(document.getElementById('qSeg'), QUALITY_OPTS, () => quality, applyQuality);
  mGlassCtrl = bindGlassSegment(document.getElementById('mSeg'), MODE_OPTS, () => spatialMode, applySpatialMode);
  cGlassCtrl = bindGlassSegment(document.getElementById('cSeg'), CH_OPTS, () => channel, applyChannel);

  // Restore saved preferences
  try {
    const st = localStorage.getItem('resonix_theme'); if (st) applyTheme(st);
    const sq = localStorage.getItem('resonix_quality'); if (sq) applyQuality(sq);
    const sm = localStorage.getItem('resonix_mode'); if (sm) applySpatialMode(sm);
    const sc = localStorage.getItem('resonix_channel'); if (sc) applyChannel(sc);
    const sd = localStorage.getItem('resonix_delay');
    if (sd) { delaySlider.value = sd; applyDelay(sd); }
    const se = localStorage.getItem('resonix_eq12');
    if (se) {
      const arr = JSON.parse(se);
      if (Array.isArray(arr) && arr.length === EQ_BANDS.length) {
        arr.forEach((v, i) => applyEqBand(i, v));
      }
    }
  } catch (_) {}

  applyDelay(delaySlider.value);
  updateFormatLabel();
  renderVolumeUI();
  updateMuteIcon();
  drawWoodRings();
  drawDial();
})();
</script>
</body>
</html>
"""


ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><defs><radialGradient id="bz" cx="28%" cy="22%" r="78%"><stop offset="0%" stop-color="#e9ebee"/><stop offset="42%" stop-color="#9ca0a7"/><stop offset="78%" stop-color="#5d6066"/><stop offset="100%" stop-color="#c9ccd1"/></radialGradient><radialGradient id="wd" cx="34%" cy="28%" r="74%"><stop offset="0%" stop-color="#6b472d"/><stop offset="56%" stop-color="#3f2718"/><stop offset="100%" stop-color="#22150d"/></radialGradient><linearGradient id="sl" x1="0%" y1="0%" x2="80%" y2="100%"><stop offset="0%" stop-color="#f2f3f5"/><stop offset="58%" stop-color="#cfd3d8"/><stop offset="100%" stop-color="#9fa4ac"/></linearGradient><linearGradient id="pw" x1="0%" y1="0%" x2="80%" y2="100%"><stop offset="0%" stop-color="#d8d4cc"/><stop offset="100%" stop-color="#9e9990"/></linearGradient><linearGradient id="ch" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#e6c496"/><stop offset="100%" stop-color="#b9864e"/></linearGradient><linearGradient id="br" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#d2a06c"/><stop offset="100%" stop-color="#9e6d3d"/></linearGradient><clipPath id="cl"><circle cx="100" cy="100" r="82"/></clipPath></defs><circle cx="100" cy="100" r="97" fill="url(#bz)"/><circle cx="100" cy="100" r="84" fill="#170f0a"/><circle cx="100" cy="100" r="82" fill="url(#wd)"/><g clip-path="url(#cl)" fill="none" stroke-linecap="round" opacity="0.44"><ellipse cx="96" cy="96" rx="68" ry="62" stroke="#1e1109" stroke-width="3.6"/><ellipse cx="96" cy="96" rx="54" ry="49" stroke="#855a3b" stroke-width="2.1"/><ellipse cx="96" cy="96" rx="40" ry="36" stroke="#1c1009" stroke-width="3.0"/><ellipse cx="96" cy="96" rx="26" ry="23" stroke="#7f5639" stroke-width="1.8"/></g><g fill="none" stroke-linecap="round" stroke-linejoin="round"><path d="M67.5,63 C82,86 82,114 67.5,137" stroke="url(#sl)" stroke-width="6.6"/><path d="M104,66 C129.5,63 136.5,78.5 128.5,91 C124,97 114,98.5 107,98.5" stroke="url(#sl)" stroke-width="6.4"/><path d="M106.5,107 C116,112 123,122 130.5,135.5" stroke="url(#pw)" stroke-width="6.2"/><circle cx="90.5" cy="84.5" r="4.2" fill="url(#ch)" stroke="none"/><polygon points="87.0,109.5 97.5,126.5 82.5,116.5 87.5,115.2" fill="url(#ch)" stroke="none"/></g></svg>'
)


# ---------------------------------------------------------------------------
# RFC 6455 Framing & Multi-Client Broadcaster
# ---------------------------------------------------------------------------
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


def _build_keepalive_wav() -> bytes:
    """12-second 8 kHz 16-bit mono WAV with subtle -90 dB dither so mobile OS keeps MediaSession active."""
    sr = 8000
    duration_s = 12
    frames = sr * duration_s
    samples = bytearray(frames * 2)
    # Inaudible +/-1 LSB pulse once per second (-90 dB) defeats strict silence detectors
    for sec in range(duration_s):
        idx = sec * sr * 2
        samples[idx] = 1
        samples[idx + 1] = 0
        samples[idx + 2] = 0xFF
        samples[idx + 3] = 0xFF
    data_len = len(samples)
    hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_len, b"WAVE",
        b"fmt ", 16, 1, 1, sr, sr * 2, 2, 16,
        b"data", data_len,
    )
    return hdr + bytes(samples)


KEEPALIVE_WAV = _build_keepalive_wav()

try:
    import numpy as _np
except Exception:
    _np = None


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


_TAPS_LOW = (0.10, 0.25, 0.30, 0.25, 0.10)
_TAPS_STD = (0.125, 0.25, 0.25, 0.25, 0.125)
_LEGACY_QUALITY = {"sd": "std", "hd": "hires"}


def encode_audio_variant(raw_f32: bytes, quality: str) -> bytes:
    """Prefix 1-byte tag: 0x04=Low (sr/3 i16), 0x02=Std (sr/2 i16), 0x01=CD (sr i16), 0x03=Hi-Res (sr f32)."""
    q = _LEGACY_QUALITY.get(quality, quality)
    if q == "hires":
        return b"\x03" + raw_f32

    if _np is not None:
        arr = _np.frombuffer(raw_f32, dtype="<f4")
        frames = (arr.size // 2) * 2
        stereo = arr[:frames].reshape(-1, 2)
        if q == "low":
            dec = _fir_decimate_np(stereo, _TAPS_LOW, 3)
            i16 = (_np.clip(dec, -1.0, 1.0) * 32767.0).astype("<i2")
            return b"\x04" + i16.tobytes()
        if q == "std":
            dec = _fir_decimate_np(stereo, _TAPS_STD, 2)
            i16 = (_np.clip(dec, -1.0, 1.0) * 32767.0).astype("<i2")
            return b"\x02" + i16.tobytes()
        i16 = (_np.clip(stereo, -1.0, 1.0) * 32767.0).astype("<i2")
        return b"\x01" + i16.tobytes()

    # Pure-Python fallback
    floats = struct.unpack("<" + "f" * (len(raw_f32) // 4), raw_f32)
    n_frames = len(floats) // 2
    if q == "low":
        ls = list(floats[0:n_frames * 2:2])
        rs = list(floats[1:n_frames * 2:2])
        return b"\x04" + bytes(_fir_decimate_py(ls, rs, _TAPS_LOW, 3))
    if q == "std":
        ls = list(floats[0:n_frames * 2:2])
        rs = list(floats[1:n_frames * 2:2])
        return b"\x02" + bytes(_fir_decimate_py(ls, rs, _TAPS_STD, 2))

    out = bytearray()
    for i in range(0, n_frames * 2, 2):
        l = floats[i]
        r = floats[i + 1]
        l = -1.0 if l < -1.0 else (1.0 if l > 1.0 else l)
        r = -1.0 if r < -1.0 else (1.0 if r > 1.0 else r)
        out += struct.pack("<hh", int(l * 32767.0), int(r * 32767.0))
    return b"\x01" + bytes(out)


class ClientState:
    def __init__(self) -> None:
        self.quality: str = "cd"
        self.channel: str = "both"
        self.buffer_ms: int = 80
        self.max_frames: int = 11
        self.q: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=48)
        self.qlock = threading.Lock()

    def set_tune(self, buffer_ms: Optional[int], quality: Optional[str], channel: Optional[str] = None) -> bool:
        ch_changed = False
        if isinstance(quality, str):
            q = _LEGACY_QUALITY.get(quality.lower(), quality.lower())
            if q in ("low", "std", "cd", "hires"):
                self.quality = q
        if isinstance(channel, str):
            ch = channel.lower()
            if ch in ("both", "left", "right") and ch != self.channel:
                self.channel = ch
                ch_changed = True
        if isinstance(buffer_ms, (int, float)):
            bm = max(20, min(240, int(buffer_ms)))
            self.buffer_ms = bm
            self.max_frames = max(4, min(40, int(bm / 10) + 3))
            # Immediately trim excess queued frames when sliding toward Super Ultra
            with self.qlock:
                while self.q.qsize() > self.max_frames:
                    try:
                        self.q.get_nowait()
                    except queue.Empty:
                        break
        return ch_changed

    def push(self, frame: Optional[bytes]) -> None:
        with self.qlock:
            if frame is None:
                try:
                    self.q.put_nowait(None)
                except queue.Full:
                    pass
                return
            while self.q.qsize() >= self.max_frames:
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
        self.stop_event = threading.Event()
        self.proc: Optional[subprocess.Popen] = None
        self.device_name = "Menunggu audio..."
        self.sample_rate = 48000
        self.ready = False
        self._on_status = None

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

    def channel_counts(self) -> Dict[str, int]:
        counts = {"both": 0, "left": 0, "right": 0}
        with self.lock:
            for cs in self.clients:
                counts[cs.channel] = counts.get(cs.channel, 0) + 1
        return counts

    def config_frame(self) -> bytes:
        msg = json.dumps({
            "type": "config",
            "device": self.device_name,
            "sampleRate": self.sample_rate,
            "channels": 2,
            "bitsPerSample": 32,
            "format": "f32",
            "listeners": self.listener_count(),
            "channelCounts": self.channel_counts(),
        })
        return ws_frame(0x1, msg.encode("utf-8"))

    def stats_frame(self) -> bytes:
        msg = json.dumps({
            "type": "stats",
            "listeners": self.listener_count(),
            "channelCounts": self.channel_counts(),
        })
        return ws_frame(0x1, msg.encode("utf-8"))

    def add_client(self) -> ClientState:
        cs = ClientState()
        with self.lock:
            self.clients.append(cs)
        self._broadcast_control(self.stats_frame())
        self._notify()
        return cs

    def remove_client(self, cs: ClientState) -> None:
        with self.lock:
            if cs in self.clients:
                self.clients.remove(cs)
        self._broadcast_control(self.stats_frame())
        self._notify()

    def _broadcast_control(self, frame: bytes) -> None:
        with self.lock:
            targets = list(self.clients)
        for cs in targets:
            cs.push(frame)

    def _broadcast_audio(self, raw_f32: bytes) -> None:
        with self.lock:
            targets = list(self.clients)
        if not targets:
            return
        cache: Dict[str, bytes] = {}
        for cs in targets:
            q = cs.quality
            frm = cache.get(q)
            if frm is None:
                frm = ws_frame(0x2, encode_audio_variant(raw_f32, q))
                cache[q] = frm
            cs.push(frm)

    def stop(self) -> None:
        self.stop_event.set()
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
                proc = subprocess.Popen(
                    [self.capture_exe],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.proc = proc

                header_line = proc.stderr.readline().decode("utf-8", errors="ignore").strip() if proc.stderr else ""
                if header_line:
                    try:
                        info = json.loads(header_line)
                        if "error" not in info:
                            self.device_name = str(info.get("device", "Default Audio"))
                            self.sample_rate = int(info.get("sampleRate", 48000))
                            self.ready = True
                            self._broadcast_control(self.config_frame())
                            self._notify()
                    except json.JSONDecodeError:
                        pass

                # 10 ms stereo float32 chunks divisible by 6 (supports 2x & 3x decimation cleanly)
                chunk_frames = max(6, (int(self.sample_rate * 0.01) // 6) * 6)
                chunk_bytes = chunk_frames * 8
                stdout = proc.stdout
                if stdout is None:
                    break

                pending = bytearray()
                while not self.stop_event.is_set():
                    data = stdout.read(chunk_bytes - len(pending))
                    if not data:
                        break
                    pending.extend(data)
                    if len(pending) >= chunk_bytes:
                        raw = bytes(pending[:chunk_bytes])
                        del pending[:chunk_bytes]
                        self._broadcast_audio(raw)

                rc = proc.wait()
                if self.stop_event.is_set():
                    break
                time.sleep(0.25 if rc == EXIT_DEVICE_CHANGED else 1.0)
            except Exception:
                if self.stop_event.is_set():
                    break
                time.sleep(1.0)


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
        path = req_parts[1].split("?", 1)[0]

        headers: Dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        if path == "/health":
            body = json.dumps({
                "ok": True,
                "device": hub.device_name,
                "sampleRate": hub.sample_rate,
                "channels": 2,
                "listeners": hub.listener_count(),
            }).encode("utf-8")
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json\r\n"
                b"Cache-Control: no-store\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            conn.sendall(resp)
            return

        if path == "/icon.png" and os.path.isfile(ICON_PNG_PATH):
            with open(ICON_PNG_PATH, "rb") as f:
                body = f.read()
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: image/png\r\n"
                b"Cache-Control: public, max-age=3600\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            conn.sendall(resp)
            return

        if path == "/keepalive.wav":
            body = KEEPALIVE_WAV
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: audio/wav\r\n"
                b"Accept-Ranges: bytes\r\n"
                b"Cache-Control: public, max-age=3600\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            conn.sendall(resp)
            return

        if path == "/icon.svg":
            body = ICON_SVG.encode("utf-8")
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: image/svg+xml; charset=utf-8\r\n"
                b"Cache-Control: public, max-age=3600\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            conn.sendall(resp)
            return

        if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
            key = headers.get("sec-websocket-key", "")
            if not key:
                return
            accept = base64.b64encode(hashlib.sha1((key + WS_MAGIC).encode("ascii")).digest()).decode("ascii")
            handshake = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii")
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(None)
            conn.sendall(handshake)

            cs = hub.add_client()
            send_lock = threading.Lock()
            closed = threading.Event()

            def safe_send(data: bytes) -> bool:
                with send_lock:
                    try:
                        conn.sendall(data)
                        return True
                    except OSError:
                        return False

            safe_send(hub.config_frame())

            def writer() -> None:
                last_tx = time.monotonic()
                while not closed.is_set() and not hub.stop_event.is_set():
                    try:
                        item = cs.q.get(timeout=0.5)
                    except queue.Empty:
                        if time.monotonic() - last_tx >= 18.0:
                            if not safe_send(ws_frame(0x9, b"rx")):
                                break
                            last_tx = time.monotonic()
                        continue
                    if item is None:
                        break
                    if not safe_send(item):
                        break
                    last_tx = time.monotonic()
                closed.set()

            wt = threading.Thread(target=writer, daemon=True)
            wt.start()

            try:
                while not closed.is_set() and not hub.stop_event.is_set():
                    frm = ws_read_frame(conn)
                    if frm is None:
                        break
                    opcode, payload = frm
                    if opcode == 0x8:  # close
                        safe_send(ws_frame(0x8, b""))
                        break
                    elif opcode == 0x9:  # ping
                        safe_send(ws_frame(0xA, payload))
                    elif opcode == 0x1:  # text control message (tune buffer/quality/channel)
                        try:
                            msg = json.loads(payload.decode("utf-8", errors="ignore"))
                            if msg.get("type") == "tune":
                                if cs.set_tune(msg.get("bufferMs"), msg.get("quality"), msg.get("channel")):
                                    hub._broadcast_control(hub.stats_frame())
                                    hub._notify()
                        except Exception:
                            pass
            finally:
                closed.set()
                cs.push(None)
                hub.remove_client(cs)
            return

        if path == "/" or path == "/index.html":
            body = PLAYER_HTML.encode("utf-8")
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/html; charset=utf-8\r\n"
                b"Cache-Control: no-store\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            conn.sendall(resp)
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
    """Background HTTP/WS audio cast server reusable by the interactive CLI."""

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
        primary_ip, primary_label = self.ips[0]
        self.url = f"http://{primary_ip}:{self.port}"
        self.hub = AudioBroadcaster(self.capture_exe)
        cap_thread = threading.Thread(target=self.hub.run_capture_loop, daemon=True)
        cap_thread.start()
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
                t = threading.Thread(target=handle_client, args=(conn, hub), daemon=True)
                t.start()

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
    cap_thread = threading.Thread(target=hub.run_capture_loop, daemon=True)
    cap_thread.start()

    # Give capture helper a moment to report active endpoint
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
            sys.stdout.write(f"\r  \x1b[90mPendengar  \x1b[0m{hub.listener_count()}  \x1b[90m·  {hub.device_name}\x1b[0m\x1b[K")
            sys.stdout.flush()

        hub.set_status_callback(on_status)
    else:
        print(f"LISTENING {url} device={hub.device_name} rate={hub.sample_rate}", flush=True)

    # Ensure clean child teardown on SIGINT/SIGTERM/SIGBREAK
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
            t = threading.Thread(target=handle_client, args=(conn, hub), daemon=True)
            t.start()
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
