#!/usr/bin/env python3
"""
Reusable Pillow die-cut sticker outline & soft drop-shadow helper for Mode 12 sprites.

Produces crisp, rounded LHOPLAY-style white sticker outlines behind RGBA character/prop
cutouts with a subtle soft drop shadow while preserving transparent canvas bounds.
"""

from __future__ import annotations

from typing import Tuple

from PIL import Image, ImageChops, ImageFilter


def _normalize_rgba_color(color: Tuple[int, ...]) -> Tuple[int, int, int, int]:
    if len(color) == 3:
        r, g, b = (int(max(0, min(255, c))) for c in color)
        return (r, g, b, 255)
    if len(color) >= 4:
        r, g, b, a = (int(max(0, min(255, c))) for c in color[:4])
        return (r, g, b, a)
    return (255, 255, 255, 255)


def _dilate_alpha_circular(alpha: Image.Image, radius: int) -> Image.Image:
    """Dilate an L-mode alpha mask by ``radius`` px using a smooth circular footprint."""
    r = int(round(radius))
    if r <= 0:
        return alpha.copy()

    # Composite shifted copies over all offsets inside the disk of radius `r`.
    # This gives a clean, rounded, non-blocky outline using pure Pillow (no extra deps).
    r_sq = r * r
    w, h = alpha.size
    dilated = alpha.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if dx == 0 and dy == 0:
                continue
            if dx * dx + dy * dy > r_sq:
                continue
            shifted = Image.new("L", (w, h), 0)
            src_x0 = max(0, -dx)
            src_y0 = max(0, -dy)
            src_x1 = min(w, w - dx)
            src_y1 = min(h, h - dy)
            if src_x1 <= src_x0 or src_y1 <= src_y0:
                continue
            dst_x0 = max(0, dx)
            dst_y0 = max(0, dy)
            shifted.paste(alpha.crop((src_x0, src_y0, src_x1, src_y1)), (dst_x0, dst_y0))
            dilated = ImageChops.lighter(dilated, shifted)

    # Light anti-aliasing pass on the outer edge while keeping the interior solid.
    if r >= 2:
        soft = dilated.filter(ImageFilter.GaussianBlur(radius=0.65))
        dilated = soft.point(lambda p: 0 if p < 24 else (255 if p > 220 else p))
    return dilated


def apply_diecut_outline(
    img: Image.Image,
    width: int = 5,
    color: Tuple[int, int, int, int] = (255, 255, 255, 255),
    shadow_offset: Tuple[int, int] = (0, 6),
    shadow_alpha: int = 60,
) -> Image.Image:
    """
    Add a crisp LHOPLAY-style die-cut sticker outline and subtle soft drop shadow
    behind an RGBA sprite while preserving transparent canvas bounds.

    Parameters
    ----------
    img:
        Source Pillow image (converted to RGBA; never mutated in place).
    width:
        Outline stroke width in pixels (default: 5).
    color:
        Outline RGBA color (default: opaque white ``(255, 255, 255, 255)``).
    shadow_offset:
        ``(dx, dy)`` drop-shadow offset in pixels (default: ``(0, 6)``).
    shadow_alpha:
        Peak drop-shadow opacity in ``0..255`` (default: 60). ``0`` disables the shadow.

    Returns
    -------
    PIL.Image.Image
        New RGBA image containing the soft drop shadow, die-cut outline, and original
        sprite composited on a transparent canvas sized so neither outline nor shadow clips.
    """
    src = img.convert("RGBA")
    src_w, src_h = src.size
    outline_w = max(0, int(round(width)))
    out_rgba = _normalize_rgba_color(color)
    sh_dx, sh_dy = int(round(shadow_offset[0])), int(round(shadow_offset[1]))
    sh_a = max(0, min(255, int(round(shadow_alpha))))
    sh_blur = max(2, int(round(outline_w * 0.8))) if sh_a > 0 else 0
    sh_pad = sh_blur * 2 if sh_a > 0 else 0

    pad_left = outline_w + (max(0, -sh_dx) + sh_pad if sh_a > 0 else 0)
    pad_right = outline_w + (max(0, sh_dx) + sh_pad if sh_a > 0 else 0)
    pad_top = outline_w + (max(0, -sh_dy) + sh_pad if sh_a > 0 else 0)
    pad_bottom = outline_w + (max(0, sh_dy) + sh_pad if sh_a > 0 else 0)

    canvas_w = src_w + pad_left + pad_right
    canvas_h = src_h + pad_top + pad_bottom
    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

    # Place original sprite inside the padded transparent canvas.
    sprite_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    sprite_layer.paste(src, (pad_left, pad_top))
    base_alpha = sprite_layer.getchannel("A")

    # Skip drawing outline/shadow for completely transparent sprites.
    if base_alpha.getbbox() is None:
        return canvas

    # 1. Dilate alpha channel for the crisp rounded die-cut sticker outline.
    dilated_alpha = _dilate_alpha_circular(base_alpha, outline_w) if outline_w > 0 else base_alpha

    # 2. Soft drop shadow behind the outline silhouette.
    if sh_a > 0:
        shadow_mask = dilated_alpha.filter(ImageFilter.GaussianBlur(radius=float(sh_blur)))
        shadow_mask = shadow_mask.point(lambda p: int(round(p * (sh_a / 255.0))))
        shadow_shifted = Image.new("L", (canvas_w, canvas_h), 0)
        shadow_shifted.paste(shadow_mask, (sh_dx, sh_dy))
        shadow_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        shadow_layer.putalpha(shadow_shifted)
        canvas = Image.alpha_composite(canvas, shadow_layer)

    # 3. Crisp die-cut outline behind the sprite.
    if outline_w > 0 and out_rgba[3] > 0:
        outline_alpha = dilated_alpha.point(lambda p: int(round(p * (out_rgba[3] / 255.0))))
        outline_layer = Image.new("RGBA", (canvas_w, canvas_h), (out_rgba[0], out_rgba[1], out_rgba[2], 0))
        outline_layer.putalpha(outline_alpha)
        canvas = Image.alpha_composite(canvas, outline_layer)

    # 4. Original sprite cleanly on top.
    canvas = Image.alpha_composite(canvas, sprite_layer)
    return canvas
