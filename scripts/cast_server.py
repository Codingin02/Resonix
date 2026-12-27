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
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="theme-color" content="#0b0f1c">
<title>Resonix</title>
<style>
  :root{--bg:#0b0f1c;--card:#13192d;--line:#232c48;--text:#eef2ff;--muted:#8892b0;--p1:#a855f7;--p2:#22d3ee;--ok:#34d399;--warn:#fbbf24}
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent;margin:0;padding:0}
  body{min-height:100dvh;background:radial-gradient(circle at 50% 18%,#1b1638 0%,var(--bg) 62%);color:var(--text);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;display:flex;align-items:center;justify-content:center;padding:20px}
  .card{width:100%;max-width:390px;background:rgba(19,25,45,.86);border:1px solid var(--line);border-radius:26px;padding:28px 22px 24px;backdrop-filter:blur(12px);box-shadow:0 24px 60px rgba(0,0,0,.45)}
  .top{display:flex;align-items:center;justify-content:space-between;margin-bottom:26px}
  .brand{font-size:18px;font-weight:700;letter-spacing:.14em;background:linear-gradient(90deg,var(--p1),var(--p2));-webkit-background-clip:text;background-clip:text;color:transparent}
  .badge{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);background:#0f1526;border:1px solid var(--line);border-radius:999px;padding:5px 11px}
  .dot{width:7px;height:7px;border-radius:50%;background:var(--muted)}
  .dot.live{background:var(--ok);box-shadow:0 0 10px var(--ok)}
  .dot.wait{background:var(--warn)}
  .stage{display:flex;flex-direction:column;align-items:center;gap:20px;margin-bottom:22px}
  .play-btn{position:relative;width:116px;height:116px;border-radius:50%;border:none;cursor:pointer;background:linear-gradient(135deg,var(--p1),var(--p2));display:flex;align-items:center;justify-content:center;box-shadow:0 12px 34px rgba(139,92,246,.42);transition:transform .16s ease,box-shadow .16s ease}
  .play-btn:active{transform:scale(.94)}
  .play-btn::before{content:"";position:absolute;inset:4px;border-radius:50%;background:#11172a}
  .play-btn svg{position:relative;z-index:1;width:40px;height:40px;fill:var(--text)}
  .play-btn.active{box-shadow:0 0 0 8px rgba(34,211,238,.12),0 14px 40px rgba(34,211,238,.36)}
  canvas{width:100%;height:56px;display:block;border-radius:12px;background:#0e1424;border:1px solid #1b243d}
  .row{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px}
  .lbl{font-size:12px;color:var(--muted);min-width:54px}
  input[type=range]{flex:1;accent-color:var(--p2);height:6px;cursor:pointer}
  .val{font-size:12px;color:var(--text);font-variant-numeric:tabular-nums;min-width:38px;text-align:right}
  .pills{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:18px}
  .pill{border:1px solid var(--line);background:#0f1526;color:var(--muted);border-radius:12px;padding:9px 6px;font-size:12px;font-weight:600;cursor:pointer;text-align:center;transition:all .15s}
  .pill.on{border-color:var(--p2);color:var(--text);background:linear-gradient(135deg,rgba(168,85,247,.22),rgba(34,211,238,.2))}
  .meta{border-top:1px solid var(--line);padding-top:13px;display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--muted)}
  .meta-row{display:flex;justify-content:space-between;gap:10px}
  .meta-row span:last-child{color:#cbd5e1;text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:210px}
</style>
</head>
<body>
<div class="card">
  <div class="top">
    <div class="brand">RESONIX</div>
    <div class="badge"><span id="dot" class="dot"></span><span id="statusText">Siap</span></div>
  </div>
  <div class="stage">
    <button id="playBtn" class="play-btn" aria-label="Play or Stop">
      <svg id="iconPlay" viewBox="0 0 24 24"><path d="M8 5.5v13l10-6.5z"/></svg>
      <svg id="iconStop" viewBox="0 0 24 24" style="display:none"><rect x="7" y="7" width="10" height="10" rx="2"/></svg>
    </button>
    <canvas id="wave" width="640" height="112"></canvas>
  </div>
  <div class="row">
    <span class="lbl">Volume</span>
    <input id="vol" type="range" min="0" max="150" value="100">
    <span id="volVal" class="val">100%</span>
  </div>
  <div class="pills">
    <button class="pill" data-ms="50">Ultra<br><small>50 ms</small></button>
    <button class="pill on" data-ms="90">Normal<br><small>90 ms</small></button>
    <button class="pill" data-ms="160">Stabil<br><small>160 ms</small></button>
  </div>
  <div class="meta">
    <div class="meta-row"><span>Sumber</span><span id="devName">Menunggu koneksi</span></div>
    <div class="meta-row"><span>Format</span><span id="fmtInfo">-</span></div>
    <div class="meta-row"><span>Pendengar</span><span id="listenerCnt">-</span></div>
  </div>
</div>
<script>
(() => {
  const playBtn = document.getElementById('playBtn');
  const iconPlay = document.getElementById('iconPlay');
  const iconStop = document.getElementById('iconStop');
  const dot = document.getElementById('dot');
  const statusText = document.getElementById('statusText');
  const devName = document.getElementById('devName');
  const fmtInfo = document.getElementById('fmtInfo');
  const listenerCnt = document.getElementById('listenerCnt');
  const vol = document.getElementById('vol');
  const volVal = document.getElementById('volVal');
  const canvas = document.getElementById('wave');
  const ctx2d = canvas.getContext('2d');

  let running = false;
  let ws = null;
  let audioCtx = null;
  let gainNode = null;
  let analyser = null;
  let sampleRate = 48000;
  let nextTime = 0;
  let targetDelay = 0.09;
  let reconnectTimer = null;
  let wakeLock = null;
  let rafId = 0;

  function setStatus(mode, text) {
    dot.className = 'dot ' + (mode === 'live' ? 'live' : mode === 'wait' ? 'wait' : '');
    statusText.textContent = text;
  }

  function updateIcons() {
    playBtn.classList.toggle('active', running);
    iconPlay.style.display = running ? 'none' : 'block';
    iconStop.style.display = running ? 'block' : 'none';
  }

  function drawIdle() {
    const w = canvas.width, h = canvas.height;
    ctx2d.clearRect(0, 0, w, h);
    ctx2d.strokeStyle = 'rgba(136,146,176,0.28)';
    ctx2d.lineWidth = 3;
    ctx2d.beginPath();
    ctx2d.moveTo(0, h / 2);
    ctx2d.lineTo(w, h / 2);
    ctx2d.stroke();
  }

  function drawWave() {
    if (!running || !analyser) { drawIdle(); return; }
    const data = new Uint8Array(analyser.fftSize);
    analyser.getByteTimeDomainData(data);
    const w = canvas.width, h = canvas.height;
    ctx2d.clearRect(0, 0, w, h);
    const grad = ctx2d.createLinearGradient(0, 0, w, 0);
    grad.addColorStop(0, '#a855f7');
    grad.addColorStop(1, '#22d3ee');
    ctx2d.strokeStyle = grad;
    ctx2d.lineWidth = 3;
    ctx2d.beginPath();
    const step = w / data.length;
    for (let i = 0; i < data.length; i++) {
      const y = (data[i] / 128.0) * (h / 2);
      if (i === 0) ctx2d.moveTo(0, y);
      else ctx2d.lineTo(i * step, y);
    }
    ctx2d.stroke();
    rafId = requestAnimationFrame(drawWave);
  }

  function setupAudio() {
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      audioCtx = new AC({ latencyHint: 'interactive' });
      gainNode = audioCtx.createGain();
      gainNode.gain.value = Number(vol.value) / 100;
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      gainNode.connect(analyser);
      analyser.connect(audioCtx.destination);
    }
    if (audioCtx.state === 'suspended') {
      audioCtx.resume().catch(() => {});
    }
    nextTime = 0;
  }

  function playPcmChunk(arrayBuf) {
    if (!audioCtx || !running) return;
    const pcm = new Int16Array(arrayBuf);
    const frames = pcm.length >> 1;
    if (frames <= 0) return;

    const now = audioCtx.currentTime;
    if (nextTime < now + 0.01) {
      nextTime = now + targetDelay;
    } else if (nextTime > now + targetDelay + 0.12) {
      // Drift too far ahead: drop chunk and snap back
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
    src.connect(gainNode);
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
      if ('mediaSession' in navigator) {
        navigator.mediaSession.metadata = new MediaMetadata({ title: title || 'Resonix', artist: 'Laptop Audio' });
        navigator.mediaSession.setActionHandler('play', () => { if (!running) start(); });
        navigator.mediaSession.setActionHandler('pause', () => { if (running) stop(); });
      }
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
      setStatus('live', 'Live');
    };

    sock.onmessage = (ev) => {
      if (typeof ev.data === 'string') {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === 'config') {
            sampleRate = msg.sampleRate || 48000;
            devName.textContent = msg.device || 'Default Audio';
            fmtInfo.textContent = `${(sampleRate / 1000).toFixed(1)} kHz · Stereo 16-bit`;
            if (typeof msg.listeners === 'number') listenerCnt.textContent = String(msg.listeners);
            updateMediaSession(msg.device || 'Resonix');
            nextTime = 0;
          } else if (msg.type === 'stats' && typeof msg.listeners === 'number') {
            listenerCnt.textContent = String(msg.listeners);
          }
        } catch (_) {}
      } else if (ev.data instanceof ArrayBuffer) {
        playPcmChunk(ev.data);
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
      setStatus('wait', 'Koneksi gagal, coba lagi...');
      try { sock.close(); } catch (_) {}
    };
  }

  function start() {
    running = true;
    updateIcons();
    setupAudio();
    if (audioCtx && audioCtx.state === 'suspended') {
      setStatus('wait', 'Ketuk lagi untuk izinkan audio');
    }
    requestWakeLock();
    connectWs();
    cancelAnimationFrame(rafId);
    rafId = requestAnimationFrame(drawWave);
  }

  function stop() {
    running = false;
    clearTimeout(reconnectTimer);
    if (ws) { try { ws.close(); } catch (_) {} ws = null; }
    releaseWakeLock();
    cancelAnimationFrame(rafId);
    drawIdle();
    updateIcons();
    setStatus('', 'Berhenti');
  }

  playBtn.addEventListener('click', () => running ? stop() : start());
  vol.addEventListener('input', () => {
    volVal.textContent = `${vol.value}%`;
    if (gainNode) gainNode.gain.value = Number(vol.value) / 100;
  });
  document.querySelectorAll('.pill').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.pill').forEach(b => b.classList.remove('on'));
      btn.classList.add('on');
      targetDelay = Number(btn.dataset.ms) / 1000;
      nextTime = 0;
    });
  });

  drawIdle();
})();
</script>
</body>
</html>
"""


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
                while not closed.is_set() and not hub.stop_event.is_set():
                    try:
                        item = send_q.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    if item is None:
                        break
                    if not safe_send(item):
                        break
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
        sys.stdout.write("  \x1b[36mRESONIX\x1b[0m  \x1b[90mlaptop -> hp\x1b[0m\n\n")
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
