#!/usr/bin/env python3
"""Generate Resonix's walnut-wood & brushed-silver 5-wave rightward 'R' icon."""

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
OUT_ICO = Path(__file__).resolve().parent.parent / "assets" / "resonix.ico"
OUT_WOOD_ICO = Path(__file__).resolve().parent.parent / "assets" / "resonix_wood.ico"
OUT_WAVE_ICO = Path(__file__).resolve().parent.parent / "assets" / "resonix_wave.ico"
OUT_PNG_256 = Path(__file__).resolve().parent.parent / "assets" / "resonix_256.png"

# Shared normalized 200x200 coordinate paths (verbatim match with SVG in cast_server.py)
# 5 smooth rounded-cap rightward soundwave ribbons sculpting an uppercase 'R':
#   Wave 1: left curved spine (brushed silver)
#   Wave 2: primary R bowl + sweeping diagonal leg wave (brushed silver)
#   Wave 3: parallel rightward echo wave (satin pewter-silver)
#   Wave 4: outer rightward soundwave (warm champagne-bronze)
#   Wave 5: outermost delicate rightward wave pulse (warm bronze)
WAVE_SPECS = [
    {
        "name": "w1",
        "layer": "silver",
        "segments": [
            ((48.0, 56.0), (57.0, 80.0), (57.0, 120.0), (48.0, 144.0)),
        ],
        "widths": [10.8, 12.2, 10.8],
    },
    {
        "name": "w2",
        "layer": "silver",
        "segments": [
            ((68.0, 55.0), (102.0, 53.0), (110.0, 65.0), (107.0, 78.0)),
            ((107.0, 78.0), (104.0, 89.0), (90.0, 92.0), (79.0, 96.0)),
            ((79.0, 96.0), (71.0, 99.0), (71.0, 105.0), (78.0, 110.0)),
            ((78.0, 110.0), (91.0, 119.0), (102.0, 131.0), (110.0, 145.0)),
        ],
        "widths": [10.8, 12.0, 11.4, 11.8, 10.4],
    },
    {
        "name": "w3",
        "layer": "pewter",
        "segments": [
            ((113.0, 53.0), (128.0, 61.0), (132.0, 74.0), (128.0, 85.0)),
            ((128.0, 85.0), (124.0, 94.0), (114.0, 97.0), (105.0, 100.0)),
            ((105.0, 100.0), (98.0, 103.0), (99.0, 108.0), (105.0, 113.0)),
            ((105.0, 113.0), (115.0, 121.0), (124.0, 131.0), (130.0, 143.0)),
        ],
        "widths": [8.4, 9.8, 9.2, 9.4, 8.2],
    },
    {
        "name": "w4",
        "layer": "champagne",
        "segments": [
            ((133.0, 61.0), (146.0, 69.0), (149.0, 80.0), (145.0, 90.0)),
            ((145.0, 90.0), (142.0, 97.0), (133.0, 100.0), (126.0, 103.0)),
            ((126.0, 103.0), (120.0, 106.0), (120.0, 110.0), (126.0, 115.0)),
            ((126.0, 115.0), (134.0, 121.0), (141.0, 128.0), (146.0, 136.0)),
        ],
        "widths": [6.4, 7.6, 7.0, 7.2, 6.2],
    },
    {
        "name": "w5",
        "layer": "bronze",
        "segments": [
            ((151.0, 71.0), (161.0, 79.0), (163.0, 88.0), (159.0, 96.0)),
            ((159.0, 96.0), (156.0, 102.0), (149.0, 104.0), (144.0, 107.0)),
            ((144.0, 107.0), (139.0, 109.0), (139.0, 113.0), (144.0, 117.0)),
            ((144.0, 117.0), (149.0, 121.0), (154.0, 125.0), (157.0, 130.0)),
        ],
        "widths": [4.4, 5.4, 4.8, 5.0, 4.2],
    },
]


def cubic_bezier(
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    p3: Tuple[float, float],
    steps: int = 80,
) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt**3) * p0[0] + 3 * (mt**2) * t * p1[0] + 3 * mt * (t**2) * p2[0] + (t**3) * p3[0]
        y = (mt**3) * p0[1] + 3 * (mt**2) * t * p1[1] + 3 * mt * (t**2) * p2[1] + (t**3) * p3[1]
        pts.append((x, y))
    return pts


def draw_smooth_stroke(
    draw: ImageDraw.ImageDraw,
    pts: List[Tuple[float, float]],
    widths: List[float],
    val: int = 255,
) -> None:
    """Draw a smooth anti-aliased variable-width capsule stroke on a mask."""
    n = len(pts)
    for i in range(n):
        t = i / max(1, n - 1)
        pos = t * (len(widths) - 1)
        idx = min(len(widths) - 2, int(pos))
        frac = pos - idx
        w = widths[idx] * (1.0 - frac) + widths[idx + 1] * frac
        r = max(1.0, w / 2.0)
        x, y = pts[i]
        draw.ellipse((x - r, y - r, x + r, y + r), fill=val)


