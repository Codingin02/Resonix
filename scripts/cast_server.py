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
    --line:rgba(207,211,217,0.14);--line-strong:rgba(199,146,86,0.48);
    --ink:#ebe7df;--muted:#9e958a;--silver-hi:#eceef1;--bronze:#c79256;
    --live:#6fa87a;--wait:#c79256;--off:#72695f;
    --spec-a:#cfd3d9;--spec-b:#c79256;--shadow:rgba(0,0,0,0.58);
    --fader-track:#0e0a07;--chip:#211812;
  }
  [data-theme="mahogany"]{
    --bg-a:#2c1714;--bg-b:#120908;
    --deck:#1c100e;--deck-2:#291613;--wood-trim:#6a3228;
    --line:rgba(218,205,198,0.14);--line-strong:rgba(206,142,96,0.48);
    --ink:#f0e6de;--muted:#a49087;--silver-hi:#f2ece7;--bronze:#ce8e60;
    --live:#76ad82;--wait:#ce8e60;--off:#77645e;
    --spec-a:#d4ccc6;--spec-b:#ce8e60;--shadow:rgba(0,0,0,0.62);
    --fader-track:#100807;--chip:#241411;
  }
  [data-theme="marantz"]{
    --bg-a:#d9cfc0;--bg-b:#bfb29e;
    --deck:#e8e1d5;--deck-2:#dcd3c3;--wood-trim:#5e3e27;
    --line:rgba(52,38,26,0.15);--line-strong:rgba(138,94,50,0.52);
    --ink:#261c14;--muted:#685b4c;--silver-hi:#261c14;--bronze:#9c6b36;
    --live:#4b7d57;--wait:#9c6b36;--off:#8c8071;
    --spec-a:#5b5e63;--spec-b:#9c6b36;--shadow:rgba(38,26,15,0.28);
    --fader-track:#c7bba8;--chip:#dfd7c9;
  }
  [data-theme="graphite"]{
    --bg-a:#26282d;--bg-b:#111215;
    --deck:#17181b;--deck-2:#202226;--wood-trim:#6f4b30;
    --line:rgba(220,224,230,0.13);--line-strong:rgba(195,148,96,0.46);
    --ink:#eceef0;--muted:#90969e;--silver-hi:#f2f4f6;--bronze:#c39460;
    --live:#6fa87a;--wait:#c39460;--off:#686e77;
    --spec-a:#cfd4da;--spec-b:#c39460;--shadow:rgba(0,0,0,0.62);
    --fader-track:#0d0e10;--chip:#1d1f23;
  }

  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent;margin:0;padding:0}
  button{touch-action:manipulation;font-family:inherit}
  body{
    min-height:100vh;
    min-height:100dvh;
    background:radial-gradient(ellipse at 50% 12%,var(--bg-a) 0%,var(--bg-b) 72%);
    color:var(--ink);
    font-family:Georgia,"Times New Roman",serif;
    display:flex;flex-direction:column;align-items:center;
    padding:calc(env(safe-area-inset-top,0px) + 18px) 14px calc(env(safe-area-inset-bottom,0px) + 24px);
    transition:background .3s ease,color .25s ease;
    overflow-x:hidden;
  }
  .sans{font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}

  .deck{
    width:100%;max-width:404px;
    background:linear-gradient(180deg,var(--deck-2) 0%,var(--deck) 100%);
    border:1px solid var(--line);
    border-top:3px solid var(--wood-trim);
    border-bottom:3px solid var(--wood-trim);
    border-radius:22px;
    padding:18px 18px 16px;
    box-shadow:0 24px 56px var(--shadow),inset 0 1px 0 rgba(255,255,255,0.08);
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

  .themes{display:flex;align-items:center;gap:5px;justify-content:center;margin-bottom:4px;flex-wrap:wrap}
  .th-btn{
    display:flex;align-items:center;gap:5px;padding:4px 9px;border-radius:999px;
    border:1px solid var(--line);background:transparent;color:var(--muted);
    font-size:10px;letter-spacing:.05em;cursor:pointer;transition:all .15s ease;
  }
  .th-btn.on{border-color:var(--line-strong);color:var(--ink);background:var(--chip)}
  .swatch{width:9px;height:9px;border-radius:50%;border:1px solid rgba(255,255,255,0.28)}

  .dial-stage{
    position:relative;width:264px;height:264px;margin:2px auto 12px;
    display:flex;align-items:center;justify-content:center;
  }
  #spec{position:absolute;top:0;right:0;bottom:0;left:0;inset:0;width:264px;height:264px;display:block}
  .wood-btn{
    position:relative;z-index:2;width:136px;height:136px;border-radius:50%;
    border:none;background:transparent;padding:0;cursor:pointer;
    box-shadow:0 14px 32px rgba(0,0,0,0.46),0 0 0 1px rgba(255,255,255,0.06);
    transition:transform .14s ease,box-shadow .24s ease;
  }
  .wood-btn:active{transform:scale(0.95)}
  .wood-btn.active{
    box-shadow:0 14px 32px rgba(0,0,0,0.52),0 0 0 4px rgba(199,146,86,0.24),0 0 26px rgba(199,146,86,0.28);
  }
  .wood-btn svg{width:100%;height:100%;display:block;border-radius:50%}

  .ctrl-box{
    background:var(--chip);border:1px solid var(--line);border-radius:14px;
    padding:11px 13px 10px;margin-bottom:10px;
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

  .seg-row{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:10px;padding-top:9px;border-top:1px solid var(--line)}
  .seg-label{font-size:10px;letter-spacing:.10em;text-transform:uppercase;color:var(--muted);flex-shrink:0}
  .seg{display:grid;grid-template-columns:repeat(3,1fr);gap:4px;flex:1;max-width:250px;background:var(--fader-track);border:1px solid var(--line);border-radius:10px;padding:3px}
  .seg-btn{
    padding:6px 4px;border-radius:7px;border:none;background:transparent;
    color:var(--muted);font-size:11px;font-weight:600;letter-spacing:.03em;cursor:pointer;transition:all .14s ease;
    white-space:nowrap;
  }
  .seg-btn.on{background:linear-gradient(180deg,rgba(199,146,86,0.34),rgba(199,146,86,0.16));color:var(--ink);box-shadow:inset 0 0 0 1px var(--line-strong)}

  .vol-row{display:flex;align-items:center;gap:10px}
  .mute-btn{
    width:32px;height:28px;border-radius:8px;border:1px solid var(--line);
    background:var(--fader-track);color:var(--ink);font-size:13px;cursor:pointer;
    display:flex;align-items:center;justify-content:center;flex-shrink:0;transition:all .14s ease;
  }
  .mute-btn.muted{border-color:#a56f59;background:rgba(165,111,89,0.22);color:#e9bfb0}

  /* 5-Band Graphic EQ (Sliders Only, No Presets) */
  .eq-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}
  .eq-reset{
    border:1px solid var(--line);background:transparent;color:var(--muted);
    font-size:10px;letter-spacing:.08em;text-transform:uppercase;border-radius:6px;padding:3px 8px;cursor:pointer;
  }
  .eq-reset:active{color:var(--ink);border-color:var(--line-strong)}
  .eq-grid{display:grid;grid-template-columns:repeat(5,1fr);gap:4px;padding:2px 0 2px}
  .eq-band{display:flex;flex-direction:column;align-items:center;gap:4px}
  .eq-db{font-size:10px;color:var(--silver-hi);font-variant-numeric:tabular-nums;min-height:13px}
  .eq-slot{position:relative;width:36px;height:112px;display:flex;align-items:center;justify-content:center}
  .eq-slot::before{content:"";position:absolute;left:50%;top:8px;bottom:8px;width:2px;transform:translateX(-50%);background:var(--line);border-radius:1px;pointer-events:none}
  .eq-slot::after{content:"";position:absolute;left:8px;right:8px;top:50%;height:1px;background:var(--line-strong);opacity:.55;pointer-events:none}
  input[type=range].eq-v{
    -webkit-appearance:none;appearance:none;width:104px;height:6px;border-radius:999px;
    background:transparent;outline:none;cursor:pointer;
    transform:rotate(-90deg);touch-action:pan-y;position:relative;z-index:2;
  }
  input[type=range].eq-v::-webkit-slider-runnable-track{
    height:5px;border-radius:999px;background:var(--fader-track);border:1px solid var(--line);
  }
  input[type=range].eq-v::-webkit-slider-thumb{
    -webkit-appearance:none;appearance:none;width:18px;height:18px;border-radius:50%;margin-top:-7px;
    background:radial-gradient(circle at 35% 32%,#f0f1f3 0%,#b8bcc2 55%,#6b6f76 100%);
    border:1.5px solid #3a291c;box-shadow:0 2px 5px rgba(0,0,0,0.45);
  }
  input[type=range].eq-v::-moz-range-track{
    height:5px;border-radius:999px;background:var(--fader-track);border:1px solid var(--line);
  }
  input[type=range].eq-v::-moz-range-thumb{
    width:18px;height:18px;border-radius:50%;
    background:radial-gradient(circle at 35% 32%,#f0f1f3 0%,#b8bcc2 55%,#6b6f76 100%);
    border:1.5px solid #3a291c;box-shadow:0 2px 5px rgba(0,0,0,0.45);
  }
  .eq-hz{font-size:10px;color:var(--muted);letter-spacing:.03em}

  .foot{
    border-top:1px solid var(--line);padding-top:10px;margin-top:2px;
    display:flex;flex-direction:column;gap:4px;font-size:11px;color:var(--muted);
  }
  .foot-row{display:flex;justify-content:space-between;gap:12px}
  .foot-row span:last-child{color:var(--ink);text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:230px}
</style>
</head>
<body>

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

  <section class="dial-stage" aria-label="Spektrum dan tombol daya">
    <canvas id="spec" width="528" height="528"></canvas>
    <button id="playBtn" class="wood-btn" aria-label="Play / Stop">
      <svg id="mainLogo" viewBox="0 0 200 200"></svg>
    </button>
  </section>

  <!-- Stabilitas / Buffer + Kualitas + Mode Suara -->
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

    <div class="seg-row">
      <span class="seg-label">Kualitas</span>
      <div class="seg" role="group" aria-label="Kualitas audio">
        <button class="seg-btn" data-q="sd">SD</button>
        <button class="seg-btn on" data-q="cd">CD</button>
        <button class="seg-btn" data-q="hd">HD</button>
      </div>
    </div>

    <div class="seg-row">
      <span class="seg-label">Mode</span>
      <div class="seg" role="group" aria-label="Mode suara">
        <button class="seg-btn" data-mode="mono">Mono</button>
        <button class="seg-btn on" data-mode="stereo">Stereo</button>
        <button class="seg-btn" data-mode="super">Super Stereo</button>
      </div>
    </div>
  </div>

  <!-- Volume -->
  <div class="ctrl-box sans">
    <div class="ctrl-top">
      <span class="ctrl-label">Volume</span>
      <span id="volVal" class="ctrl-read">100%</span>
    </div>
    <div class="vol-row">
      <button id="muteBtn" class="mute-btn" aria-label="Mute">
        <svg id="muteIcon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>
      </button>
      <input id="vol" class="hifi" type="range" min="0" max="150" value="100">
    </div>
  </div>

  <!-- 5-Band Graphic EQ (Sliders Only) -->
  <div class="ctrl-box sans">
    <div class="eq-head">
      <span class="ctrl-label" style="font-size:11px">Equalizer</span>
      <button id="eqReset" class="eq-reset">Reset</button>
    </div>
    <div class="eq-grid">
      <div class="eq-band">
        <span id="eqv0" class="eq-db">0</span>
        <div class="eq-slot"><input id="eq0" class="eq-v" type="range" min="-12" max="12" step="0.5" value="0" aria-label="60 Hz"></div>
        <span class="eq-hz">60</span>
      </div>
      <div class="eq-band">
        <span id="eqv1" class="eq-db">0</span>
        <div class="eq-slot"><input id="eq1" class="eq-v" type="range" min="-12" max="12" step="0.5" value="0" aria-label="230 Hz"></div>
        <span class="eq-hz">230</span>
      </div>
      <div class="eq-band">
        <span id="eqv2" class="eq-db">0</span>
        <div class="eq-slot"><input id="eq2" class="eq-v" type="range" min="-12" max="12" step="0.5" value="0" aria-label="910 Hz"></div>
        <span class="eq-hz">910</span>
      </div>
      <div class="eq-band">
        <span id="eqv3" class="eq-db">0</span>
        <div class="eq-slot"><input id="eq3" class="eq-v" type="range" min="-12" max="12" step="0.5" value="0" aria-label="3.6 kHz"></div>
        <span class="eq-hz">3.6k</span>
      </div>
      <div class="eq-band">
        <span id="eqv4" class="eq-db">0</span>
        <div class="eq-slot"><input id="eq4" class="eq-v" type="range" min="-12" max="12" step="0.5" value="0" aria-label="12 kHz"></div>
        <span class="eq-hz">12k</span>
      </div>
    </div>
  </div>

  <footer class="foot sans">
    <div class="foot-row"><span>Sumber</span><span id="devName">Menunggu koneksi</span></div>
    <div class="foot-row"><span>Format</span><span id="fmtInfo">CD &middot; 48.0 kHz &middot; 1.5 Mbps</span></div>
    <div class="foot-row"><span>Pendengar</span><span id="listenerCnt">-</span></div>
  </footer>
</main>

<!-- Hidden native media anchors for iOS Dynamic Island / Chrome Notification / Samsung Now Bar -->
<audio id="mediaOut" playsinline webkit-playsinline autoplay style="display:none"></audio>
<audio id="keepAlive" src="/keepalive.wav" playsinline webkit-playsinline loop preload="auto" style="display:none"></audio>

<script>
(() => {
  function medallionInner(uid) {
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
        '<linearGradient id="br' + uid + '" x1="0%" y1="0%" x2="100%" y2="100%">' +
          '<stop offset="0%" stop-color="#e3be8e"/><stop offset="100%" stop-color="#b47d43"/>' +
        '</linearGradient>' +
        '<clipPath id="cl' + uid + '"><circle cx="100" cy="100" r="82"/></clipPath>' +
      '</defs>' +
      '<circle cx="100" cy="100" r="97" fill="url(#bz' + uid + ')"/>' +
      '<circle cx="100" cy="100" r="84" fill="#170f0a"/>' +
      '<circle cx="100" cy="100" r="82" fill="url(#wd' + uid + ')"/>' +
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

  const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent) ||
                (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

  const EQ_BANDS = [
    { freq: 60,    type: 'lowshelf',  q: 1.0 },
    { freq: 230,   type: 'peaking',   q: 1.1 },
    { freq: 910,   type: 'peaking',   q: 1.1 },
    { freq: 3600,  type: 'peaking',   q: 1.1 },
    { freq: 12000, type: 'highshelf', q: 1.0 },
  ];

  const QUALITY_INFO = {
    sd: { label: 'SD · 24.0 kHz · 768 kbps' },
    cd: { label: 'CD · 48.0 kHz · 1.5 Mbps' },
    hd: { label: 'HD · 48.0 kHz Float · 3.1 Mbps' },
  };

  function delayTierName(ms) {
    if (ms <= 45)  return 'Super Ultra';
    if (ms <= 85)  return 'Cepat';
    if (ms <= 140) return 'Seimbang';
    if (ms <= 190) return 'Stabil';
    return 'Super Stabil';
  }

  const root = document.documentElement;
  const playBtn = document.getElementById('playBtn');
  const dot = document.getElementById('dot');
  const statusText = document.getElementById('statusText');
  const devName = document.getElementById('devName');
  const fmtInfo = document.getElementById('fmtInfo');
  const listenerCnt = document.getElementById('listenerCnt');
  const delaySlider = document.getElementById('delaySlider');
  const delayMsEl = document.getElementById('delayMs');
  const delayTierEl = document.getElementById('delayTier');
  const liveBufEl = document.getElementById('liveBuf');
  const vol = document.getElementById('vol');
  const volVal = document.getElementById('volVal');
  const muteBtn = document.getElementById('muteBtn');
  const muteIcon = document.getElementById('muteIcon');
  const eqReset = document.getElementById('eqReset');
  const eqInputs = [0, 1, 2, 3, 4].map(i => document.getElementById('eq' + i));
  const eqVals = [0, 1, 2, 3, 4].map(i => document.getElementById('eqv' + i));
  const canvas = document.getElementById('spec');
  const ctx2d = canvas.getContext('2d');
  const mediaOut = document.getElementById('mediaOut');
  const keepAlive = document.getElementById('keepAlive');

  let running = false;
  let muted = false;
  let lastVolume = 100;
  let quality = 'cd';
  let spatialMode = 'stereo';
  let bufferMs = Number(delaySlider.value) || 80;
  let targetDelay = bufferMs / 1000;
  let eqGains = [0, 0, 0, 0, 0];
  let currentDevice = 'Laptop Audio';
  let sampleRate = 48000;

  let ws = null;
  let reconnectTimer = null;
  let wakeLock = null;
  let rafId = 0;
  let statsTimer = null;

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

  // Live scheduling tracker for instant buffer slider response
  let nextTime = 0;
  let activeSources = [];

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
    statusText.textContent = text;
  }

  function updateFormatLabel() {
    const info = QUALITY_INFO[quality] || QUALITY_INFO.cd;
    fmtInfo.textContent = info.label;
  }

  function sendTune() {
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: 'tune', bufferMs: bufferMs, quality: quality }));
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

    // Immediate audible effect: stop future scheduled chunks beyond new target and re-anchor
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

  function applyQuality(q) {
    if (!QUALITY_INFO[q]) q = 'cd';
    quality = q;
    document.querySelectorAll('[data-q]').forEach(b => b.classList.toggle('on', b.dataset.q === q));
    updateFormatLabel();
    try { localStorage.setItem('resonix_quality', q); } catch (_) {}
    sendTune();
  }

  function applySpatialMode(mode) {
    if (!['mono', 'stereo', 'super'].includes(mode)) mode = 'stereo';
    spatialMode = mode;
    document.querySelectorAll('[data-mode]').forEach(b => b.classList.toggle('on', b.dataset.mode === mode));
    try { localStorage.setItem('resonix_mode', mode); } catch (_) {}
    if (!audioCtx || !mLL) return;
    const t = audioCtx.currentTime;
    const tc = 0.015;
    if (mode === 'mono') {
      mLL.gain.setTargetAtTime(0.5, t, tc);
      mLR.gain.setTargetAtTime(0.5, t, tc);
      mRL.gain.setTargetAtTime(0.5, t, tc);
      mRR.gain.setTargetAtTime(0.5, t, tc);
      haasGain.gain.setTargetAtTime(0.0, t, tc);
    } else if (mode === 'stereo') {
      mLL.gain.setTargetAtTime(1.0, t, tc);
      mLR.gain.setTargetAtTime(0.0, t, tc);
      mRL.gain.setTargetAtTime(0.0, t, tc);
      mRR.gain.setTargetAtTime(1.0, t, tc);
      haasGain.gain.setTargetAtTime(0.0, t, tc);
    } else {
      // Super Stereo: strong M/S side boost + high-passed 9ms Haas cross-delay for wide stage
      mLL.gain.setTargetAtTime(1.405, t, tc);
      mLR.gain.setTargetAtTime(-0.545, t, tc);
      mRL.gain.setTargetAtTime(-0.545, t, tc);
      mRR.gain.setTargetAtTime(1.405, t, tc);
      haasGain.gain.setTargetAtTime(0.24, t, tc);
    }
  }

  function formatDb(v) {
    const n = Number(v);
    if (Math.abs(n) < 0.05) return '0';
    return (n > 0 ? '+' : '') + (Number.isInteger(n) ? String(n) : n.toFixed(1));
  }

  function applyEqBand(idx, valDb) {
    const v = Math.max(-12, Math.min(12, Math.round(Number(valDb) * 2) / 2));
    eqGains[idx] = v;
    eqInputs[idx].value = String(v);
    eqVals[idx].textContent = formatDb(v);
    if (eqNodes[idx] && audioCtx) {
      eqNodes[idx].gain.setTargetAtTime(v, audioCtx.currentTime, 0.012);
    }
    try { localStorage.setItem('resonix_eq5', JSON.stringify(eqGains)); } catch (_) {}
  }

  function setVolume(valPct) {
    const v = Math.max(0, Math.min(150, Math.round(Number(valPct))));
    vol.value = String(v);
    volVal.textContent = v + '%';
    if (v > 0) {
      lastVolume = v;
      if (muted) {
        muted = false;
        muteBtn.classList.remove('muted');
      }
    }
    updateMuteIcon();
    if (gainNode && audioCtx) {
      gainNode.gain.setTargetAtTime(muted ? 0 : (v / 100), audioCtx.currentTime, 0.012);
    }
  }

  function updateMuteIcon() {
    const isSilenced = muted || Number(vol.value) === 0;
    muteIcon.innerHTML = isSilenced
      ? '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/>'
      : '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>';
  }

  function toggleMute() {
    muted = !muted;
    muteBtn.classList.toggle('muted', muted);
    if (!muted && Number(vol.value) === 0) setVolume(lastVolume || 100);
    updateMuteIcon();
    if (gainNode && audioCtx) {
      gainNode.gain.setTargetAtTime(muted ? 0 : (Number(vol.value) / 100), audioCtx.currentTime, 0.012);
    }
  }

  function drawDial() {
    const w = canvas.width, h = canvas.height;
    const cx = w / 2, cy = h / 2;
    const baseR = 154;
    const maxLen = 82;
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
      ctx2d.lineWidth = running ? 4.2 : (isMajor ? 2.8 : 1.9);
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

      // Spatial M/S matrix + high-passed 9 ms Haas cross-side stage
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

      // High-passed Haas cross-delay keeps bass centered & solid while widening highs/mids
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

      // 5-band graphic EQ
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

      // Gentle soft limiter prevents clipping during Super Stereo or +dB EQ boost
      limiter = audioCtx.createDynamicsCompressor();
      limiter.threshold.value = -3;
      limiter.knee.value = 12;
      limiter.ratio.value = 6;
      limiter.attack.value = 0.003;
      limiter.release.value = 0.12;

      gainNode = audioCtx.createGain();
      gainNode.gain.value = muted ? 0 : (Number(vol.value) / 100);

      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.72;
      freqData = new Uint8Array(analyser.frequencyBinCount);

      eqNodes[eqNodes.length - 1].connect(limiter);
      limiter.connect(gainNode);
      gainNode.connect(analyser);

      // Route to native OS <audio> element on Android/Huawei for real Media Notification / Now Bar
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

    // Play 1-sample silent unlock buffer synchronously inside user gesture
    try {
      const uBuf = audioCtx.createBuffer(1, 1, audioCtx.sampleRate || 48000);
      const uSrc = audioCtx.createBufferSource();
      uSrc.buffer = uBuf;
      uSrc.connect(audioCtx.destination);
      uSrc.start(0);
    } catch (_) {}

    // Acquire native OS playback anchor (Chrome 5s rule + iOS Dynamic Island & Silent switch bypass)
    keepAlive.volume = 0.01;
    try { keepAlive.play().catch(() => {}); } catch (_) {}
    if (usingMediaStream && mediaOut.srcObject) {
      mediaOut.volume = 1.0;
      const p = mediaOut.play();
      if (p && typeof p.catch === 'function') {
        p.catch(() => {
          // Fallback directly to AudioContext destination if browser blocks srcObject play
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
    const tag = new Uint8Array(arrayBuf, 0, 1)[0];
    // Copy slice starting at byte 1 so Float32Array/Int16Array are guaranteed 4-byte aligned!
    const payload = arrayBuf.slice(1);

    let frameRate = sampleRate;
    let frames = 0;
    let buf = null;

    if (tag === 0x03) {
      // HD: 48 kHz stereo float32
      const f32 = new Float32Array(payload, 0, Math.floor(payload.byteLength / 8) * 2);
      frames = f32.length >> 1;
      if (frames <= 0) return;
      buf = audioCtx.createBuffer(2, frames, frameRate);
      const chL = buf.getChannelData(0), chR = buf.getChannelData(1);
      for (let i = 0, j = 0; i < frames; i++, j += 2) {
        chL[i] = f32[j];
        chR[i] = f32[j + 1];
      }
    } else if (tag === 0x02 || tag === 0x01) {
      // SD (0x02): 24 kHz stereo int16 | CD (0x01): 48 kHz stereo int16
      frameRate = (tag === 0x02) ? Math.round(sampleRate / 2) : sampleRate;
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
            if (typeof msg.listeners === 'number') listenerCnt.textContent = String(msg.listeners);
            updateFormatLabel();
            if (running) {
              setStatus('live', 'Live');
              updateMediaSession(true);
            }
            nextTime = 0;
          } else if (msg.type === 'stats' && typeof msg.listeners === 'number') {
            listenerCnt.textContent = String(msg.listeners);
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
    setupAudio();
    updateMediaSession(true);
    requestWakeLock();
    connectWs();
    clearInterval(statsTimer);
    statsTimer = setInterval(() => {
      if (!running || !audioCtx) { liveBufEl.textContent = ''; return; }
      const qMs = Math.max(0, Math.round((nextTime - audioCtx.currentTime) * 1000));
      liveBufEl.textContent = 'Live: ' + qMs + ' ms';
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

  // Keep UI synchronized if paused from OS Dynamic Island / notification shade
  mediaOut.addEventListener('pause', () => { if (running && usingMediaStream) stop(); });
  keepAlive.addEventListener('pause', () => { if (running && !usingMediaStream) stop(); });

  playBtn.addEventListener('click', () => running ? stop() : start());
  muteBtn.addEventListener('click', toggleMute);

  ['input', 'change'].forEach(evt => {
    vol.addEventListener(evt, () => setVolume(vol.value));
    delaySlider.addEventListener(evt, () => applyDelay(delaySlider.value));
    eqInputs.forEach((inp, idx) => {
      inp.addEventListener(evt, () => applyEqBand(idx, inp.value));
    });
  });

  eqReset.addEventListener('click', () => {
    for (let i = 0; i < 5; i++) applyEqBand(i, 0);
  });

  document.querySelectorAll('[data-q]').forEach(btn => {
    btn.addEventListener('click', () => applyQuality(btn.dataset.q));
  });
  document.querySelectorAll('[data-mode]').forEach(btn => {
    btn.addEventListener('click', () => applySpatialMode(btn.dataset.mode));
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

  // Restore saved preferences
  try {
    const st = localStorage.getItem('resonix_theme'); if (st) applyTheme(st);
    const sq = localStorage.getItem('resonix_quality'); if (sq) applyQuality(sq);
    const sm = localStorage.getItem('resonix_mode'); if (sm) applySpatialMode(sm);
    const sd = localStorage.getItem('resonix_delay');
    if (sd) { delaySlider.value = sd; applyDelay(sd); }
    const se = localStorage.getItem('resonix_eq5');
    if (se) {
      const arr = JSON.parse(se);
      if (Array.isArray(arr) && arr.length === 5) {
        arr.forEach((v, i) => applyEqBand(i, v));
      }
    }
  } catch (_) {}

  applyDelay(delaySlider.value);
  updateFormatLabel();
  updateMuteIcon();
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


def encode_audio_variant(raw_f32: bytes, quality: str) -> bytes:
    """Prefix 1-byte format tag: 0x01=CD (48k i16), 0x02=SD (24k i16), 0x03=HD (48k f32)."""
    if quality == "hd":
        return b"\x03" + raw_f32

    if _np is not None:
        arr = _np.frombuffer(raw_f32, dtype="<f4")
        frames = (arr.size // 2) * 2
        stereo = arr[:frames].reshape(-1, 2)
        if quality == "sd":
            even = (stereo.shape[0] // 2) * 2
            dec = 0.5 * (stereo[:even:2] + stereo[1:even:2])
            clipped = _np.clip(dec, -1.0, 1.0)
            i16 = (clipped * 32767.0).astype("<i2")
            return b"\x02" + i16.tobytes()
        clipped = _np.clip(stereo, -1.0, 1.0)
        i16 = (clipped * 32767.0).astype("<i2")
        return b"\x01" + i16.tobytes()

    # Pure-Python fallback
    floats = struct.unpack("<" + "f" * (len(raw_f32) // 4), raw_f32)
    if quality == "sd":
        out = bytearray()
        n = len(floats) // 4
        for i in range(n):
            l = 0.5 * (floats[i * 4] + floats[i * 4 + 2])
            r = 0.5 * (floats[i * 4 + 1] + floats[i * 4 + 3])
            l = -1.0 if l < -1.0 else (1.0 if l > 1.0 else l)
            r = -1.0 if r < -1.0 else (1.0 if r > 1.0 else r)
            out += struct.pack("<hh", int(l * 32767), int(r * 32767))
        return b"\x02" + bytes(out)

    out = bytearray()
    for i in range(0, (len(floats) // 2) * 2, 2):
        l = floats[i]
        r = floats[i + 1]
        l = -1.0 if l < -1.0 else (1.0 if l > 1.0 else l)
        r = -1.0 if r < -1.0 else (1.0 if r > 1.0 else r)
        out += struct.pack("<hh", int(l * 32767), int(r * 32767))
    return b"\x01" + bytes(out)


class ClientState:
    def __init__(self) -> None:
        self.quality: str = "cd"
        self.buffer_ms: int = 80
        self.max_frames: int = 11
        self.q: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=48)
        self.qlock = threading.Lock()

    def set_tune(self, buffer_ms: Optional[int], quality: Optional[str]) -> None:
        if quality in ("sd", "cd", "hd"):
            self.quality = quality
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

    def config_frame(self) -> bytes:
        msg = json.dumps({
            "type": "config",
            "device": self.device_name,
            "sampleRate": self.sample_rate,
            "channels": 2,
            "bitsPerSample": 32,
            "format": "f32",
            "listeners": self.listener_count(),
        })
        return ws_frame(0x1, msg.encode("utf-8"))

    def stats_frame(self) -> bytes:
        msg = json.dumps({"type": "stats", "listeners": self.listener_count()})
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

                # 10 ms stereo float32 chunks (8 bytes per frame -> 3840 bytes @ 48 kHz)
                chunk_bytes = max(16, (int(self.sample_rate * 0.01) // 2) * 2 * 8)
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
                    elif opcode == 0x1:  # text control message (tune buffer/quality)
                        try:
                            msg = json.loads(payload.decode("utf-8", errors="ignore"))
                            if msg.get("type") == "tune":
                                cs.set_tune(msg.get("bufferMs"), msg.get("quality"))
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
