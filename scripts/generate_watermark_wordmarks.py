#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Deterministic Broadcast-Grade Channel Watermark Wordmark Generator (Zero AI Cost).

Generates crisp 512px-wide transparent RGBA PNG wordmarks (2x supersampled with LANCZOS)
in `assets/watermarks/` for all active modes (02, 03, 05, 06, 07, 08, 09, 10, 11, 12),
reusing the 4 canonical channel designs with ZERO dark pill/capsule background:
  - `@suttadailyth` (02, 06, 10): golden-white minimalist lotus/dharmachakra + handle
  - `@khalaprawat`  (03):         warm gold minimalist compass/scroll + handle
  - `@mititamnan`   (05, 07, 09, 12): crisp white-amber minimalist star/spark + handle
  - `@wureqphysics` (08, 11):     clean cyan-white minimalist atom-orbit + handle
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
WATERMARKS_DIR = REPO_ROOT / "assets" / "watermarks"

CHANNEL_MODES: Dict[str, Tuple[str, ...]] = {
    "lukthammaetob": ("01",),
    "suttadailyth": ("02", "06", "10"),
    "khalaprawat": ("03",),
    "mititamnan": ("05", "07", "09", "12"),
    "wureqphysics": ("08", "11"),
}

CHANNEL_HANDLES: Dict[str, str] = {
    "lukthammaetob": "@lukthammaetob",
    "suttadailyth": "@suttadailyth",
    "khalaprawat": "@khalaprawat",
    "mititamnan": "@mititamnan",
    "wureqphysics": "@wureqphysics",
}

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
)


def _load_bold_font(size: int) -> ImageFont.FreeTypeFont:
    for cand in FONT_CANDIDATES:
        if Path(cand).is_file():
            return ImageFont.truetype(cand, size=size)
    return ImageFont.load_default()


def _draw_warm_lotus_heart(layer: Image.Image, cx: float, cy: float, r: float) -> None:
    """Warm golden-white minimalist lotus-flame icon for @lukthammaetob (Mode 01)."""
    dr = ImageDraw.Draw(layer)
    gold = (246, 211, 122, 255)
    cream = (255, 249, 232, 255)
    ring_w = max(4, int(round(r * 0.12)))

    # Soft golden open-circle halo
    dr.ellipse((cx - r, cy - r, cx + r, cy + r), outline=gold, width=ring_w)
    # Minimalist 3-petal lotus silhouette centered inside
    # Center petal (teardrop)
    cp = [
        (cx, cy - r * 0.68),
        (cx + r * 0.28, cy - r * 0.08),
        (cx + r * 0.22, cy + r * 0.44),
        (cx, cy + r * 0.56),
        (cx - r * 0.22, cy + r * 0.44),
        (cx - r * 0.28, cy - r * 0.08),
    ]
    dr.polygon(cp, fill=cream)
    # Left & right gentle petals
    lp = [
        (cx - r * 0.18, cy + r * 0.46),
        (cx - r * 0.64, cy + r * 0.04),
        (cx - r * 0.56, cy - r * 0.22),
        (cx - r * 0.22, cy + r * 0.06),
    ]
    rp = [
        (cx + r * 0.18, cy + r * 0.46),
        (cx + r * 0.64, cy + r * 0.04),
        (cx + r * 0.56, cy - r * 0.22),
        (cx + r * 0.22, cy + r * 0.06),
    ]
    dr.polygon(lp, fill=gold)
    dr.polygon(rp, fill=gold)
    # Base serene line
    dr.line((cx - r * 0.52, cy + r * 0.62, cx + r * 0.52, cy + r * 0.62), fill=cream, width=max(3, ring_w - 2))


def _draw_lotus_dharmachakra(layer: Image.Image, cx: float, cy: float, r: float) -> None:
    """Golden-white minimalist lotus / dharmachakra icon for @suttadailyth."""
    dr = ImageDraw.Draw(layer)
    gold = (246, 211, 122, 255)
    cream = (255, 249, 232, 255)
    ring_w = max(4, int(round(r * 0.13)))

    # Outer wheel ring
    dr.ellipse((cx - r, cy - r, cx + r, cy + r), outline=gold, width=ring_w)
    # Inner hub ring
    r_hub = r * 0.30
    dr.ellipse((cx - r_hub, cy - r_hub, cx + r_hub, cy + r_hub), outline=cream, width=max(3, ring_w - 2))
    # 8 minimalist spokes + tiny outer lotus tips
    for i in range(8):
        ang = math.radians(i * 45.0 - 90.0)
        x0 = cx + math.cos(ang) * r_hub
        y0 = cy + math.sin(ang) * r_hub
        x1 = cx + math.cos(ang) * (r * 0.96)
        y1 = cy + math.sin(ang) * (r * 0.96)
        dr.line((x0, y0, x1, y1), fill=cream if i % 2 == 0 else gold, width=max(3, int(round(r * 0.085))))
        # Delicate outer knob
        tx = cx + math.cos(ang) * (r * 1.10)
        ty = cy + math.sin(ang) * (r * 1.10)
        kr = max(3.0, r * 0.07)
        dr.ellipse((tx - kr, ty - kr, tx + kr, ty + kr), fill=gold)
    # Center luminous dot
    r_dot = r * 0.11
    dr.ellipse((cx - r_dot, cy - r_dot, cx + r_dot, cy + r_dot), fill=cream)


