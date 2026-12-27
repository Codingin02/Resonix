#!/usr/bin/env python3
"""Generate Resonix's compact classic detached wave-'R' icon (1 dot + directional lower arrow)."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import List, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

SIZE = 512
SS = 4
HI = SIZE * SS  # 2048x2048 supersampling for silky CNC-machined edges
CX = CY = SIZE / 2.0
SCALE = HI / 200.0

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
OUT_ICO = ASSETS_DIR / "resonix.ico"
OUT_WOOD_ICO = ASSETS_DIR / "resonix_wood.ico"
OUT_WAVE_ICO = ASSETS_DIR / "resonix_wave.ico"
OUT_NOICE_ICO = ASSETS_DIR / "resonix_noice.ico"
OUT_FINAL_ICO = ASSETS_DIR / "resonix_final.ico"
OUT_MINIMAL_ICO = ASSETS_DIR / "resonix_minimal.ico"
OUT_V5_ICO = ASSETS_DIR / "resonix_v5.ico"
OUT_PNG_256 = ASSETS_DIR / "resonix_256.png"

Pt = Tuple[float, float]


def cubic_pts(p0: Pt, p1: Pt, p2: Pt, p3: Pt, steps: int = 80) -> List[Pt]:
    pts: List[Pt] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append((
            (mt**3) * p0[0] + 3 * (mt**2) * t * p1[0] + 3 * mt * (t**2) * p2[0] + (t**3) * p3[0],
            (mt**3) * p0[1] + 3 * (mt**2) * t * p1[1] + 3 * mt * (t**2) * p2[1] + (t**3) * p3[1],
        ))
    return pts


def sample_curve(segments: List[Tuple[Pt, Pt, Pt, Pt]], steps_each: int = 80) -> List[Pt]:
    pts: List[Pt] = []
    for i, seg in enumerate(segments):
        sp = cubic_pts(*seg, steps=steps_each)
        pts.extend(sp if i == 0 else sp[1:])
    return pts


def stroke_tapered(draw: ImageDraw.ImageDraw, pts: List[Pt], widths: List[float], scale: float) -> None:
    """Smooth anti-aliased variable-width organic ribbon stroke."""
    n = len(pts)
    for i in range(n):
        t = i / max(1, n - 1)
        pos = t * (len(widths) - 1)
        idx = min(len(widths) - 2, int(pos))
        frac = pos - idx
        frac = frac * frac * (3.0 - 2.0 * frac)
        w = widths[idx] * (1.0 - frac) + widths[idx + 1] * frac
        r = max(1.0, (w * scale) / 2.0)
        x, y = pts[i][0] * scale, pts[i][1] * scale
        draw.ellipse((x - r, y - r, x + r, y + r), fill=255)


def build_final_specs() -> Tuple[List[dict], dict, List[Pt]]:
    """Compact detached wave-'R' (scaled ~0.78x around (100,100) for generous breathing room):
      - w1_left: slender left wave arc (silver)
      - dot_top: single warm bronze circle (middle-top)
      - arrow_lo: crisp small sharp chevron/arrow following the lower leg slope (bronze)
      - r_top: detached upper R bowl arc (silver)
      - r_leg: detached lower R leg wave sweeping down-right (pewter)
    """
    ribbons = [
        # 1. Slender left wave arc (distinct Wave 1)
        {
            "name": "w1_left",
            "mat": "silver",
            "segments": [
                ((67.5, 63.0), (82.0, 86.0), (82.0, 114.0), (67.5, 137.0)),
            ],
            "widths": [4.4, 7.6, 4.4],
        },
        # 2. Detached upper 'R' bowl wave (silver)
        {
            "name": "r_top",
            "mat": "silver",
            "segments": [
                ((104.0, 66.0), (129.5, 63.0), (136.5, 78.5), (128.5, 91.0)),
                ((128.5, 91.0), (124.0, 97.0), (114.0, 98.5), (107.0, 98.5)),
            ],
            "widths": [4.4, 7.4, 6.8, 4.2],
        },
        # 3. Detached lower 'R' leg wave sweeping down-right (pewter)
        {
            "name": "r_leg",
            "mat": "pewter",
            "segments": [
                ((106.5, 107.0), (116.0, 112.0), (123.0, 122.0), (130.5, 135.5)),
            ],
            "widths": [4.4, 7.0, 4.0],
        },
    ]

    # Single warm champagne-bronze round dot at upper-middle
    dot_top = {"cx": 90.5, "cy": 84.5, "r": 4.2, "mat": "bronze"}

    # Small sharp directional arrow/dart following r_leg's exact downward-right slope
    arrow_tip = (97.5, 126.5)
    arrow_poly = [
        (87.0, 109.5),   # upper-left wing
        (97.5, 126.5),   # sharp tip pointing along r_leg (down-right)
        (82.5, 116.5),   # lower-left wing
        (87.5, 115.2),   # crisp inner notch
    ]
    return ribbons, dot_top, arrow_poly


def build_medallion_base(mark_mask_512: Image.Image) -> Image.Image:
    y, x = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    dx = x - CX
    dy = y - CY
    r = np.sqrt(dx * dx + dy * dy)
    theta = np.arctan2(dy, dx)

    b1 = np.asarray(mark_mask_512.filter(ImageFilter.GaussianBlur(radius=24)), dtype=np.float32) / 255.0
    b2 = np.asarray(mark_mask_512.filter(ImageFilter.GaussianBlur(radius=58)), dtype=np.float32) / 255.0

    fx = dx * 0.94 + dy * 0.34
    fy = -dx * 0.34 + dy * 0.94
    ring_r = np.sqrt((fx * 0.92) ** 2 + (fy * 1.04) ** 2)
    ring_wave = 0.38 * np.sin(theta * 2.0 + 0.4) + 0.18 * np.cos(theta * 3.0 - 0.6)
    phase = ring_r * 0.021 + ring_wave * 0.12 + 0.72 * b2 + 0.28 * b1
    g_ring = 0.5 + 0.5 * np.sin(phase * math.pi * 2.0)
    g_fine = 0.5 + 0.5 * np.sin(fy * 0.26 + np.sin(fx * 0.022) * 1.4)
    wood_t = np.clip(0.60 * np.power(g_ring, 0.95) + 0.40 * g_fine, 0.0, 1.0)
    wood_t = 0.24 + 0.48 * wood_t

    w_r = 28.0 + 68.0 * wood_t
    w_g = 17.0 + 42.0 * wood_t
    w_b = 11.0 + 25.0 * wood_t

    light = np.clip(1.20 - 0.50 * ((dx + 90.0) ** 2 + (dy + 100.0) ** 2) / (365.0**2), 0.58, 1.22)
    vig = np.clip(1.0 - 0.40 * np.power(np.clip(r / 222.0, 0.0, 1.0), 3.3), 0.58, 1.0)
    wood_rgb = np.clip(np.stack([w_r * light * vig, w_g * light * vig, w_b * light * vig], axis=-1), 0, 255)

    bezel_in, bezel_out = 222.0, 246.0
    spec_a = 0.5 + 0.5 * np.cos(theta + 2.35)
    spec_b = 0.5 + 0.5 * np.cos(theta - 0.78)
    bt = np.clip((r - bezel_in) / (bezel_out - bezel_in), 0.0, 1.0)
    bevel = np.sin(bt * math.pi)
    lathe = 0.5 + 0.5 * np.sin(r * 1.9)
    m_luma = np.clip(
        82.0 + 114.0 * np.power(spec_a, 1.2) * (0.48 + 0.52 * bevel)
        + 44.0 * np.power(spec_b, 1.4) * bevel
        + 26.0 * np.clip(1.0 - np.abs(bt - 0.16) * 4.5, 0.0, 1.0)
        + 4.5 * (lathe - 0.5),
        58, 244,
    )
    metal_rgb = np.stack([m_luma * 1.01, m_luma * 1.00, m_luma * 0.98], axis=-1)

    groove = np.exp(-((r - bezel_in) / 2.2) ** 2)
    outer_edge = np.clip((r - (bezel_out - 2.0)) / 2.0, 0.0, 1.0)

    rgb = np.where(r[..., None] < bezel_in, wood_rgb, metal_rgb)
    rgb = rgb * (1.0 - 0.66 * groove[..., None])
    rgb = rgb * (1.0 - 0.34 * outer_edge[..., None])
    alpha = np.clip((247.5 - r) / 1.4, 0.0, 1.0) * 255.0
    return Image.fromarray(np.dstack([np.clip(rgb, 0, 255), alpha]).astype(np.uint8), mode="RGBA")


def render_material_layer(mask_512: Image.Image, mat: str) -> Image.Image:
    y, x = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    a = np.asarray(mask_512, dtype=np.float32)
    diag = np.clip(1.0 - ((x - 110.0) * 0.42 + (y - 95.0) * 0.85) / 315.0, 0.0, 1.0)
    brushed = 0.5 + 0.5 * np.sin((x * 0.22 - y * 0.38) * 1.6)
    micro = 0.5 + 0.5 * np.sin(x * 0.9 - y * 0.35)

    if mat == "silver":
        luma = np.clip(186.0 + 60.0 * diag + 6.0 * (brushed - 0.5) + 3.0 * (micro - 0.5), 168, 250)
        rgb = np.stack([luma * 1.00, luma * 0.995, luma * 0.98], axis=-1)
    elif mat == "pewter":
        luma = np.clip(154.0 + 52.0 * diag + 5.0 * (brushed - 0.5) + 2.5 * (micro - 0.5), 138, 214)
        rgb = np.stack([luma * 1.03, luma * 0.99, luma * 0.93], axis=-1)
    else:
        wg = np.clip(1.0 - ((x - 210.0) * 0.45 + (y - 110.0) * 0.72) / 280.0, 0.0, 1.0)
        rgb = np.stack([
            np.clip(196.0 + 42.0 * wg + 5.0 * (brushed - 0.5), 174, 242),
            np.clip(154.0 + 38.0 * wg + 4.0 * (brushed - 0.5), 132, 206),
            np.clip(104.0 + 30.0 * wg + 3.0 * (brushed - 0.5), 84, 152),
        ], axis=-1)

    pad = np.pad(a, 2, mode="constant")
    a_nw = pad[0:SIZE, 0:SIZE] / 255.0
    a_se = pad[4:SIZE + 4, 4:SIZE + 4] / 255.0
    self_n = a / 255.0
    rim_hi = np.clip((self_n - a_nw) * 1.15, 0.0, 1.0)
    rim_lo = np.clip((self_n - a_se) * 1.15, 0.0, 1.0)
    rgb = np.clip(rgb + rim_hi[..., None] * 40.0 - rim_lo[..., None] * 36.0, 0, 255)
    return Image.fromarray(np.dstack([rgb, a]).astype(np.uint8), mode="RGBA")


def render_icon() -> Image.Image:
    ribbons, dot_top, arrow_poly = build_final_specs()
    masks_hi = {
        "all": Image.new("L", (HI, HI), 0),
        "silver": Image.new("L", (HI, HI), 0),
        "pewter": Image.new("L", (HI, HI), 0),
        "bronze": Image.new("L", (HI, HI), 0),
    }
    draws = {k: ImageDraw.Draw(v) for k, v in masks_hi.items()}

    for rb in ribbons:
        pts = sample_curve(rb["segments"], steps_each=80)
        stroke_tapered(draws[rb["mat"]], pts, rb["widths"], SCALE)
        stroke_tapered(draws["all"], pts, rb["widths"], SCALE)

    # Single bronze circle
    cx, cy, rad = dot_top["cx"] * SCALE, dot_top["cy"] * SCALE, dot_top["r"] * SCALE
    draws["bronze"].ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=255)
    draws["all"].ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=255)

    # Small sharp bronze directional arrow following r_leg
    apts = [(px * SCALE, py * SCALE) for (px, py) in arrow_poly]
    draws["bronze"].polygon(apts, fill=255)
    draws["all"].polygon(apts, fill=255)

    masks = {k: v.resize((SIZE, SIZE), Image.Resampling.LANCZOS) for k, v in masks_hi.items()}
    base_img = build_medallion_base(masks["all"])

    canvas = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    c_sh_a = base_img.split()[3].filter(ImageFilter.GaussianBlur(radius=7)).point(lambda p: int(p * 0.55))
    c_sh = Image.new("RGBA", (SIZE, SIZE), (6, 4, 3, 0))
    c_sh.putalpha(c_sh_a)
    canvas.alpha_composite(c_sh, (0, 4))
    canvas.alpha_composite(base_img, (0, 0))

    r_sh_a = masks["all"].filter(ImageFilter.GaussianBlur(radius=7)).point(lambda p: int(p * 0.72))
    r_sh = Image.new("RGBA", (SIZE, SIZE), (8, 4, 2, 0))
    r_sh.putalpha(r_sh_a)
    canvas.alpha_composite(r_sh, (2, 5))

    for mat in ("pewter", "bronze", "silver"):
        canvas.alpha_composite(render_material_layer(masks[mat], mat))
    return canvas


def main() -> int:
    img = render_icon()
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    img_256 = img.resize((256, 256), Image.Resampling.LANCZOS)
    for ico in (OUT_ICO, OUT_WOOD_ICO, OUT_WAVE_ICO, OUT_NOICE_ICO, OUT_FINAL_ICO, OUT_MINIMAL_ICO, OUT_V5_ICO):
        img_256.save(ico, format="ICO", sizes=sizes)
        print(f"OUT_OK {ico} ({ico.stat().st_size} bytes)")
    img_256.save(OUT_PNG_256, format="PNG")
    print(f"OUT_OK {OUT_PNG_256} ({OUT_PNG_256.stat().st_size} bytes)")

    if len(sys.argv) > 1:
        preview = Path(sys.argv[1])
        preview.parent.mkdir(parents=True, exist_ok=True)
        bg = Image.new("RGBA", (SIZE, SIZE), (26, 27, 31, 255))
        bg.alpha_composite(img)
        bg.convert("RGB").save(preview, format="PNG")
        print(f"PREVIEW_OK {preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
