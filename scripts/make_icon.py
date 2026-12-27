#!/usr/bin/env python3
"""Generate Resonix's iconic 'Acoustic Pulse Link' logo (speed + wireless sound connection).

Matte obsidian-titanium badge (zero wood, zero letter 'R', zero neon blue/purple):
  - Two balanced facing brushed-silver acoustic bridge arcs (Laptop <-> HP connection)
  - A crisp warm copper-amber waveform-bolt pulse slicing instantaneously across the center
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import List, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

SIZE = 512
SS = 4
HI = SIZE * SS  # 2048x2048 supersampling
CX = CY = SIZE / 2.0
SCALE = HI / 200.0

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
OUT_ICO = ASSETS_DIR / "resonix.ico"
OUT_WOOD_ICO = ASSETS_DIR / "resonix_wood.ico"
OUT_PULSE_ICO = ASSETS_DIR / "resonix_pulse.ico"
OUT_PNG_256 = ASSETS_DIR / "resonix_256.png"

Pt = Tuple[float, float]


def polar(ox: float, oy: float, r: float, deg: float) -> Pt:
    rad = math.radians(deg)
    return (ox + r * math.cos(rad), oy + r * math.sin(rad))


def _quad(p0: Pt, p1: Pt, p2: Pt, steps: int = 8) -> List[Pt]:
    out: List[Pt] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        out.append((
            mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0],
            mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1],
        ))
    return out


def arc_ribbon(ox: float, oy: float, r_in: float, r_out: float, deg0: float, deg1: float, fillet: float = 2.6) -> List[Pt]:
    th = r_out - r_in
    f = min(fillet, th * 0.46)
    da_o = math.degrees(f / r_out)
    da_i = math.degrees(f / r_in)
    steps = 48
    pts: List[Pt] = []
    pts.extend(_quad(polar(ox, oy, r_out - f, deg0), polar(ox, oy, r_out, deg0), polar(ox, oy, r_out, deg0 + da_o)))
    for i in range(1, steps):
        a = (deg0 + da_o) + (deg1 - deg0 - 2 * da_o) * (i / steps)
        pts.append(polar(ox, oy, r_out, a))
    pts.extend(_quad(polar(ox, oy, r_out, deg1 - da_o), polar(ox, oy, r_out, deg1), polar(ox, oy, r_out - f, deg1)))
    pts.extend(_quad(polar(ox, oy, r_in + f, deg1), polar(ox, oy, r_in, deg1), polar(ox, oy, r_in, deg1 - da_i)))
    for i in range(1, steps):
        a = (deg1 - da_i) - (deg1 - deg0 - 2 * da_i) * (i / steps)
        pts.append(polar(ox, oy, r_in, a))
    pts.extend(_quad(polar(ox, oy, r_in, deg0 + da_i), polar(ox, oy, r_in, deg0), polar(ox, oy, r_in + f, deg0)))
    return pts


def build_base_badge() -> Image.Image:
    y, x = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    dx = x - CX
    dy = y - CY
    r = np.sqrt(dx * dx + dy * dy)
    theta = np.arctan2(dy, dx)

    # Matte brushed obsidian-charcoal center disc (r < 222)
    grad = np.clip(1.0 - ((dx + 75.0) ** 2 + (dy + 95.0) ** 2) / (410.0 ** 2), 0.0, 1.0)
    fine = 0.5 + 0.5 * np.sin(r * 1.15)
    c_luma = np.clip(18.0 + 26.0 * grad + 2.2 * (fine - 0.5), 14.0, 50.0)
    inner_rgb = np.stack([c_luma * 1.00, c_luma * 1.01, c_luma * 1.04], axis=-1)

    # Subtle radial warm copper glow behind center pulse
    glow = np.exp(-(r / 118.0) ** 2)
    inner_rgb[..., 0] = np.clip(inner_rgb[..., 0] + glow * 26.0, 0, 255)
    inner_rgb[..., 1] = np.clip(inner_rgb[..., 1] + glow * 15.0, 0, 255)
    inner_rgb[..., 2] = np.clip(inner_rgb[..., 2] + glow * 6.0, 0, 255)

    # Precision machined satin titanium bezel (r: 222..246)
    spec_a = 0.5 + 0.5 * np.cos(theta + 2.35)
    spec_b = 0.5 + 0.5 * np.cos(theta - 0.78)
    bt = np.clip((r - 222.0) / 24.0, 0.0, 1.0)
    bevel = np.sin(bt * math.pi)
    m_luma = np.clip(62.0 + 118.0 * (spec_a ** 1.25) * (0.45 + 0.55 * bevel) + 38.0 * (spec_b ** 1.4) * bevel, 48, 232)
    metal_rgb = np.stack([m_luma * 0.99, m_luma * 1.00, m_luma * 1.02], axis=-1)

    groove = np.exp(-((r - 222.0) / 2.2) ** 2)
    outer_edge = np.clip((r - 244.0) / 2.0, 0.0, 1.0)

    rgb = np.where(r[..., None] < 222.0, inner_rgb, metal_rgb)
    rgb = rgb * (1.0 - 0.65 * groove[..., None])
    rgb = rgb * (1.0 - 0.32 * outer_edge[..., None])
    alpha = np.clip((247.5 - r) / 1.4, 0.0, 1.0) * 255.0
    return Image.fromarray(np.dstack([np.clip(rgb, 0, 255), alpha]).astype(np.uint8), mode="RGBA")


def shade_mask(mask_512: Image.Image, mat: str) -> Image.Image:
    y, x = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    a = np.asarray(mask_512, dtype=np.float32)
    if mat == "silver":
        diag = np.clip(1.0 - ((x - 100.0) * 0.35 + (y - 90.0) * 0.85) / 310.0, 0.0, 1.0)
        luma = np.clip(182.0 + 62.0 * diag, 168, 248)
        rgb = np.stack([luma * 0.99, luma * 1.00, luma * 1.02], axis=-1)
    else:
        # Crisp warm copper-amber speed pulse gradient (left gold -> right rich copper)
        t = np.clip((x - 130.0) / 252.0, 0.0, 1.0)
        rgb = np.stack([
            244.0 - 26.0 * t,
            188.0 - 52.0 * t,
            98.0 - 38.0 * t,
        ], axis=-1)

    pad = np.pad(a, 2, mode="constant")
    a_nw = pad[0:SIZE, 0:SIZE] / 255.0
    a_se = pad[4:SIZE + 4, 4:SIZE + 4] / 255.0
    self_n = a / 255.0
    rim_hi = np.clip((self_n - a_nw) * 1.15, 0.0, 1.0)
    rim_lo = np.clip((self_n - a_se) * 1.15, 0.0, 1.0)
    rgb = np.clip(rgb + rim_hi[..., None] * 36.0 - rim_lo[..., None] * 32.0, 0, 255)
    return Image.fromarray(np.dstack([rgb, a]).astype(np.uint8), mode="RGBA")


def build_shapes():
    """Shared normalized 200x200 shapes for both raster icon and SVG."""
    # Two outer + two inner facing acoustic bridge arcs (symmetric left <-> right)
    silver_polys = [
        arc_ribbon(100, 100, 58, 67, 134, 226, fillet=3.8),    # left outer arc
        arc_ribbon(100, 100, 41, 49, 138, 222, fillet=3.4),    # left inner arc
        arc_ribbon(100, 100, 41, 49, -42, 42, fillet=3.4),     # right inner arc
        arc_ribbon(100, 100, 58, 67, -46, 46, fillet=3.8),     # right outer arc
    ]
    # Center acoustic waveform-bolt (speed + live audio pulse bridging left -> right)
    pulse_line = [
        (71.0, 100.0),
        (81.0, 100.0),
        (90.5, 69.0),
        (100.0, 131.0),
        (109.5, 78.0),
        (118.5, 100.0),
        (129.0, 100.0),
    ]
    return silver_polys, pulse_line


def render_icon() -> Image.Image:
    silver_polys, pulse_line = build_shapes()
    m_all = Image.new("L", (HI, HI), 0)
    m_sil = Image.new("L", (HI, HI), 0)
    m_amb = Image.new("L", (HI, HI), 0)
    d_all = ImageDraw.Draw(m_all)
    d_sil = ImageDraw.Draw(m_sil)
    d_amb = ImageDraw.Draw(m_amb)

    for poly in silver_polys:
        pts = [(px * SCALE, py * SCALE) for (px, py) in poly]
        d_sil.polygon(pts, fill=255)
        d_all.polygon(pts, fill=255)

    # Crisp smooth rounded-join waveform bolt stroke
    w_px = 8.8 * SCALE
    rad = w_px / 2.0
    spts = [(px * SCALE, py * SCALE) for (px, py) in pulse_line]
    for i in range(len(spts) - 1):
        d_amb.line([spts[i], spts[i + 1]], fill=255, width=int(round(w_px)))
        d_all.line([spts[i], spts[i + 1]], fill=255, width=int(round(w_px)))
    for (px, py) in spts:
        d_amb.ellipse((px - rad, py - rad, px + rad, py + rad), fill=255)
        d_all.ellipse((px - rad, py - rad, px + rad, py + rad), fill=255)

    ms_all = m_all.resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    ms_sil = m_sil.resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    ms_amb = m_amb.resize((SIZE, SIZE), Image.Resampling.LANCZOS)

    base = build_base_badge()
    canvas = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    sh_c = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    sh_c.putalpha(base.split()[3].filter(ImageFilter.GaussianBlur(radius=7)).point(lambda p: int(p * 0.55)))
    canvas.alpha_composite(sh_c, (0, 4))
    canvas.alpha_composite(base, (0, 0))

    # Subtle ambient amber glow under pulse bolt
    glow_a = ms_amb.filter(ImageFilter.GaussianBlur(radius=14)).point(lambda p: int(p * 0.42))
    glow_img = Image.new("RGBA", (SIZE, SIZE), (235, 166, 86, 0))
    glow_img.putalpha(glow_a)
    canvas.alpha_composite(glow_img, (0, 0))

    # Crisp dark depth shadow under metal shapes
    r_sh = Image.new("RGBA", (SIZE, SIZE), (4, 5, 6, 0))
    r_sh.putalpha(ms_all.filter(ImageFilter.GaussianBlur(radius=6)).point(lambda p: int(p * 0.70)))
    canvas.alpha_composite(r_sh, (0, 4))

    canvas.alpha_composite(shade_mask(ms_sil, "silver"))
    canvas.alpha_composite(shade_mask(ms_amb, "amber"))
    return canvas


def main() -> int:
    img = render_icon()
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    img_256 = img.resize((256, 256), Image.Resampling.LANCZOS)
    for ico in (OUT_ICO, OUT_WOOD_ICO, OUT_PULSE_ICO):
        img_256.save(ico, format="ICO", sizes=sizes)
        print(f"OUT_OK {ico} ({ico.stat().st_size} bytes)")
    img_256.save(OUT_PNG_256, format="PNG")
    print(f"OUT_OK {OUT_PNG_256} ({OUT_PNG_256.stat().st_size} bytes)")

    if len(sys.argv) > 1:
        preview = Path(sys.argv[1])
        preview.parent.mkdir(parents=True, exist_ok=True)
        bg = Image.new("RGBA", (SIZE, SIZE), (28, 29, 34, 255))
        bg.alpha_composite(img)
        bg.convert("RGB").save(preview, format="PNG")
        print(f"PREVIEW_OK {preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