def _draw_compass_scroll(layer: Image.Image, cx: float, cy: float, r: float) -> None:
    """Warm gold minimalist compass rose icon for @khalaprawat."""
    dr = ImageDraw.Draw(layer)
    gold = (244, 203, 108, 255)
    warm_white = (255, 246, 224, 255)
    ring_w = max(4, int(round(r * 0.12)))

    # Outer compass ring
    dr.ellipse((cx - r, cy - r, cx + r, cy + r), outline=gold, width=ring_w)
    # Diagonal minor ticks
    for deg in (45, 135, 225, 315):
        ang = math.radians(deg)
        dr.line(
            (
                cx + math.cos(ang) * (r * 0.52),
                cy + math.sin(ang) * (r * 0.52),
                cx + math.cos(ang) * (r * 0.86),
                cy + math.sin(ang) * (r * 0.86),
            ),
            fill=gold,
            width=max(3, int(round(r * 0.08))),
        )
    # Sleek 4-point compass star
    outer = r * 0.94
    inner = r * 0.24
    pts = [
        (cx, cy - outer),
        (cx + inner, cy - inner),
        (cx + outer, cy),
        (cx + inner, cy + inner),
        (cx, cy + outer),
        (cx - inner, cy + inner),
        (cx - outer, cy),
        (cx - inner, cy - inner),
    ]
    dr.polygon(pts, fill=warm_white)
    # Warm gold center diamond highlight
    c_in = r * 0.18
    dr.ellipse((cx - c_in, cy - c_in, cx + c_in, cy + c_in), fill=gold)


def _draw_star_spark(layer: Image.Image, cx: float, cy: float, r: float) -> None:
    """Crisp white-amber minimalist star/spark icon for @mititamnan."""
    dr = ImageDraw.Draw(layer)
    white = (255, 255, 255, 255)
    amber = (251, 191, 36, 255)

    # Smooth concave 4-point broadcast spark
    n_steps = 64
    pts = []
    for k in range(n_steps):
        t = (2.0 * math.pi * k) / n_steps
        # Astroid-like sleek 4-point spark curve
        px = cx + (r * 1.05) * (math.cos(t) ** 3)
        py = cy + (r * 1.05) * (math.sin(t) ** 3)
        pts.append((px, py))
    dr.polygon(pts, fill=white)

    # Warm amber inner diamond spark
    pts_in = []
    for k in range(n_steps):
        t = (2.0 * math.pi * k) / n_steps
        px = cx + (r * 0.50) * (math.cos(t) ** 3)
        py = cy + (r * 0.50) * (math.sin(t) ** 3)
        pts_in.append((px, py))
    dr.polygon(pts_in, fill=amber)

    # Secondary crisp twinkle spark at upper-right
    sx, sy, sr = cx + r * 0.72, cy - r * 0.70, r * 0.34
    pts2 = []
    for k in range(32):
        t = (2.0 * math.pi * k) / 32
        pts2.append((sx + sr * (math.cos(t) ** 3), sy + sr * (math.sin(t) ** 3)))
    dr.polygon(pts2, fill=amber)


def _draw_atom_orbit(layer: Image.Image, cx: float, cy: float, r: float) -> None:
    """Clean cyan-white minimalist atom-orbit icon for @wureqphysics."""
    dr = ImageDraw.Draw(layer)
    cyan = (56, 189, 248, 255)
    ice = (224, 247, 255, 255)
    stroke_w = max(4, int(round(r * 0.11)))

    # Draw 3 tilted elliptical orbital rings via high-resolution polylines
    rx = r * 1.06
    ry = r * 0.42
    for idx, deg in enumerate((-60.0, 0.0, 60.0)):
        rad = math.radians(deg)
        ca, sa = math.cos(rad), math.sin(rad)
        pts = []
        for k in range(97):
            t = (2.0 * math.pi * k) / 96.0
            ex = rx * math.cos(t)
            ey = ry * math.sin(t)
            pts.append((cx + ex * ca - ey * sa, cy + ex * sa + ey * ca))
        col = cyan if idx != 1 else ice
        dr.line(pts, fill=col, width=stroke_w, joint="curve")

    # Crisp white nucleus with subtle cyan halo dot
    rn = r * 0.22
    dr.ellipse((cx - rn * 1.25, cy - rn * 1.25, cx + rn * 1.25, cy + rn * 1.25), fill=cyan)
    dr.ellipse((cx - rn * 0.85, cy - rn * 0.85, cx + rn * 0.85, cy + rn * 0.85), fill=(255, 255, 255, 255))


