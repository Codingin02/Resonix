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
<link rel="icon" type="image/svg+xml" href="/icon.svg">
<link rel="apple-touch-icon" href="/icon.svg">
<title>Resonix</title>
<style>
  :root,
  [data-theme="walnut"]{
    --bg-a:#261a12;--bg-b:#120d0a;
    --deck:#1a130e;--deck-2:#241a13;--wood-trim:#5c3d26;
    --bezel:#8f939a;--line:rgba(207,211,217,0.14);--line-strong:rgba(199,146,86,0.42);
    --ink:#ebe7df;--muted:#9e958a;--silver:#cfd3d9;--silver-hi:#eceef1;--bronze:#c79256;
    --live:#6fa87a;--wait:#c79256;--off:#72695f;
    --island:#15110e;--island-edge:rgba(207,211,217,0.20);
    --spec-a:#cfd3d9;--spec-b:#c79256;--shadow:rgba(0,0,0,0.58);
    --fader-track:#0e0a07;--chip:#211812;
  }
  [data-theme="mahogany"]{
    --bg-a:#2c1714;--bg-b:#120908;
    --deck:#1c100e;--deck-2:#291613;--wood-trim:#6a3228;
    --bezel:#9a9591;--line:rgba(218,205,198,0.14);--line-strong:rgba(206,142,96,0.44);
    --ink:#f0e6de;--muted:#a49087;--silver:#d4ccc6;--silver-hi:#f2ece7;--bronze:#ce8e60;
    --live:#76ad82;--wait:#ce8e60;--off:#77645e;
    --island:#170d0b;--island-edge:rgba(218,205,198,0.20);
    --spec-a:#d4ccc6;--spec-b:#ce8e60;--shadow:rgba(0,0,0,0.62);
    --fader-track:#100807;--chip:#241411;
  }
  [data-theme="marantz"]{
    --bg-a:#d9cfc0;--bg-b:#bfb29e;
    --deck:#e8e1d5;--deck-2:#dcd3c3;--wood-trim:#5e3e27;
    --bezel:#6b6862;--line:rgba(52,38,26,0.14);--line-strong:rgba(138,94,50,0.48);
    --ink:#261c14;--muted:#685b4c;--silver:#525458;--silver-hi:#2a2520;--bronze:#9c6b36;
    --live:#4b7d57;--wait:#9c6b36;--off:#8c8071;
    --island:#201711;--island-edge:rgba(232,225,213,0.24);
    --spec-a:#5b5e63;--spec-b:#9c6b36;--shadow:rgba(38,26,15,0.28);
    --fader-track:#c7bba8;--chip:#dfd7c9;
  }
  [data-theme="graphite"]{
    --bg-a:#26282d;--bg-b:#111215;
    --deck:#17181b;--deck-2:#202226;--wood-trim:#6f4b30;
    --bezel:#9aa0a6;--line:rgba(220,224,230,0.13);--line-strong:rgba(195,148,96,0.42);
    --ink:#eceef0;--muted:#90969e;--silver:#cfd4da;--silver-hi:#f2f4f6;--bronze:#c39460;
    --live:#6fa87a;--wait:#c39460;--off:#686e77;
    --island:#131417;--island-edge:rgba(220,224,230,0.18);
    --spec-a:#cfd4da;--spec-b:#c39460;--shadow:rgba(0,0,0,0.62);
    --fader-track:#0d0e10;--chip:#1d1f23;
  }

  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent;margin:0;padding:0}
  button{touch-action:manipulation}
  body{
    min-height:100vh;
    min-height:100dvh;
    background:radial-gradient(ellipse at 50% 14%,var(--bg-a) 0%,var(--bg-b) 70%);
    color:var(--ink);
    font-family:Georgia,"Times New Roman",serif;
    display:flex;flex-direction:column;align-items:center;
    padding:calc(env(safe-area-inset-top,0px) + 76px) 16px calc(env(safe-area-inset-bottom,0px) + 28px);
    transition:background .35s ease,color .25s ease;
    overflow-x:hidden;
  }
  .sans{font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}

  /* ---- Dynamic Island Pop-Up (Spotify-style, morphing pill <-> card) ---- */
  .island-backdrop{
    position:fixed;top:0;right:0;bottom:0;left:0;inset:0;z-index:40;background:rgba(0,0,0,0.34);
    opacity:0;pointer-events:none;transition:opacity .26s ease;
  }
  .island-backdrop.show{opacity:1;pointer-events:auto}

  .island{
    position:fixed;top:calc(env(safe-area-inset-top,0px) + 12px);left:50%;transform:translateX(-50%);z-index:50;
    width:254px;height:44px;border-radius:24px;
    background:linear-gradient(180deg,#201813 0%,var(--island) 100%);
    border:1px solid var(--island-edge);
    box-shadow:0 12px 32px rgba(0,0,0,0.48),inset 0 1px 0 rgba(255,255,255,0.08);
    color:#ede9e2;overflow:hidden;
    transition:width .36s cubic-bezier(.32,.72,0,1),height .36s cubic-bezier(.32,.72,0,1),border-radius .36s cubic-bezier(.32,.72,0,1),box-shadow .3s ease;
    cursor:pointer;
  }
  .island.expanded{
    width:min(368px,calc(100vw - 24px));
    height:236px;
    border-radius:26px;
    box-shadow:0 24px 60px rgba(0,0,0,0.68),inset 0 1px 0 rgba(255,255,255,0.10);
    cursor:default;
  }
  .island-mini{
    height:44px;padding:0 13px 0 8px;
    display:flex;align-items:center;gap:10px;
    transition:opacity .18s ease;
  }
  .island.expanded .island-mini{opacity:0;pointer-events:none;position:absolute;inset:0 0 auto 0}
  .island-logo-sm{width:28px;height:28px;flex-shrink:0;border-radius:50%;transition:transform .3s ease}
  .island-logo-sm.pulse{animation:softPulse 2.4s ease-in-out infinite}
  @keyframes softPulse{0%,100%{transform:scale(1)}50%{transform:scale(1.06)}}
  .island-mini-text{flex:1;min-width:0;display:flex;flex-direction:column;line-height:1.15}
  .island-mini-title{font-size:12px;font-weight:600;letter-spacing:.04em;color:#f0ece5;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .island-mini-sub{font-size:10px;color:#a59a8d;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .mini-eq{display:flex;align-items:flex-end;gap:2px;height:14px;width:16px;flex-shrink:0}
  .mini-eq span{width:2.5px;height:4px;border-radius:2px;background:linear-gradient(180deg,#d8dce2,#c79256);transition:height .1s linear}

  .island-full{
    opacity:0;pointer-events:none;padding:15px 16px 14px;
    display:flex;flex-direction:column;gap:12px;height:100%;
    transition:opacity .22s ease .10s;
  }
  .island.expanded .island-full{opacity:1;pointer-events:auto}
  .isl-head{display:flex;align-items:center;gap:10px}
  .isl-meta{flex:1;min-width:0}
  .isl-title{font-size:13px;font-weight:600;color:#f2eee7;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .isl-sub{font-size:11px;color:#9d9387;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
  .isl-close{
    width:28px;height:28px;border-radius:50%;border:1px solid rgba(255,255,255,0.14);
    background:rgba(255,255,255,0.05);color:#d7d9dd;cursor:pointer;
    display:flex;align-items:center;justify-content:center;font-size:13px;flex-shrink:0;
  }
  .isl-actions{display:grid;grid-template-columns:1fr 1fr;gap:8px}
  .isl-btn{
    height:34px;border-radius:10px;border:1px solid rgba(255,255,255,0.14);
    background:#261d17;color:#e7e2da;font-size:12px;font-weight:600;letter-spacing:.04em;
    cursor:pointer;display:flex;align-items:center;justify-content:center;gap:6px;transition:all .16s ease;
  }
  .isl-btn.on{background:linear-gradient(180deg,#8b603b,#5e3d22);border-color:#c79256;color:#fff8ee}
  .isl-btn.muted{background:#342622;border-color:#a56f59;color:#f2d2c6}
  .isl-vol-row{display:flex;align-items:center;gap:8px}
  .isl-step{
    width:26px;height:26px;border-radius:8px;border:1px solid rgba(255,255,255,0.14);
    background:#231b15;color:#e2ddd4;font-size:15px;line-height:1;cursor:pointer;
  }
  .isl-vol-val{font-size:11px;color:#d6d0c7;min-width:34px;text-align:right;font-variant-numeric:tabular-nums}
  .isl-eq-row{display:grid;grid-template-columns:repeat(4,1fr);gap:6px}
  .isl-eq{
    height:26px;border-radius:8px;border:1px solid rgba(255,255,255,0.11);
    background:#1f1813;color:#9d9387;font-size:11px;cursor:pointer;transition:all .14s;
  }
  .isl-eq.on{border-color:#c79256;color:#f3e5d2;background:rgba(199,146,86,0.20)}
  .isl-foot{display:flex;justify-content:space-between;align-items:center;font-size:10px;color:#968b7f;padding-top:2px;border-top:1px solid rgba(255,255,255,0.08)}
  .isl-dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--off);margin-right:5px;vertical-align:middle}
  .isl-dot.live{background:var(--live);box-shadow:0 0 8px var(--live)}
  .isl-dot.wait{background:var(--wait)}

  /* ---- Main Classic Hi-Fi Deck ---- */
  .deck{
    width:100%;max-width:404px;
    background:linear-gradient(180deg,var(--deck-2) 0%,var(--deck) 100%);
    border:1px solid var(--line);
    border-top:3px solid var(--wood-trim);
    border-bottom:3px solid var(--wood-trim);
    border-radius:22px;
    padding:20px 20px 18px;
    box-shadow:0 24px 56px var(--shadow),inset 0 1px 0 rgba(255,255,255,0.08);
    transition:background .3s ease,border-color .3s ease,box-shadow .3s ease;
  }
  .deck-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px}
  .brand-wrap{display:flex;flex-direction:column}
  .brand{font-size:19px;font-weight:700;letter-spacing:.18em;color:var(--silver-hi)}
  .brand-sub{font-size:10px;letter-spacing:.16em;text-transform:uppercase;color:var(--bronze);margin-top:2px}
  .status-pill{
    display:flex;align-items:center;gap:6px;padding:5px 11px;border-radius:999px;
    background:var(--chip);border:1px solid var(--line);font-size:11px;color:var(--muted);
  }
  .dot{width:7px;height:7px;border-radius:50%;background:var(--off)}
  .dot.live{background:var(--live);box-shadow:0 0 8px var(--live)}
  .dot.wait{background:var(--wait)}

  /* Classic finish selector */
  .themes{
    display:flex;align-items:center;gap:6px;justify-content:center;
    padding:6px 0 4px;margin-bottom:4px;
  }
  .th-btn{
    display:flex;align-items:center;gap:5px;padding:4px 9px;border-radius:999px;
    border:1px solid var(--line);background:transparent;color:var(--muted);
    font-size:10px;letter-spacing:.06em;cursor:pointer;transition:all .16s ease;
  }
  .th-btn.on{border-color:var(--line-strong);color:var(--ink);background:var(--chip)}
  .swatch{width:9px;height:9px;border-radius:50%;border:1px solid rgba(255,255,255,0.28)}

  /* Circular 360° Spectrum + Round Wooden R Button */
  .dial-stage{
    position:relative;width:288px;height:288px;margin:4px auto 12px;
    display:flex;align-items:center;justify-content:center;
  }
  #spec{position:absolute;top:0;right:0;bottom:0;left:0;inset:0;width:288px;height:288px;display:block}
  .wood-btn{
    position:relative;z-index:2;width:146px;height:146px;border-radius:50%;
    border:none;background:transparent;padding:0;cursor:pointer;
    box-shadow:0 14px 34px rgba(0,0,0,0.46),0 0 0 1px rgba(255,255,255,0.06);
    transition:transform .16s ease,box-shadow .28s ease;
  }
  .wood-btn:active{transform:scale(0.95)}
  .wood-btn.active{
    box-shadow:0 14px 34px rgba(0,0,0,0.52),0 0 0 4px rgba(199,146,86,0.22),0 0 28px rgba(199,146,86,0.26);
  }
  .wood-btn svg{width:100%;height:100%;display:block;border-radius:50%}
  .power-hint{
    text-align:center;font-size:11px;letter-spacing:.12em;text-transform:uppercase;
    color:var(--muted);margin-bottom:16px;
  }
  .power-hint strong{color:var(--bronze);font-weight:600}

  /* Sliders (Continuous Super Ultra <-> Super Stabil + Volume) */
  .ctrl-box{
    background:var(--chip);border:1px solid var(--line);border-radius:14px;
    padding:12px 14px 11px;margin-bottom:10px;
  }
  .ctrl-top{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:8px;font-size:11px}
  .ctrl-label{letter-spacing:.10em;text-transform:uppercase;color:var(--muted)}
  .ctrl-read{color:var(--silver-hi);font-weight:600;font-variant-numeric:tabular-nums}
  .ctrl-read span{color:var(--bronze);margin-left:4px;font-weight:500}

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
  .scale{display:flex;justify-content:space-between;font-size:10px;color:var(--muted);margin-top:6px;letter-spacing:.03em}

  .eq-strip{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin:10px 0 14px}
  .eq-btn{
    padding:7px 4px;border-radius:10px;border:1px solid var(--line);
    background:var(--chip);color:var(--muted);font-size:11px;letter-spacing:.04em;
    cursor:pointer;transition:all .15s ease;
  }
  .eq-btn.on{border-color:var(--line-strong);color:var(--ink);background:linear-gradient(180deg,rgba(199,146,86,0.22),rgba(199,146,86,0.08))}

  .foot{
    border-top:1px solid var(--line);padding-top:11px;
    display:flex;flex-direction:column;gap:5px;font-size:11px;color:var(--muted);
  }
  .foot-row{display:flex;justify-content:space-between;gap:12px}
  .foot-row span:last-child{color:var(--ink);text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:225px}
  .hint-line{margin-top:10px;text-align:center;font-size:10px;color:var(--muted);min-height:13px}
</style>
</head>
<body>

<div id="islandBackdrop" class="island-backdrop"></div>

<!-- Spotify-style Dynamic Island Pop-Up (NO prev/next controls) -->
<div id="island" class="island sans" role="region" aria-label="Resonix Dynamic Island">
  <div id="islandMini" class="island-mini">
    <svg id="islMiniLogo" class="island-logo-sm" viewBox="0 0 200 200" aria-hidden="true"></svg>
    <div class="island-mini-text">
      <div id="islMiniTitle" class="island-mini-title">Resonix</div>
      <div id="islMiniSub" class="island-mini-sub">Ketuk untuk kontrol</div>
    </div>
    <div class="mini-eq" aria-hidden="true">
      <span id="eqb0"></span><span id="eqb1"></span><span id="eqb2"></span><span id="eqb3"></span>
    </div>
  </div>
  <div class="island-full">
    <div class="isl-head">
      <svg id="islFullLogo" class="island-logo-sm" viewBox="0 0 200 200" aria-hidden="true"></svg>
      <div class="isl-meta">
        <div id="islTitle" class="isl-title">Resonix Audio</div>
        <div id="islSub" class="isl-sub">Menunggu koneksi</div>
      </div>
      <button id="islClose" class="isl-close" aria-label="Tutup pop-up">&times;</button>
    </div>
    <div class="isl-actions">
      <button id="islPower" class="isl-btn">Nyalakan</button>
      <button id="islMute" class="isl-btn">Bisukan</button>
    </div>
    <div class="isl-vol-row">
      <button id="islVolDown" class="isl-step" aria-label="Volume turun">&minus;</button>
      <input id="islVol" class="hifi" type="range" min="0" max="150" value="100">
      <button id="islVolUp" class="isl-step" aria-label="Volume naik">+</button>
      <span id="islVolVal" class="isl-vol-val">100%</span>
    </div>
    <div class="isl-eq-row">
      <button class="isl-eq on" data-eq="flat">Flat</button>
      <button class="isl-eq" data-eq="warm">Warm</button>
      <button class="isl-eq" data-eq="vocal">Vocal</button>
      <button class="isl-eq" data-eq="bass">Bass</button>
    </div>
    <div class="isl-foot">
      <span><span id="islDot" class="isl-dot"></span><span id="islStatus">Siap</span></span>
      <span id="islDelayTxt">85 ms &middot; Cepat</span>
    </div>
  </div>
</div>

<!-- Main Classic Hi-Fi Deck -->
<main class="deck">
  <header class="deck-head">
    <div class="brand-wrap">
      <div class="brand">RESONIX</div>
      <div class="brand-sub sans">Classic Audio Bridge</div>
    </div>
    <div class="status-pill sans">
      <span id="dot" class="dot"></span>
      <span id="statusText">Siap</span>
    </div>
  </header>

  <nav class="themes sans" aria-label="Gaya klasik">
    <button class="th-btn on" data-theme="walnut"><span class="swatch" style="background:linear-gradient(135deg,#6f482c,#c79256)"></span>Walnut</button>
    <button class="th-btn" data-theme="mahogany"><span class="swatch" style="background:linear-gradient(135deg,#6a2d24,#ce8e60)"></span>Mahogany</button>
    <button class="th-btn" data-theme="marantz"><span class="swatch" style="background:linear-gradient(135deg,#e8e1d5,#5e3e27)"></span>Marantz</button>
    <button class="th-btn" data-theme="graphite"><span class="swatch" style="background:linear-gradient(135deg,#3b3e45,#cfd4da)"></span>Graphite</button>
  </nav>

  <section class="dial-stage" aria-label="Kontrol utama dan spektrum">
    <canvas id="spec" width="576" height="576"></canvas>
    <button id="playBtn" class="wood-btn" aria-label="Nyalakan atau matikan audio">
      <svg id="mainLogo" viewBox="0 0 200 200"></svg>
    </button>
  </section>
  <div id="powerHint" class="power-hint sans">Ketuk logo kayu <strong>R</strong> untuk menyalakan</div>

  <!-- Continuous Sliding Latency Fader: Super Ultra <-> Super Stabil -->
  <div class="ctrl-box sans">
    <div class="ctrl-top">
      <span class="ctrl-label">Stabilitas / Buffer</span>
      <span class="ctrl-read"><span id="delayMs" style="color:var(--silver-hi);margin:0">85</span> ms<span id="delayTier">&middot; Cepat</span></span>
    </div>
    <input id="delaySlider" class="hifi" type="range" min="25" max="240" step="5" value="85">
    <div class="scale">
      <span>Super Ultra</span>
      <span>Seimbang</span>
      <span>Super Stabil</span>
    </div>
  </div>

  <!-- Classic Volume Fader -->
  <div class="ctrl-box sans">
    <div class="ctrl-top">
      <span class="ctrl-label">Volume</span>
      <span id="volVal" class="ctrl-read">100%</span>
    </div>
    <input id="vol" class="hifi" type="range" min="0" max="150" value="100">
  </div>

  <!-- Analog Tone / EQ Presets -->
  <div class="eq-strip sans" role="group" aria-label="Tone EQ">
    <button class="eq-btn on" data-eq="flat">Flat</button>
    <button class="eq-btn" data-eq="warm">Warm</button>
    <button class="eq-btn" data-eq="vocal">Vocal</button>
    <button class="eq-btn" data-eq="bass">Bass</button>
  </div>

  <footer class="foot sans">
    <div class="foot-row"><span>Sumber</span><span id="devName">Menunggu koneksi</span></div>
    <div class="foot-row"><span>Format</span><span id="fmtInfo">48.0 kHz &middot; Stereo 16-bit</span></div>
    <div class="foot-row"><span>Pendengar</span><span id="listenerCnt">-</span></div>
  </footer>
  <div id="hintLine" class="hint-line sans"></div>
</main>

<audio id="keepAlive" playsinline webkit-playsinline loop preload="auto" style="display:none"></audio>

<script>
(() => {
  /* Build shared Walnut-Wood + Brushed-Silver rightward-wave 'R' medallion SVG */
  function medallionInner(uid) {
    return (
      '<defs>' +
        '<radialGradient id="bz' + uid + '" cx="28%" cy="22%" r="78%">' +
          '<stop offset="0%" stop-color="#e9ebee"/>' +
          '<stop offset="42%" stop-color="#9ca0a7"/>' +
          '<stop offset="78%" stop-color="#5d6066"/>' +
          '<stop offset="100%" stop-color="#c9ccd1"/>' +
        '</radialGradient>' +
        '<radialGradient id="wd' + uid + '" cx="34%" cy="28%" r="74%">' +
          '<stop offset="0%" stop-color="#6b472d"/>' +
          '<stop offset="56%" stop-color="#3f2718"/>' +
          '<stop offset="100%" stop-color="#22150d"/>' +
        '</radialGradient>' +
        '<linearGradient id="sl' + uid + '" x1="0%" y1="0%" x2="80%" y2="100%">' +
          '<stop offset="0%" stop-color="#f2f3f5"/>' +
          '<stop offset="58%" stop-color="#cfd3d8"/>' +
          '<stop offset="100%" stop-color="#9fa4ac"/>' +
        '</linearGradient>' +
        '<linearGradient id="br' + uid + '" x1="0%" y1="0%" x2="100%" y2="100%">' +
          '<stop offset="0%" stop-color="#e3be8e"/>' +
          '<stop offset="100%" stop-color="#b47d43"/>' +
        '</linearGradient>' +
        '<clipPath id="cl' + uid + '"><circle cx="100" cy="100" r="82"/></clipPath>' +
      '</defs>' +
      '<circle cx="100" cy="100" r="97" fill="url(#bz' + uid + ')"/>' +
      '<circle cx="100" cy="100" r="84" fill="#170f0a"/>' +
      '<circle cx="100" cy="100" r="82" fill="url(#wd' + uid + ')"/>' +
      /* Organic wood-grain rings curving around the central R contour */
      '<g clip-path="url(#cl' + uid + ')" fill="none" stroke-linecap="round" opacity="0.46">' +
        '<path d="M12,62 C64,46 112,48 164,74 C178,82 186,92 192,102" stroke="#1f120a" stroke-width="4.2"/>' +
        '<path d="M10,82 C52,66 116,60 156,90 C172,104 176,120 188,136" stroke="#855a3b" stroke-width="2.1"/>' +
        '<path d="M12,106 C58,92 104,88 144,114 C162,126 170,148 186,162" stroke="#1c1009" stroke-width="3.6"/>' +
        '<path d="M14,132 C54,118 98,118 134,144 C150,156 164,168 180,178" stroke="#7d5336" stroke-width="2.2"/>' +
        '<path d="M22,158 C64,144 108,148 146,174" stroke="#1b0f08" stroke-width="3.4"/>' +
        '<path d="M28,42 C72,30 124,34 172,58" stroke="#81583a" stroke-width="1.9"/>' +
        '<ellipse cx="100" cy="96" rx="46" ry="38" stroke="#26160c" stroke-width="2.6"/>' +
        '<ellipse cx="100" cy="96" rx="28" ry="22" stroke="#7f5639" stroke-width="1.7"/>' +
      '</g>' +
      /* Engraved R shadow + brushed silver R + warm bronze rightward waves */
      '<g transform="translate(1.5,3)" fill="none" stroke="#140b06" stroke-linecap="round" stroke-linejoin="round" opacity="0.62">' +
        '<path d="M62,56 L62,146" stroke-width="15"/>' +
        '<path d="M62,56 C108,52 132,62 132,82 C132,100 112,108 82,109" stroke-width="14"/>' +
        '<path d="M92,109 C106,120 120,134 133,147" stroke-width="14"/>' +
        '<path d="M80,79 C94,73 106,75 113,84" stroke-width="8"/>' +
        '<path d="M137,64 C147,76 148,93 138,106" stroke-width="7.5"/>' +
        '<path d="M149,73 C156,82 156,92 149,101" stroke-width="5.2"/>' +
      '</g>' +
      '<g fill="none" stroke-linecap="round" stroke-linejoin="round">' +
        '<path d="M62,56 L62,146" stroke="url(#sl' + uid + ')" stroke-width="14.5"/>' +
        '<path d="M62,56 C108,52 132,62 132,82 C132,100 112,108 82,109" stroke="url(#sl' + uid + ')" stroke-width="13.5"/>' +
        '<path d="M92,109 C106,120 120,134 133,147" stroke="url(#sl' + uid + ')" stroke-width="13.5"/>' +
        '<path d="M80,79 C94,73 106,75 113,84" stroke="url(#br' + uid + ')" stroke-width="7.5"/>' +
        '<path d="M137,64 C147,76 148,93 138,106" stroke="url(#br' + uid + ')" stroke-width="7.2"/>' +
        '<path d="M149,73 C156,82 156,92 149,101" stroke="url(#br' + uid + ')" stroke-width="5.0"/>' +
      '</g>'
    );
  }

  document.getElementById('mainLogo').innerHTML = medallionInner('m');
  document.getElementById('islMiniLogo').innerHTML = medallionInner('s');
  document.getElementById('islFullLogo').innerHTML = medallionInner('f');

  const EQ_PRESETS = {
    flat:  { low: 0,   high: 0   },
    warm:  { low: 3.5, high: -2.0 },
    vocal: { low: -2.5, high: 3.5 },
    bass:  { low: 6.5, high: 0.5 },
  };

  function delayTierName(ms) {
    if (ms <= 50)  return 'Super Ultra';
    if (ms <= 85)  return 'Cepat';
    if (ms <= 135) return 'Seimbang';
    if (ms <= 185) return 'Stabil';
    return 'Super Stabil';
  }

  const root = document.documentElement;
  const playBtn = document.getElementById('playBtn');
  const dot = document.getElementById('dot');
  const statusText = document.getElementById('statusText');
  const powerHint = document.getElementById('powerHint');
  const devName = document.getElementById('devName');
  const fmtInfo = document.getElementById('fmtInfo');
  const listenerCnt = document.getElementById('listenerCnt');
  const hintLine = document.getElementById('hintLine');
  const delaySlider = document.getElementById('delaySlider');
  const delayMs = document.getElementById('delayMs');
  const delayTier = document.getElementById('delayTier');
  const vol = document.getElementById('vol');
  const volVal = document.getElementById('volVal');
  const canvas = document.getElementById('spec');
  const ctx2d = canvas.getContext('2d');
  const keepAlive = document.getElementById('keepAlive');

  // Tiny 0.5s silent PCM WAV data URI to bypass iOS Silent switch & keep background playback alive
  (function initSilentWav() {
    try {
      const sr = 8000, frames = 4000, dataBytes = frames * 2;
      const ab = new ArrayBuffer(44 + dataBytes);
      const dv = new DataView(ab);
      const ws = (off, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(off + i, s.charCodeAt(i)); };
      ws(0, 'RIFF'); dv.setUint32(4, 36 + dataBytes, true); ws(8, 'WAVE');
      ws(12, 'fmt '); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true);
      dv.setUint16(22, 1, true); dv.setUint32(24, sr, true); dv.setUint32(28, sr * 2, true);
      dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
      ws(36, 'data'); dv.setUint32(40, dataBytes, true);
      const u8 = new Uint8Array(ab);
      let bin = '';
      for (let i = 0; i < u8.length; i++) bin += String.fromCharCode(u8[i]);
      keepAlive.src = 'data:audio/wav;base64,' + btoa(bin);
    } catch (_) {}
  })();

  // Dynamic Island elements
  const island = document.getElementById('island');
  const islandBackdrop = document.getElementById('islandBackdrop');
  const islMini = document.getElementById('islandMini');
  const islMiniLogo = document.getElementById('islMiniLogo');
  const islMiniTitle = document.getElementById('islMiniTitle');
  const islMiniSub = document.getElementById('islMiniSub');
  const islTitle = document.getElementById('islTitle');
  const islSub = document.getElementById('islSub');
  const islClose = document.getElementById('islClose');
  const islPower = document.getElementById('islPower');
  const islMute = document.getElementById('islMute');
  const islVol = document.getElementById('islVol');
  const islVolVal = document.getElementById('islVolVal');
  const islVolDown = document.getElementById('islVolDown');
  const islVolUp = document.getElementById('islVolUp');
  const islDot = document.getElementById('islDot');
  const islStatus = document.getElementById('islStatus');
  const islDelayTxt = document.getElementById('islDelayTxt');
  const eqBars = [0, 1, 2, 3].map(i => document.getElementById('eqb' + i));

  let running = false;
  let muted = false;
  let lastVolume = 100;
  let currentEq = 'flat';
  let currentDevice = 'Menunggu koneksi';
  let ws = null;
  let audioCtx = null;
  let lowFilter = null;
  let highFilter = null;
  let gainNode = null;
  let analyser = null;
  let freqData = null;
  let sampleRate = 48000;
  let nextTime = 0;
  let targetDelay = Number(delaySlider.value) / 1000;
  let reconnectTimer = null;
  let wakeLock = null;
  let rafId = 0;

  const BARS = 64;
  const smoothBars = new Float32Array(BARS);

  function getCssVar(name) {
    return getComputedStyle(root).getPropertyValue(name).trim();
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
    drawDial();
  }

  function setStatus(mode, text) {
    const cls = mode === 'live' ? 'live' : mode === 'wait' ? 'wait' : '';
    dot.className = 'dot ' + cls;
    islDot.className = 'isl-dot ' + cls;
    statusText.textContent = text;
    islStatus.textContent = text;
    islMiniTitle.textContent = mode === 'live' ? 'Resonix · Live' : 'Resonix';
    islMiniSub.textContent = mode === 'live' ? currentDevice : text;
    islMiniLogo.classList.toggle('pulse', mode === 'live');
  }

  function updatePowerUI() {
    playBtn.classList.toggle('active', running);
    islPower.classList.toggle('on', running);
    islPower.textContent = running ? 'Matikan' : 'Nyalakan';
    powerHint.innerHTML = running
      ? 'Aktif &mdash; ketuk logo <strong>R</strong> untuk mematikan'
      : 'Ketuk logo kayu <strong>R</strong> untuk menyalakan';
  }

  function setVolume(valPct) {
    const v = Math.max(0, Math.min(150, Math.round(Number(valPct))));
    vol.value = String(v);
    islVol.value = String(v);
    volVal.textContent = v + '%';
    islVolVal.textContent = v + '%';
    if (v > 0) {
      lastVolume = v;
      if (muted) {
        muted = false;
        islMute.classList.remove('muted');
        islMute.textContent = 'Bisukan';
      }
    }
    if (gainNode) {
      gainNode.gain.value = muted ? 0 : (v / 100);
    }
  }

  function toggleMute() {
    muted = !muted;
    islMute.classList.toggle('muted', muted);
    islMute.textContent = muted ? 'Bunyikan' : 'Bisukan';
    if (gainNode) {
      gainNode.gain.value = muted ? 0 : (Number(vol.value) / 100);
    }
    if (!muted && Number(vol.value) === 0) {
      setVolume(lastVolume || 100);
    }
  }

  function applyEq(presetName) {
    const p = EQ_PRESETS[presetName] || EQ_PRESETS.flat;
    currentEq = presetName;
    document.querySelectorAll('.eq-btn,.isl-eq').forEach(b => b.classList.toggle('on', b.dataset.eq === presetName));
    if (lowFilter) lowFilter.gain.value = p.low;
    if (highFilter) highFilter.gain.value = p.high;
    try { localStorage.setItem('resonix_eq', presetName); } catch (_) {}
  }

  function applyDelay(ms) {
    const v = Math.max(25, Math.min(240, Number(ms)));
    targetDelay = v / 1000;
    const tier = delayTierName(v);
    delayMs.textContent = String(v);
    delayTier.textContent = ' · ' + tier;
    islDelayTxt.textContent = v + ' ms · ' + tier;
    try { localStorage.setItem('resonix_delay', String(v)); } catch (_) {}
  }

  function drawDial() {
    const w = canvas.width, h = canvas.height;
    const cx = w / 2, cy = h / 2;
    const baseR = 166;
    const maxLen = 88;
    const specA = getCssVar('--spec-a') || '#cfd3d9';
    const specB = getCssVar('--spec-b') || '#c79256';
    const mutedCol = getCssVar('--muted') || '#9e958a';

    ctx2d.clearRect(0, 0, w, h);

    // Subtle analog dial ring
    ctx2d.strokeStyle = 'rgba(207,211,217,0.16)';
    ctx2d.lineWidth = 2;
    ctx2d.beginPath();
    ctx2d.arc(cx, cy, baseR - 6, 0, Math.PI * 2);
    ctx2d.stroke();

    if (running && analyser && freqData) {
      analyser.getByteFrequencyData(freqData);
    }

    // 64 radial bars around the wooden R medallion
    let eqEnergy = [0, 0, 0, 0];
    for (let i = 0; i < BARS; i++) {
      let target = 0;
      if (running && freqData) {
        // Mirror across left/right halves for classic symmetrical hi-fi balance
        const halfIdx = i < BARS / 2 ? i : (BARS - 1 - i);
        const bin = Math.min(freqData.length - 1, Math.floor(halfIdx * 2.2) + 1);
        target = freqData[bin] / 255.0;
        if (i < 4) eqEnergy[i] = target;
      }
      smoothBars[i] = smoothBars[i] * 0.72 + target * 0.28;
      if (smoothBars[i] < 0.008) smoothBars[i] = 0;

      const angle = (i / BARS) * Math.PI * 2 - Math.PI / 2;
      const cos = Math.cos(angle), sin = Math.sin(angle);
      const isMajor = (i % 8 === 0);
      const len = running
        ? (10 + Math.pow(smoothBars[i], 1.15) * maxLen)
        : (isMajor ? 14 : 6);

      const x1 = cx + cos * baseR;
      const y1 = cy + sin * baseR;
      const x2 = cx + cos * (baseR + len);
      const y2 = cy + sin * (baseR + len);

      ctx2d.beginPath();
      ctx2d.moveTo(x1, y1);
      ctx2d.lineTo(x2, y2);
      ctx2d.lineCap = 'round';
      ctx2d.lineWidth = running ? 4.5 : (isMajor ? 3 : 2);
      if (running) {
        const barGrad = ctx2d.createLinearGradient(x1, y1, x2, y2);
        barGrad.addColorStop(0, specA);
        barGrad.addColorStop(1, specB);
        ctx2d.strokeStyle = barGrad;
        ctx2d.globalAlpha = 0.42 + smoothBars[i] * 0.58;
      } else {
        ctx2d.strokeStyle = mutedCol;
        ctx2d.globalAlpha = isMajor ? 0.55 : 0.28;
      }
      ctx2d.stroke();
    }
    ctx2d.globalAlpha = 1;

    // Mirror real energy to the 4 mini EQ bars inside the Dynamic Island pill
    for (let k = 0; k < 4; k++) {
      const hPx = running ? Math.round(4 + Math.min(1, eqEnergy[k] * 1.45) * 10) : 4;
      eqBars[k].style.height = hPx + 'px';
    }

    if (running) {
      rafId = requestAnimationFrame(drawDial);
    }
  }

  function setupAudio() {
    try {
      if (navigator.audioSession && 'type' in navigator.audioSession) {
        navigator.audioSession.type = 'playback';
      }
    } catch (_) {}
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      try {
        audioCtx = new AC({ latencyHint: 'interactive' });
      } catch (_) {
        audioCtx = new AC();
      }
      lowFilter = audioCtx.createBiquadFilter();
      lowFilter.type = 'lowshelf';
      lowFilter.frequency.value = 140;
      highFilter = audioCtx.createBiquadFilter();
      highFilter.type = 'highshelf';
      highFilter.frequency.value = 4500;
      gainNode = audioCtx.createGain();
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.72;
      freqData = new Uint8Array(analyser.frequencyBinCount);

      lowFilter.connect(highFilter);
      highFilter.connect(gainNode);
      gainNode.connect(analyser);
      analyser.connect(audioCtx.destination);

      applyEq(currentEq);
      gainNode.gain.value = muted ? 0 : (Number(vol.value) / 100);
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
    // Synchronously unlock iOS/Safari Web Audio with a 1-sample silent buffer
    try {
      const uBuf = audioCtx.createBuffer(1, 1, audioCtx.sampleRate || 48000);
      const uSrc = audioCtx.createBufferSource();
      uSrc.buffer = uBuf;
      uSrc.connect(audioCtx.destination);
      uSrc.start(0);
    } catch (_) {}
    nextTime = 0;
  }

  function playPcmChunk(arrayBuf) {
    if (!audioCtx || !running || !arrayBuf || arrayBuf.byteLength < 4) return;
    const safeLen = arrayBuf.byteLength - (arrayBuf.byteLength % 4);
    const pcm = new Int16Array(arrayBuf, 0, safeLen >> 1);
    const frames = pcm.length >> 1;
    if (frames <= 0) return;

    const now = audioCtx.currentTime;
    if (nextTime < now + 0.01) {
      nextTime = now + targetDelay;
    } else if (nextTime > now + targetDelay + 0.14) {
      nextTime = now + targetDelay;
      return;
    }

    const buf = audioCtx.createBuffer(2, frames, sampleRate);
    const chL = buf.getChannelData(0);
    const chR = buf.getChannelData(1);
    const inv = 1 / 32768;
    for (let i = 0, j = 0; i < frames; i++, j += 2) {
      chL[i] = pcm[j] * inv;
      chR[i] = pcm[j + 1] * inv;
    }
    const src = audioCtx.createBufferSource();
    src.buffer = buf;
    src.connect(lowFilter);
    src.start(nextTime);
    nextTime += buf.duration;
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

  function updateMediaSession(title) {
    try {
      if (!('mediaSession' in navigator)) return;
      const svgArt = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">' + medallionInner('ms') + '</svg>';
      const artUrl = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svgArt);
      navigator.mediaSession.metadata = new MediaMetadata({
        title: 'Resonix Live',
        artist: title || 'Laptop Audio',
        artwork: [{ src: artUrl, sizes: '200x200', type: 'image/svg+xml' }],
      });
      navigator.mediaSession.setActionHandler('play', () => { if (!running) start(); });
      navigator.mediaSession.setActionHandler('pause', () => { if (running) stop(); });
      ['previoustrack', 'nexttrack', 'seekbackward', 'seekforward', 'seekto'].forEach(act => {
        try { navigator.mediaSession.setActionHandler(act, null); } catch (_) {}
      });
    } catch (_) {}
  }

  function connectWs() {
    if (!running) return;
    setStatus('wait', 'Menyambung...');
    hintLine.textContent = '';
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const sock = new WebSocket(`${proto}//${location.host}/ws`);
    sock.binaryType = 'arraybuffer';
    ws = sock;

    sock.onopen = () => {
      if (!running) { sock.close(); return; }
      nextTime = 0;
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
            islTitle.textContent = currentDevice;
            islSub.textContent = (sampleRate / 1000).toFixed(1) + ' kHz · Stereo 16-bit';
            fmtInfo.textContent = (sampleRate / 1000).toFixed(1) + ' kHz · Stereo 16-bit';
            if (typeof msg.listeners === 'number') {
              listenerCnt.textContent = String(msg.listeners);
              islSub.textContent = (sampleRate / 1000).toFixed(1) + ' kHz · ' + msg.listeners + ' pendengar';
            }
            if (running) setStatus('live', 'Live');
            updateMediaSession(currentDevice);
            nextTime = 0;
          } else if (msg.type === 'stats' && typeof msg.listeners === 'number') {
            listenerCnt.textContent = String(msg.listeners);
            islSub.textContent = (sampleRate / 1000).toFixed(1) + ' kHz · ' + msg.listeners + ' pendengar';
          }
        } catch (_) {}
      } else if (ev.data instanceof ArrayBuffer) {
        playPcmChunk(ev.data);
      } else if (typeof Blob !== 'undefined' && ev.data instanceof Blob) {
        ev.data.arrayBuffer().then(playPcmChunk).catch(() => {});
      }
    };

    sock.onclose = () => {
      if (ws === sock) ws = null;
      if (running) {
        setStatus('wait', 'Reconnect...');
        clearTimeout(reconnectTimer);
        reconnectTimer = setTimeout(connectWs, 1200);
      } else {
        setStatus('', 'Berhenti');
      }
    };

    sock.onerror = () => {
      hintLine.textContent = 'Koneksi terputus — mencoba menyambung ulang...';
      try { sock.close(); } catch (_) {}
    };
  }

  function start() {
    running = true;
    updatePowerUI();
    try { keepAlive.play().catch(() => {}); } catch (_) {}
    setupAudio();
    if (audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) {
      hintLine.textContent = 'Ketuk sekali lagi jika browser meminta izin suara.';
    }
    requestWakeLock();
    connectWs();
    cancelAnimationFrame(rafId);
    rafId = requestAnimationFrame(drawDial);
  }

  function stop() {
    running = false;
    clearTimeout(reconnectTimer);
    if (ws) { try { ws.close(); } catch (_) {} ws = null; }
    try { keepAlive.pause(); } catch (_) {}
    releaseWakeLock();
    cancelAnimationFrame(rafId);
    smoothBars.fill(0);
    drawDial();
    updatePowerUI();
    hintLine.textContent = '';
    setStatus('', 'Berhenti');
  }

  function expandIsland(open) {
    island.classList.toggle('expanded', open);
    islandBackdrop.classList.toggle('show', open);
  }

  // Event bindings
  playBtn.addEventListener('click', () => running ? stop() : start());
  islPower.addEventListener('click', () => running ? stop() : start());
  islMute.addEventListener('click', toggleMute);
  islMini.addEventListener('click', () => expandIsland(true));
  islClose.addEventListener('click', (e) => { e.stopPropagation(); expandIsland(false); });
  islandBackdrop.addEventListener('click', () => expandIsland(false));

  ['input', 'change'].forEach(evt => {
    vol.addEventListener(evt, () => setVolume(vol.value));
    islVol.addEventListener(evt, () => setVolume(islVol.value));
    delaySlider.addEventListener(evt, () => applyDelay(delaySlider.value));
  });
  islVolDown.addEventListener('click', () => setVolume(Number(vol.value) - 10));
  islVolUp.addEventListener('click', () => setVolume(Number(vol.value) + 10));

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && running) {
      if (audioCtx && (audioCtx.state === 'suspended' || audioCtx.state === 'interrupted')) {
        audioCtx.resume().catch(() => {});
        nextTime = 0;
      }
      try { keepAlive.play().catch(() => {}); } catch (_) {}
      requestWakeLock();
    }
  });

  document.querySelectorAll('.eq-btn,.isl-eq').forEach(btn => {
    btn.addEventListener('click', () => applyEq(btn.dataset.eq));
  });
  document.querySelectorAll('.th-btn').forEach(btn => {
    btn.addEventListener('click', () => applyTheme(btn.dataset.theme));
  });

  // Restore saved preferences
  try {
    const savedTheme = localStorage.getItem('resonix_theme');
    if (savedTheme) applyTheme(savedTheme);
    const savedEq = localStorage.getItem('resonix_eq');
    if (savedEq && EQ_PRESETS[savedEq]) applyEq(savedEq);
    const savedDelay = localStorage.getItem('resonix_delay');
    if (savedDelay) {
      delaySlider.value = savedDelay;
      applyDelay(savedDelay);
    }
  } catch (_) {}

  updatePowerUI();
  applyDelay(delaySlider.value);
  drawDial();
})();
</script>
</body>
</html>
"""


ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
    '<defs>'
    '<radialGradient id="bz" cx="28%" cy="22%" r="78%">'
    '<stop offset="0%" stop-color="#e9ebee"/><stop offset="42%" stop-color="#9ca0a7"/>'
    '<stop offset="78%" stop-color="#5d6066"/><stop offset="100%" stop-color="#c9ccd1"/></radialGradient>'
    '<radialGradient id="wd" cx="34%" cy="28%" r="74%">'
    '<stop offset="0%" stop-color="#6b472d"/><stop offset="56%" stop-color="#3f2718"/>'
    '<stop offset="100%" stop-color="#22150d"/></radialGradient>'
    '<linearGradient id="sl" x1="0%" y1="0%" x2="80%" y2="100%">'
    '<stop offset="0%" stop-color="#f2f3f5"/><stop offset="58%" stop-color="#cfd3d8"/>'
    '<stop offset="100%" stop-color="#9fa4ac"/></linearGradient>'
    '<linearGradient id="br" x1="0%" y1="0%" x2="100%" y2="100%">'
    '<stop offset="0%" stop-color="#e3be8e"/><stop offset="100%" stop-color="#b47d43"/></linearGradient>'
    '<clipPath id="cl"><circle cx="100" cy="100" r="82"/></clipPath>'
    '</defs>'
    '<circle cx="100" cy="100" r="97" fill="url(#bz)"/>'
    '<circle cx="100" cy="100" r="84" fill="#170f0a"/>'
    '<circle cx="100" cy="100" r="82" fill="url(#wd)"/>'
    '<g clip-path="url(#cl)" fill="none" stroke-linecap="round" opacity="0.46">'
    '<path d="M12,62 C64,46 112,48 164,74 C178,82 186,92 192,102" stroke="#1f120a" stroke-width="4.2"/>'
    '<path d="M10,82 C52,66 116,60 156,90 C172,104 176,120 188,136" stroke="#855a3b" stroke-width="2.1"/>'
    '<path d="M12,106 C58,92 104,88 144,114 C162,126 170,148 186,162" stroke="#1c1009" stroke-width="3.6"/>'
    '<ellipse cx="100" cy="96" rx="46" ry="38" stroke="#26160c" stroke-width="2.6"/>'
    '</g>'
    '<g fill="none" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M62,56 L62,146" stroke="url(#sl)" stroke-width="14.5"/>'
    '<path d="M62,56 C108,52 132,62 132,82 C132,100 112,108 82,109" stroke="url(#sl)" stroke-width="13.5"/>'
    '<path d="M92,109 C106,120 120,134 133,147" stroke="url(#sl)" stroke-width="13.5"/>'
    '<path d="M80,79 C94,73 106,75 113,84" stroke="url(#br)" stroke-width="7.5"/>'
    '<path d="M137,64 C147,76 148,93 138,106" stroke="url(#br)" stroke-width="7.2"/>'
    '<path d="M149,73 C156,82 156,92 149,101" stroke="url(#br)" stroke-width="5.0"/>'
    '</g></svg>'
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


class AudioBroadcaster:
    def __init__(self, capture_exe: Optional[str]) -> None:
        self.capture_exe = capture_exe
        self.lock = threading.Lock()
        self.clients: List[queue.Queue[Optional[bytes]]] = []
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

    def config_frame(self) -> bytes:
        msg = json.dumps({
            "type": "config",
            "device": self.device_name,
            "sampleRate": self.sample_rate,
            "channels": 2,
            "bitsPerSample": 16,
            "listeners": self.listener_count(),
        })
        return ws_frame(0x1, msg.encode("utf-8"))

    def stats_frame(self) -> bytes:
        msg = json.dumps({"type": "stats", "listeners": self.listener_count()})
        return ws_frame(0x1, msg.encode("utf-8"))

    def add_client(self) -> queue.Queue[Optional[bytes]]:
        q: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=6)
        with self.lock:
            self.clients.append(q)
        self._broadcast_frame(self.stats_frame())
        self._notify()
        return q

    def remove_client(self, q: queue.Queue[Optional[bytes]]) -> None:
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)
        self._broadcast_frame(self.stats_frame())
        self._notify()

    def _broadcast_frame(self, frame: bytes) -> None:
        with self.lock:
            targets = list(self.clients)
        for q in targets:
            if q.full():
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
            try:
                q.put_nowait(frame)
            except queue.Full:
                pass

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
            for q in self.clients:
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass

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
                            self._broadcast_frame(self.config_frame())
                            self._notify()
                    except json.JSONDecodeError:
                        pass

                # 20 ms stereo s16le chunks
                chunk_bytes = max(4, int(self.sample_rate * 0.02) * 4)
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
                        frame = ws_frame(0x2, bytes(pending[:chunk_bytes]))
                        del pending[:chunk_bytes]
                        self._broadcast_frame(frame)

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

            send_q = hub.add_client()
            send_lock = threading.Lock()
            closed = threading.Event()

            def safe_send(data: bytes) -> bool:
                with send_lock:
                    try:
                        conn.sendall(data)
                        return True
                    except OSError:
                        return False

            # Send initial audio config immediately
            safe_send(hub.config_frame())

            def writer() -> None:
                last_tx = time.monotonic()
                while not closed.is_set() and not hub.stop_event.is_set():
                    try:
                        item = send_q.get(timeout=0.5)
                    except queue.Empty:
                        # Keep iOS Safari & Huawei Wi-Fi sockets alive during silent/paused intervals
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
            finally:
                closed.set()
                try:
                    send_q.put_nowait(None)
                except queue.Full:
                    pass
                hub.remove_client(send_q)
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
