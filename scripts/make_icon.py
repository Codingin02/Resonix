#!/usr/bin/env python3
"""Generate Resonix's classic walnut-wood & brushed-silver rightward-wave 'R' icon."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import List, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

SIZE = 512
CX = CY = SIZE / 2.0
OUT_ICO = Path(__file__).resolve().parent.parent / "assets" / "resonix.ico"
OUT_WOOD_ICO = Path(__file__).resolve().parent.parent / "assets" / "resonix_wood.ico"
OUT_PNG_256 = Path(__file__).resolve().parent.parent / "assets" / "resonix_256.png"


def cubic_bezier(
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    p3: Tuple[float, float],
    steps: int = 120,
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


def build_wave_r_masks() -> Tuple[Image.Image, Image.Image, Image.Image]:
    """Build crisp, non-cluttering rightward-wave 'R' emblem (3 wave layers + clean spine).

    Returns (full_mask, main_silver_mask, inner_warm_mask).
    """
    s = 2  # 1024x1024 supersampling for razor-sharp anti-aliasing
    main_m = Image.new("L", (SIZE * s, SIZE * s), 0)
    warm_m = Image.new("L", (SIZE * s, SIZE * s), 0)
    dm = ImageDraw.Draw(main_m)
    dw = ImageDraw.Draw(warm_m)

    def sp(pts: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
        return [(p[0] * s, p[1] * s) for p in pts]

    # 1. Clean vertical left spine with subtle soft curve (Noice-inspired fluidity)
    spine = cubic_bezier((162, 138), (160, 210), (160, 290), (162, 376))
    draw_smooth_stroke(dm, sp(spine), [36 * s, 35 * s, 36 * s])

    # 2. Wave 1 (Outer 'R' upper crest -> smooth sweeping arc -> curls back in at waist)
    #    Continuous tangent from top of spine: unmistakable capital 'R' bowl!
    bowl_outer = cubic_bezier((162, 138), (288, 126), (344, 152), (344, 206))
    bowl_return = cubic_bezier((344, 206), (344, 250), (298, 272), (218, 274))
    draw_smooth_stroke(dm, sp(bowl_outer), [36 * s, 35 * s, 32 * s])
    draw_smooth_stroke(dm, sp(bowl_return), [32 * s, 29 * s, 26 * s])

    # 3. Clean diagonal leg flowing gracefully downward-right from the waist
    leg_main = cubic_bezier((242, 274), (278, 304), (312, 342), (344, 378))
    draw_smooth_stroke(dm, sp(leg_main), [32 * s, 33 * s, 30 * s])

    # 4. Inner warm champagne wave (echoing rightward sound emission inside the 'R' counter)
    wave_in_top = cubic_bezier((208, 198), (242, 184), (274, 190), (290, 212))
    draw_smooth_stroke(dw, sp(wave_in_top), [18 * s, 20 * s, 14 * s])

    # 5. Outer rightward soundwave ripple 1 (hugging the bowl & sweeping right — warm bronze-silver)
    wave_ext_1 = cubic_bezier((356, 156), (382, 188), (384, 232), (358, 264))
    draw_smooth_stroke(dw, sp(wave_ext_1), [12 * s, 20 * s, 12 * s])

    # 6. Outer rightward soundwave ripple 2 (subtle outer pulse echoing right)
    wave_ext_2 = cubic_bezier((388, 178), (406, 202), (406, 230), (388, 254))
    draw_smooth_stroke(dw, sp(wave_ext_2), [8 * s, 13 * s, 8 * s])

    # Carve crisp clean negative space between spine and bowl return/inner wave if needed
    # (Already cleanly separated — keep spine continuous and bowl flowing smoothly right)
    full_np = np.maximum(np.asarray(main_m, dtype=np.uint8), np.asarray(warm_m, dtype=np.uint8))
    full_m = Image.fromarray(full_np, mode="L")

    return (
        full_m.resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        main_m.resize((SIZE, SIZE), Image.Resampling.LANCZOS),
        warm_m.resize((SIZE, SIZE), Image.Resampling.LANCZOS),
    )


def render_icon() -> Image.Image:
    y, x = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    dx = x - CX
    dy = y - CY
    r = np.sqrt(dx * dx + dy * dy)
    theta = np.arctan2(dy, dx)

    r_full, r_main, r_warm = build_wave_r_masks()

    # Multi-scale smooth R field so wood grain (uliran kayu) bends naturally around the 'R'
    r_blur_1 = np.asarray(r_full.filter(ImageFilter.GaussianBlur(radius=14)), dtype=np.float32) / 255.0
    r_blur_2 = np.asarray(r_full.filter(ImageFilter.GaussianBlur(radius=38)), dtype=np.float32) / 255.0
    r_blur_3 = np.asarray(r_full.filter(ImageFilter.GaussianBlur(radius=72)), dtype=np.float32) / 255.0

    # --- 1. Rich Classic Walnut Wood Face with organic 'R'-contoured grain ---
    fx = dx * 0.88 + dy * 0.47
    fy = -dx * 0.47 + dy * 0.88
    # Softer, nobler walnut grain frequency (looks like real quarter-sawn walnut, not zebra stripes)
    rings = np.sqrt((fx * 0.72) ** 2 + (fy * 1.15) ** 2) * 0.048
    natural_flow = 0.65 * np.sin(fx * 0.019 + 0.3) + 0.40 * np.cos(fy * 0.027 - 0.5)
    r_contour_bend = 1.9 * r_blur_2 + 1.3 * r_blur_3 + 0.8 * r_blur_1
    phase = rings + natural_flow + r_contour_bend

    # Smooth wood cathedral grain curve
    g1 = 0.5 + 0.5 * np.sin(phase * math.pi * 2.0)
    g2 = 0.5 + 0.5 * np.sin((phase * 2.4 + fy * 0.012) * math.pi * 2.0)
    # Fine horizontal fibrous wood pores
    fibers = 0.5 + 0.5 * np.sin(fy * 0.52 + np.sin(fx * 0.04) * 2.2)
    wood_t = np.clip(0.56 * np.power(g1, 0.85) + 0.28 * g2 + 0.16 * fibers, 0.0, 1.0)

    # Subtle recessed wood-carved halo echoing the 'R' silhouette inside the brown grain
    grain_echo = np.clip(r_blur_2 * (1.0 - r_blur_1), 0.0, 1.0)
    wood_t = np.clip(wood_t * (1.0 - 0.16 * grain_echo), 0.0, 1.0)

    # Classic walnut palette: rich espresso -> warm walnut -> honey-brown highlights
    w_r = 46.0 + 96.0 * wood_t
    w_g = 29.0 + 60.0 * wood_t
    w_b = 18.0 + 35.0 * wood_t

    # Soft studio lighting from top-left + refined dark rim vignette
    light = np.clip(1.14 - 0.44 * ((dx + 85.0) ** 2 + (dy + 95.0) ** 2) / (340.0**2), 0.62, 1.16)
    vig = np.clip(1.0 - 0.34 * np.power(np.clip(r / 214.0, 0.0, 1.0), 3.2), 0.64, 1.0)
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

    # --- 3. Foreground Satin Brushed-Silver 'R' & Warm Champagne Rightward Waves ---
    r_sh_a = r_full.filter(ImageFilter.GaussianBlur(radius=10)).point(lambda p: int(p * 0.72))
    r_sh = Image.new("RGBA", (SIZE, SIZE), (12, 7, 4, 0))
    r_sh.putalpha(r_sh_a)
    canvas.alpha_composite(r_sh, (2, 6))

    # Smooth diagonal satin metallic gradient (no harsh horizontal lines)
    diag_grad = np.clip(1.0 - ((x - 140.0) * 0.35 + (y - 120.0) * 0.85) / 290.0, 0.0, 1.0)
    satin = 0.5 + 0.5 * np.sin((x * 0.14 - y * 0.18))
    sl = np.clip(174.0 + 66.0 * diag_grad + 4.0 * (satin - 0.5), 156, 246)
    main_rgba = np.dstack([
        sl * 1.00,
        sl * 0.99,
        sl * 0.96,
        np.asarray(r_main, dtype=np.float32),
    ])
    canvas.alpha_composite(Image.fromarray(np.clip(main_rgba, 0, 255).astype(np.uint8), mode="RGBA"))

    # Warm brushed bronze-champagne gradient for the rightward soundwave ripples
    wg = np.clip(1.0 - (x - 200.0) / 240.0, 0.0, 1.0)
    wr = np.clip(198.0 + 36.0 * wg + 3.0 * (satin - 0.5), 174, 240)
    wgr = np.clip(156.0 + 34.0 * wg + 2.0 * (satin - 0.5), 132, 206)
    wb = np.clip(108.0 + 28.0 * wg + 2.0 * (satin - 0.5), 88, 162)
    warm_rgba = np.dstack([wr, wgr, wb, np.asarray(r_warm, dtype=np.float32)])
    canvas.alpha_composite(Image.fromarray(np.clip(warm_rgba, 0, 255).astype(np.uint8), mode="RGBA"))

    return canvas


def main() -> int:
    img = render_icon()
    OUT_ICO.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    img_256 = img.resize((256, 256), Image.Resampling.LANCZOS)
    img_256.save(OUT_ICO, format="ICO", sizes=sizes)
    img_256.save(OUT_WOOD_ICO, format="ICO", sizes=sizes)
    img_256.save(OUT_PNG_256, format="PNG")
    print(f"ICON_OK {OUT_ICO} ({OUT_ICO.stat().st_size} bytes)")
    print(f"ICON_OK {OUT_WOOD_ICO} ({OUT_WOOD_ICO.stat().st_size} bytes)")
    print(f"PNG_OK {OUT_PNG_256} ({OUT_PNG_256.stat().st_size} bytes)")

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