def build_wave_r_masks() -> Tuple[Image.Image, Image.Image, Image.Image, Image.Image, Image.Image]:
    """Render the 5 rightward soundwave 'R' ribbons onto separate supersampled masks."""
    s = 2  # 1024x1024 supersampling for crisp anti-aliasing
    scale = SCALE_200 * s
    layers = {
        "silver": Image.new("L", (SIZE * s, SIZE * s), 0),
        "pewter": Image.new("L", (SIZE * s, SIZE * s), 0),
        "champagne": Image.new("L", (SIZE * s, SIZE * s), 0),
        "bronze": Image.new("L", (SIZE * s, SIZE * s), 0),
    }
    draws = {k: ImageDraw.Draw(v) for k, v in layers.items()}

    for spec in WAVE_SPECS:
        pts: List[Tuple[float, float]] = []
        for idx, seg in enumerate(spec["segments"]):
            seg_pts = cubic_bezier(*seg, steps=90)
            if idx > 0:
                seg_pts = seg_pts[1:]
            pts.extend([(p[0] * scale, p[1] * scale) for p in seg_pts])
        widths = [w * scale for w in spec["widths"]]
        draw_smooth_stroke(draws[spec["layer"]], pts, widths)

    full_np = np.zeros((SIZE * s, SIZE * s), dtype=np.uint8)
    for m in layers.values():
        full_np = np.maximum(full_np, np.asarray(m, dtype=np.uint8))
    full_m = Image.fromarray(full_np, mode="L")

    return (
        full_m.resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        layers["silver"].resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        layers["pewter"].resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        layers["champagne"].resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        layers["bronze"].resize((SIZE, SIZE), Image.Resampling.LANCZOS),
    )


def render_icon() -> Image.Image:
    y, x = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    dx = x - CX
    dy = y - CY
    r = np.sqrt(dx * dx + dy * dy)
    theta = np.arctan2(dy, dx)

    r_full, r_silver, r_pewter, r_champagne, r_bronze = build_wave_r_masks()

    # Multi-scale smooth wave-R field so concentric wood rings flow organically around the emblem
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

    # --- 3. Foreground 5-Wave Rightward 'R' Emblem with Soft Recessed Shadow ---
    r_sh_a = r_full.filter(ImageFilter.GaussianBlur(radius=9)).point(lambda p: int(p * 0.72))
    r_sh = Image.new("RGBA", (SIZE, SIZE), (12, 7, 4, 0))
    r_sh.putalpha(r_sh_a)
    canvas.alpha_composite(r_sh, (2, 5))

    diag_grad = np.clip(1.0 - ((x - 120.0) * 0.35 + (y - 120.0) * 0.85) / 290.0, 0.0, 1.0)
    satin = 0.5 + 0.5 * np.sin((x * 0.14 - y * 0.18))

    # Waves 1 & 2: bright brushed silver
    sl = np.clip(178.0 + 66.0 * diag_grad + 4.0 * (satin - 0.5), 162, 248)
    canvas.alpha_composite(Image.fromarray(np.clip(np.dstack([
        sl * 1.00, sl * 0.99, sl * 0.96, np.asarray(r_silver, dtype=np.float32),
    ]), 0, 255).astype(np.uint8), mode="RGBA"))

    # Wave 3: satin pewter-silver bridging silver -> bronze
    pw = np.clip(154.0 + 54.0 * diag_grad + 3.0 * (satin - 0.5), 136, 218)
    canvas.alpha_composite(Image.fromarray(np.clip(np.dstack([
        pw * 1.03, pw * 0.99, pw * 0.92, np.asarray(r_pewter, dtype=np.float32),
    ]), 0, 255).astype(np.uint8), mode="RGBA"))

    # Wave 4: warm champagne-bronze
    wg = np.clip(1.0 - (x - 260.0) / 200.0, 0.0, 1.0)
    canvas.alpha_composite(Image.fromarray(np.clip(np.dstack([
        np.clip(206.0 + 30.0 * wg + 3.0 * (satin - 0.5), 182, 240),
        np.clip(164.0 + 30.0 * wg + 2.0 * (satin - 0.5), 140, 206),
        np.clip(116.0 + 26.0 * wg + 2.0 * (satin - 0.5), 96, 162),
        np.asarray(r_champagne, dtype=np.float32),
    ]), 0, 255).astype(np.uint8), mode="RGBA"))

    # Wave 5: deeper warm bronze pulse
    canvas.alpha_composite(Image.fromarray(np.clip(np.dstack([
        np.clip(186.0 + 28.0 * wg + 3.0 * (satin - 0.5), 162, 224),
        np.clip(138.0 + 26.0 * wg + 2.0 * (satin - 0.5), 116, 180),
        np.clip(90.0 + 22.0 * wg + 2.0 * (satin - 0.5), 74, 134),
        np.asarray(r_bronze, dtype=np.float32),
    ]), 0, 255).astype(np.uint8), mode="RGBA"))

    return canvas


def main() -> int:
    img = render_icon()
    OUT_ICO.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    img_256 = img.resize((256, 256), Image.Resampling.LANCZOS)
    img_256.save(OUT_ICO, format="ICO", sizes=sizes)
    img_256.save(OUT_WOOD_ICO, format="ICO", sizes=sizes)
    img_256.save(OUT_WAVE_ICO, format="ICO", sizes=sizes)
    img_256.save(OUT_PNG_256, format="PNG")
    for p in (OUT_ICO, OUT_WOOD_ICO, OUT_WAVE_ICO, OUT_PNG_256):
        print(f"OUT_OK {p} ({p.stat().st_size} bytes)")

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