_ICON_DRAWERS = {
    "lukthammaetob": _draw_warm_lotus_heart,
    "suttadailyth": _draw_lotus_dharmachakra,
    "khalaprawat": _draw_compass_scroll,
    "mititamnan": _draw_star_spark,
    "wureqphysics": _draw_atom_orbit,
}


def render_channel_wordmark_png(
    channel_key: str,
    *,
    target_width: int = 512,
) -> Image.Image:
    """Render a crisp borderless broadcast RGBA wordmark (icon + bold white @handle + soft drop shadow)."""
    handle = CHANNEL_HANDLES[channel_key]
    drawer = _ICON_DRAWERS[channel_key]

    # 2x supersampled canvas for crisp anti-aliased vector strokes & typography
    ss_w = int(target_width) * 2
    font_size = 110
    font = _load_bold_font(font_size)

    # Measure handle text & size font cleanly so icon + gap + handle fills ~94% of ss_w
    tmp_dr = ImageDraw.Draw(Image.new("RGBA", (10, 10), (0, 0, 0, 0)))
    icon_d = int(round(font_size * 1.02))
    gap = int(round(font_size * 0.26))
    margin = 28

    for _ in range(12):
        tb = tmp_dr.textbbox((0, 0), handle, font=font)
        tw = tb[2] - tb[0]
        th = tb[3] - tb[1]
        icon_d = int(round(font_size * 1.02))
        gap = int(round(font_size * 0.24))
        total_w = margin * 2 + icon_d + gap + tw
        if abs(total_w - ss_w) <= 10:
            break
        scale = (ss_w - margin * 2) / float(max(1, icon_d + gap + tw))
        font_size = max(48, int(round(font_size * scale)))
        font = _load_bold_font(font_size)

    tb = tmp_dr.textbbox((0, 0), handle, font=font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    icon_d = int(round(font_size * 1.02))
    gap = int(round(font_size * 0.24))

    content_h = max(icon_d + 16, th + 18)
    ss_h = content_h + margin * 2
    ss_w_exact = margin * 2 + icon_d + gap + tw

    fg = Image.new("RGBA", (ss_w_exact, ss_h), (0, 0, 0, 0))
    cy = ss_h / 2.0
    icon_cx = margin + icon_d / 2.0
    drawer(fg, icon_cx, cy, icon_d * 0.43)

    # Crisp pure-white bold @handle aligned vertically to icon center
    text_x = margin + icon_d + gap - tb[0]
    text_y = cy - (th / 2.0) - tb[1]
    ImageDraw.Draw(fg).text((text_x, text_y), handle, font=font, fill=(255, 255, 255, 255))

    # Subtle soft dark drop shadow (zero pill/box background) for contrast on both bright & dark scenes
    shadow_alpha = fg.getchannel("A").point(lambda p: int(round(p * 0.72)))
    shadow_solid = Image.new("RGBA", fg.size, (0, 0, 0, 255))
    shadow_solid.putalpha(shadow_alpha)
    shadow_layer = Image.new("RGBA", fg.size, (0, 0, 0, 0))
    shadow_layer.paste(shadow_solid, (3, 5))
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=6.0))

    composed = Image.alpha_composite(shadow_layer, fg)
    bbox = composed.getbbox()
    if bbox is not None:
        pad = 4
        x0 = max(0, bbox[0] - pad)
        y0 = max(0, bbox[1] - pad)
        x1 = min(composed.width, bbox[2] + pad)
        y1 = min(composed.height, bbox[3] + pad)
        composed = composed.crop((x0, y0, x1, y1))

    out_h = max(1, int(round(composed.height * (float(target_width) / float(composed.width)))))
    return composed.resize((int(target_width), out_h), Image.Resampling.LANCZOS)


def generate_all_wordmarks(out_dir: Path = WATERMARKS_DIR, target_width: int = 512) -> Dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: Dict[str, Path] = {}
    for ch_key, mode_codes in CHANNEL_MODES.items():
        img = render_channel_wordmark_png(ch_key, target_width=target_width)
        for mc in mode_codes:
            dest = out_dir / f"{mc}.png"
            img.save(dest, format="PNG", optimize=True)
            written[mc] = dest
    return written


def main() -> int:
    written = generate_all_wordmarks()
    for mc in sorted(written):
        p = written[mc]
        with Image.open(p) as im:
            print(f"✅ {p.relative_to(REPO_ROOT)}: {im.size[0]}x{im.size[1]} ({p.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
