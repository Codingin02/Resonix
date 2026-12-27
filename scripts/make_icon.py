#!/usr/bin/env python3
"""Generate Resonix's walnut-wood & brushed-silver Noice+Spotify concentric 'R' icon."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import List, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

SIZE = 512
CX = CY = SIZE / 2.0
SCALE_200 = SIZE / 200.0
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
OUT_ICO = ASSETS_DIR / "resonix.ico"
OUT_WOOD_ICO = ASSETS_DIR / "resonix_wood.ico"
OUT_WAVE_ICO = ASSETS_DIR / "resonix_wave.ico"
OUT_NOICE_ICO = ASSETS_DIR / "resonix_noice.ico"
OUT_PNG_256 = ASSETS_DIR / "resonix_256.png"

# Focal origin for Noice-style ±30° concentric rightward soundwave fan (200x200 space)
FAN_OX = 22.0
FAN_OY = 100.0


def polar(r: float, deg: float, ox: float = FAN_OX, oy: float = FAN_OY) -> Tuple[float, float]:
    rad = math.radians(deg)
    return (ox + r * math.cos(rad), oy + r * math.sin(rad))


def arc_pts(
    ox: float,
    oy: float,
    r: float,
    deg_start: float,
    deg_end: float,
    steps: int = 90,
) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        ang = math.radians(deg_start + (deg_end - deg_start) * t)
        pts.append((ox + r * math.cos(ang), oy + r * math.sin(ang)))
    return pts


def line_pts(p0: Tuple[float, float], p1: Tuple[float, float], steps: int = 40) -> List[Tuple[float, float]]:
    return [
        (p0[0] + (p1[0] - p0[0]) * (i / steps), p0[1] + (p1[1] - p0[1]) * (i / steps))
        for i in range(steps + 1)
    ]


def quad_pts(
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    steps: int = 32,
) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append((
            mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0],
            mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1],
        ))
    return pts


def build_wave_specs() -> List[dict]:
    """Exact shared 200x200 geometry for raster icon & SVG paths:
    1 small lead wave (left) -> compact rounded Noice-style R (mid-left) -> 2 larger expanding waves (right).
    """
    r2_top = polar(53.0, -31.0)     # (67.4, 72.7)
    # Smoothly rounded 'R' bowl rising gently along the Noice fan (-26° -> 0°)
    b_p1 = (84.0, 64.5)
    b_ctrl1 = (97.5, 58.2)          # soft rounded upper-right shoulder
    b_p2 = (99.4, 74.5)
    b_ctrl2 = (101.8, 96.5)         # curved lower-right chin into waist
    b_p3 = (85.0, 99.6)
    waist = (75.0, 100.2)
    leg_start = (76.2, 100.8)
    leg_ctrl = (85.5, 114.5)
    leg_end = polar(79.0, 28.0)     # (91.8, 137.1) aligned with concentric fan

    w1_s, w1_e = polar(31.0, -34.0), polar(31.0, 34.0)
    w2_s, w2_e = polar(53.0, -31.0), polar(53.0, 31.0)
    w4_s, w4_e = polar(103.0, -30.0), polar(103.0, 30.0)
    w5_s, w5_e = polar(127.0, -29.0), polar(127.0, 29.0)

    return [
        {
            "name": "w1",
            "layer": "pewter",
            "grad": "pw",
            "width": 7.6,
            "pts": arc_pts(FAN_OX, FAN_OY, 31.0, -34.0, 34.0),
            "svg_d": f"M{w1_s[0]:.1f},{w1_s[1]:.1f} A31,31 0 0,1 {w1_e[0]:.1f},{w1_e[1]:.1f}",
        },
        {
            "name": "r_spine",
            "layer": "silver",
            "grad": "sl",
            "width": 9.4,
            "pts": arc_pts(FAN_OX, FAN_OY, 53.0, -31.0, 31.0),
            "svg_d": f"M{w2_s[0]:.1f},{w2_s[1]:.1f} A53,53 0 0,1 {w2_e[0]:.1f},{w2_e[1]:.1f}",
        },
        {
            "name": "r_bowl",
            "layer": "silver",
            "grad": "sl",
            "width": 9.4,
            "pts": (
                line_pts(r2_top, b_p1, 28)
                + quad_pts(b_p1, b_ctrl1, b_p2, 32)[1:]
                + quad_pts(b_p2, b_ctrl2, b_p3, 36)[1:]
                + line_pts(b_p3, waist, 20)[1:]
            ),
            "svg_d": (
                f"M{r2_top[0]:.1f},{r2_top[1]:.1f} "
                f"L{b_p1[0]:.1f},{b_p1[1]:.1f} "
                f"Q{b_ctrl1[0]:.1f},{b_ctrl1[1]:.1f} {b_p2[0]:.1f},{b_p2[1]:.1f} "
                f"Q{b_ctrl2[0]:.1f},{b_ctrl2[1]:.1f} {b_p3[0]:.1f},{b_p3[1]:.1f} "
                f"L{waist[0]:.1f},{waist[1]:.1f}"
            ),
        },
        {
            "name": "r_leg",
            "layer": "silver",
            "grad": "sl",
            "width": 9.4,
            "pts": quad_pts(leg_start, leg_ctrl, leg_end, 44),
            "svg_d": (
                f"M{leg_start[0]:.1f},{leg_start[1]:.1f} "
                f"Q{leg_ctrl[0]:.1f},{leg_ctrl[1]:.1f} {leg_end[0]:.1f},{leg_end[1]:.1f}"
            ),
        },
        {
            "name": "w4",
            "layer": "pewter",
            "grad": "pw",
            "width": 10.0,
            "pts": arc_pts(FAN_OX, FAN_OY, 103.0, -30.0, 30.0),
            "svg_d": f"M{w4_s[0]:.1f},{w4_s[1]:.1f} A103,103 0 0,1 {w4_e[0]:.1f},{w4_e[1]:.1f}",
        },
        {
            "name": "w5",
            "layer": "champagne",
            "grad": "ch",
            "width": 10.6,
            "pts": arc_pts(FAN_OX, FAN_OY, 127.0, -29.0, 29.0),
            "svg_d": f"M{w5_s[0]:.1f},{w5_s[1]:.1f} A127,127 0 0,1 {w5_e[0]:.1f},{w5_e[1]:.1f}",
        },
    ]


WAVE_SPECS = build_wave_specs()


def draw_round_stroke(
    draw: ImageDraw.ImageDraw,
    pts: List[Tuple[float, float]],
    width: float,
    val: int = 255,
) -> None:
    """Draw a smooth rounded-cap, rounded-join uniform capsule stroke on a mask."""
    r = max(1.0, width / 2.0)
    for x, y in pts:
        draw.ellipse((x - r, y - r, x + r, y + r), fill=val)


def build_wave_r_masks() -> Tuple[Image.Image, Image.Image, Image.Image, Image.Image]:
    """Render the Noice+Spotify concentric 'R' fan onto supersampled masks."""
    s = 2  # 1024x1024 supersampling for crisp anti-aliasing
    scale = SCALE_200 * s
    layers = {
        "silver": Image.new("L", (SIZE * s, SIZE * s), 0),
        "pewter": Image.new("L", (SIZE * s, SIZE * s), 0),
        "champagne": Image.new("L", (SIZE * s, SIZE * s), 0),
    }
    draws = {k: ImageDraw.Draw(v) for k, v in layers.items()}

    for spec in WAVE_SPECS:
        scaled_pts = [(p[0] * scale, p[1] * scale) for p in spec["pts"]]
        draw_round_stroke(draws[spec["layer"]], scaled_pts, spec["width"] * scale)

    full_np = np.zeros((SIZE * s, SIZE * s), dtype=np.uint8)
    for m in layers.values():
        full_np = np.maximum(full_np, np.asarray(m, dtype=np.uint8))
    full_m = Image.fromarray(full_np, mode="L")

    return (
        full_m.resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        layers["silver"].resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        layers["pewter"].resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        layers["champagne"].resize((SIZE, SIZE), Image.Resampling.LANCZOS),
    )


def render_icon() -> Image.Image:
    y, x = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    dx = x - CX
    dy = y - CY
    r = np.sqrt(dx * dx + dy * dy)
    theta = np.arctan2(dy, dx)

    r_full, r_silver, r_pewter, r_champagne = build_wave_r_masks()

    # Multi-scale smooth mark field so concentric wood rings flow organically around the emblem
    r_blur_1 = np.asarray(r_full.filter(ImageFilter.GaussianBlur(radius=12)), dtype=np.float32) / 255.0
    r_blur_2 = np.asarray(r_full.filter(ImageFilter.GaussianBlur(radius=34)), dtype=np.float32) / 255.0
    r_blur_3 = np.asarray(r_full.filter(ImageFilter.GaussianBlur(radius=68)), dtype=np.float32) / 255.0

    # --- 1. Rich Classic Walnut Wood Face with subtle concentric growth-ring grain ---
    fx = dx * 0.90 + dy * 0.44
    fy = -dx * 0.44 + dy * 0.90
    ring_warp = 0.55 * np.sin(theta * 2.0 + 0.4) + 0.28 * np.cos(theta * 3.0 - 0.6)
    rings = (np.sqrt((fx * 0.80) ** 2 + (fy * 1.10) ** 2) * 0.044) + ring_warp * 0.16
    r_contour_bend = 1.65 * r_blur_2 + 1.15 * r_blur_3 + 0.65 * r_blur_1
    phase = rings + r_contour_bend

    g1 = 0.5 + 0.5 * np.sin(phase * math.pi * 2.0)
    g2 = 0.5 + 0.5 * np.sin((phase * 2.3 + fy * 0.011) * math.pi * 2.0)
    fibers = 0.5 + 0.5 * np.sin(fy * 0.48 + np.sin(fx * 0.036) * 2.0)
    wood_t = np.clip(0.56 * np.power(g1, 0.86) + 0.28 * g2 + 0.16 * fibers, 0.0, 1.0)

    grain_echo = np.clip(r_blur_2 * (1.0 - r_blur_1), 0.0, 1.0)
    wood_t = np.clip(wood_t * (1.0 - 0.16 * grain_echo), 0.0, 1.0)

    w_r = 44.0 + 96.0 * wood_t
    w_g = 28.0 + 59.0 * wood_t
    w_b = 17.0 + 34.0 * wood_t

    light = np.clip(1.14 - 0.44 * ((dx + 85.0) ** 2 + (dy + 95.0) ** 2) / (340.0**2), 0.62, 1.16)
    vig = np.clip(1.0 - 0.35 * np.power(np.clip(r / 214.0, 0.0, 1.0), 3.1), 0.64, 1.0)
    wood_rgb = np.clip(np.stack([w_r * light * vig, w_g * light * vig, w_b * light * vig], axis=-1), 0, 255)

    # --- 2. Machined Brushed-Silver / Pewter Bezel Ring ---
    spec = 0.55 + 0.45 * np.cos(theta + 2.35)
    spec_opp = 0.5 + 0.5 * np.cos(theta - 0.80)
    bezel_t = np.clip((r - 210.0) / 36.0, 0.0, 1.0)
    bevel = np.sin(bezel_t * math.pi)
    fine_lathe = 0.5 + 0.5 * np.sin(r * 1.4)
    m_luma = np.clip(74.0 + 118.0 * spec * (0.45 + 0.55 * bevel) + 34.0 * spec_opp * bevel + 5.0 * (fine_lathe - 0.5), 54, 238)
    metal_rgb = np.stack([m_luma * 1.01, m_luma * 1.00, m_luma * 0.98], axis=-1)

    groove = np.exp(-((r - 211.0) / 3.2) ** 2)
    outer_rim = np.clip((r - 243.5) / 2.2, 0.0, 1.0)

    rgb = np.where(r[..., None] < 211.0, wood_rgb, metal_rgb)
    rgb = rgb * (1.0 - 0.60 * groove[..., None])
    rgb = rgb * (1.0 - 0.36 * outer_rim[..., None])

    alpha = np.clip((248.0 - r) / 1.6, 0.0, 1.0) * 255.0
    base_img = Image.fromarray(np.dstack([np.clip(rgb, 0, 255), alpha]).astype(np.uint8), mode="RGBA")

    canvas = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    sh_a = base_img.split()[3].filter(ImageFilter.GaussianBlur(radius=6)).point(lambda p: int(p * 0.5))
    sh = Image.new("RGBA", (SIZE, SIZE), (8, 6, 4, 0))
    sh.putalpha(sh_a)
    canvas.alpha_composite(sh, (0, 4))
    canvas.alpha_composite(base_img, (0, 0))

    # --- 3. Foreground Concentric Wave Fan & Compact 'R' ---
    r_sh_a = r_full.filter(ImageFilter.GaussianBlur(radius=9)).point(lambda p: int(p * 0.72))
    r_sh = Image.new("RGBA", (SIZE, SIZE), (12, 7, 4, 0))
    r_sh.putalpha(r_sh_a)
    canvas.alpha_composite(r_sh, (2, 5))

    diag_grad = np.clip(1.0 - ((x - 120.0) * 0.35 + (y - 120.0) * 0.85) / 290.0, 0.0, 1.0)
    satin = 0.5 + 0.5 * np.sin((x * 0.14 - y * 0.18))

    # Compact 'R': bright brushed silver
    sl = np.clip(182.0 + 64.0 * diag_grad + 4.0 * (satin - 0.5), 166, 248)
    canvas.alpha_composite(Image.fromarray(np.clip(np.dstack([
        sl * 1.00, sl * 0.99, sl * 0.96, np.asarray(r_silver, dtype=np.float32),
    ]), 0, 255).astype(np.uint8), mode="RGBA"))

    # Lead small wave & wave 4: satin pewter-silver
    pw = np.clip(154.0 + 54.0 * diag_grad + 3.0 * (satin - 0.5), 136, 218)
    canvas.alpha_composite(Image.fromarray(np.clip(np.dstack([
        pw * 1.03, pw * 0.99, pw * 0.92, np.asarray(r_pewter, dtype=np.float32),
    ]), 0, 255).astype(np.uint8), mode="RGBA"))

    # Wave 5 (outermost large wave): warm champagne-bronze
    wg = np.clip(1.0 - (x - 260.0) / 200.0, 0.0, 1.0)
    canvas.alpha_composite(Image.fromarray(np.clip(np.dstack([
        np.clip(206.0 + 30.0 * wg + 3.0 * (satin - 0.5), 182, 240),
        np.clip(164.0 + 30.0 * wg + 2.0 * (satin - 0.5), 140, 206),
        np.clip(116.0 + 26.0 * wg + 2.0 * (satin - 0.5), 96, 162),
        np.asarray(r_champagne, dtype=np.float32),
    ]), 0, 255).astype(np.uint8), mode="RGBA"))

    return canvas


def main() -> int:
    img = render_icon()
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    img_256 = img.resize((256, 256), Image.Resampling.LANCZOS)
    for ico in (OUT_ICO, OUT_WOOD_ICO, OUT_WAVE_ICO, OUT_NOICE_ICO):
        img_256.save(ico, format="ICO", sizes=sizes)
        print(f"OUT_OK {ico} ({ico.stat().st_size} bytes)")
    img_256.save(OUT_PNG_256, format="PNG")
    print(f"OUT_OK {OUT_PNG_256} ({OUT_PNG_256.stat().st_size} bytes)")

    for spec in WAVE_SPECS:
        print(f"SVG {spec['name']} ({spec['grad']}, w={spec['width']}): {spec['svg_d']}")

    if len(sys.argv) > 1:
        preview = Path(sys.argv[1])
        preview.parent.mkdir(parents=True, exist_ok=True)
        bg = Image.new("RGBA", (SIZE, SIZE), (34, 34, 36, 255))
        bg.alpha_composite(img)
        bg.save(preview, format="PNG")
        print(f"PREVIEW_OK {preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
