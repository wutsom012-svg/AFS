#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mode 08 Math Battle 60fps 9:16 Studio Neon Renderer (Anti-Aliased Pillow + 48kHz Harmonic Audio)."""
from __future__ import annotations

import math
import os
import random
import subprocess
import wave
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 720, 1280
FPS = 60
AUDIO_SR = 48000
MIN_VALID_DUR_SEC = 10.0
MAX_SIM_SEC = 42.0
MATCHUP_MODE = str(os.getenv("MATCHUP", "RANDOM") or "RANDOM").strip().upper()

PRIMES = [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47]
FIBS = [1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610, 987]

MATCHUPS = {
    "2N_VS_PRIME2": {
        "title": "2ⁿ VS PRIME²",
        "hook": "WHO BREAKS THROUGH FIRST?",
        "left":  {"name": "2ⁿ",     "color": (0, 245, 255),   "fn": lambda n: 2 ** n},
        "right": {"name": "PRIME²", "color": (255, 46, 151),  "fn": lambda n: (PRIMES[min(n, len(PRIMES) - 1)]) ** 2},
        "barriers": [35, 110, 260, 580, 1200],
    },
    "X2_VS_PLUS25": {
        "title": "×2 VS +25",
        "hook": "EXPONENTIAL VS LINEAR!",
        "left":  {"name": "×2",  "color": (52, 211, 153), "fn": lambda n: 2 ** n},
        "right": {"name": "+25", "color": (251, 191, 36), "fn": lambda n: 25 * (n + 1)},
        "barriers": [40, 120, 280, 560, 1100],
    },
    "FIB_VS_SQUARES": {
        "title": "FIBONACCI VS n²",
        "hook": "WAIT FOR THE COMEBACK...",
        "left":  {"name": "FIB(n)", "color": (167, 139, 250), "fn": lambda n: FIBS[min(n + 2, len(FIBS) - 1)]},
        "right": {"name": "n²",     "color": (251, 146, 60),  "fn": lambda n: (n + 2) ** 2},
        "barriers": [30, 90, 220, 480, 950],
    },
    "3N_VS_N3": {
        "title": "3ⁿ VS n³",
        "hook": "WHICH GROWS FASTER?",
        "left":  {"name": "3ⁿ", "color": (34, 211, 238),  "fn": lambda n: 3 ** n},
        "right": {"name": "n³", "color": (248, 113, 113), "fn": lambda n: (n + 2) ** 3},
        "barriers": [45, 150, 380, 900, 1900],
    },
}


def write_gh_env_multiline(k: str, v: str) -> None:
    gh_env = os.getenv("GITHUB_ENV")
    if gh_env:
        with open(gh_env, "a", encoding="utf-8") as f:
            f.write(f"{k}<<__GH_EOF__\n{v}\n__GH_EOF__\n")


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        "/usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.ttf",
        "/usr/share/fonts/truetype/montserrat/Montserrat-Bold.ttf",
        "/usr/share/fonts/truetype/inter/Inter-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    )
    for p in candidates:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def draw_glow_text(
    canvas: Image.Image,
    pos: Tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: Tuple[int, int, int, int] = (255, 255, 255, 255),
    glow_color: Tuple[int, int, int] | None = None,
    glow_radius: float = 5.0,
    shadow_offset: Tuple[int, int] = (0, 3),
    anchor: str = "mm",
) -> None:
    """Draw crisp typography with soft drop shadow and optional neon glow bloom."""
    x, y = int(pos[0]), int(pos[1])
    if glow_color is not None and glow_radius > 0:
        pad = int(glow_radius * 3) + 24
        tmp = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        td = ImageDraw.Draw(tmp)
        td.text((x, y), text, fill=(*glow_color, 175), font=font, anchor=anchor)
        bbox = tmp.getbbox()
        if bbox:
            x0 = max(0, bbox[0] - pad)
            y0 = max(0, bbox[1] - pad)
            x1 = min(W, bbox[2] + pad)
            y1 = min(H, bbox[3] + pad)
            patch = tmp.crop((x0, y0, x1, y1)).filter(ImageFilter.GaussianBlur(radius=glow_radius))
            canvas.alpha_composite(patch, (x0, y0))

    d = ImageDraw.Draw(canvas)
    if shadow_offset != (0, 0):
        d.text(
            (x + shadow_offset[0], y + shadow_offset[1]),
            text,
            fill=(2, 6, 18, 215),
            font=font,
            anchor=anchor,
        )
    d.text((x, y), text, fill=fill, font=font, anchor=anchor)


def make_background(
    arena_top: int,
    finish_y: int,
    mid_x: int,
    pad: int,
    left_color: Tuple[int, int, int] = (56, 189, 248),
    right_color: Tuple[int, int, int] = (244, 114, 182),
) -> Image.Image:
    """Build deep cosmic radial backdrop with dual team ambient nebulas, subtle grid, and glass header."""
    y = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None]
    x = np.linspace(-1.0, 1.0, W, dtype=np.float32)[None, :]

    # Deep obsidian-indigo base gradient with subtle dual team color nebulas
    rad_center = np.exp(-((x * 1.15) ** 2 + ((y - 0.52) * 1.55) ** 2))
    neb_l = np.exp(-(((x + 0.55) * 1.65) ** 2 + ((y - 0.55) * 1.8) ** 2)) * 0.14
    neb_r = np.exp(-(((x - 0.55) * 1.65) ** 2 + ((y - 0.55) * 1.8) ** 2)) * 0.14

    r = np.clip(4.0 + 10.0 * rad_center + left_color[0] * neb_l + right_color[0] * neb_r, 0, 255)
    g = np.clip(6.0 + 12.0 * rad_center + left_color[1] * neb_l + right_color[1] * neb_r, 0, 255)
    b = np.clip(16.0 + 26.0 * rad_center + left_color[2] * neb_l + right_color[2] * neb_r, 0, 255)
    rgb = np.stack([r, g, b], axis=-1).astype(np.uint8)
    bg = Image.fromarray(rgb, mode="RGB").convert("RGBA")

    # Subtle deterministic starfield
    star_ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(star_ov)
    rng = random.Random(202701)
    for _ in range(90):
        sx = rng.randint(12, W - 12)
        sy = rng.randint(arena_top + 10, finish_y - 10)
        sr = rng.choice((1, 1, 2))
        alpha = rng.randint(35, 115)
        sd.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(226, 232, 240, alpha))

    # Crisp 2x supersampled architectural frame, grid & luminous center divider
    ss = 2
    ov2 = Image.new("RGBA", (W * ss, H * ss), (0, 0, 0, 0))
    d2 = ImageDraw.Draw(ov2)

    for gx in range(pad, W - pad, 40):
        d2.line([(gx * ss, arena_top * ss), (gx * ss, finish_y * ss)], fill=(148, 163, 184, 15), width=2)
    for gy in range(arena_top, finish_y, 40):
        d2.line([(pad * ss, gy * ss), ((W - pad) * ss, gy * ss)], fill=(148, 163, 184, 15), width=2)

    # Outer chamber borders tinted per team
    d2.rounded_rectangle(
        [pad * ss, arena_top * ss, (mid_x - 6) * ss, finish_y * ss],
        radius=16 * ss,
        fill=(4, 12, 24, 52),
        outline=(*left_color, 130),
        width=3 * ss,
    )
    d2.rounded_rectangle(
        [(mid_x + 6) * ss, arena_top * ss, (W - pad) * ss, finish_y * ss],
        radius=16 * ss,
        fill=(18, 6, 22, 52),
        outline=(*right_color, 130),
        width=3 * ss,
    )

    # Glassmorphic header backdrop + luminous bottom rail
    d2.rectangle([0, 0, W * ss, (arena_top - 4) * ss], fill=(8, 13, 28, 215))
    d2.line([(0, (arena_top - 4) * ss), (W * ss, (arena_top - 4) * ss)], fill=(148, 163, 184, 120), width=3 * ss)

    ov = ov2.resize((W, H), Image.Resampling.LANCZOS)

    # Glowing vertical center beam with soft bloom
    beam_glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(beam_glow)
    bd.line([(mid_x, arena_top), (mid_x, finish_y)], fill=(125, 211, 252, 160), width=7)
    beam_glow = beam_glow.filter(ImageFilter.GaussianBlur(radius=5.0))
    bd_core = ImageDraw.Draw(beam_glow)
    bd_core.line([(mid_x, arena_top), (mid_x, finish_y)], fill=(255, 255, 255, 200), width=2)

    out = Image.alpha_composite(bg, star_ov)
    out = Image.alpha_composite(out, ov)
    out = Image.alpha_composite(out, beam_glow)
    return out


def make_ball_sprite(color: Tuple[int, int, int], radius: int) -> Image.Image:
    """2x supersampled anti-aliased glowing neon orb sprite with soft bloom and crisp glass specular core."""
    ss = 2
    glow_pad = 16
    sz1 = (radius + glow_pad) * 2
    sz = sz1 * ss
    r = radius * ss
    cx = cy = sz // 2

    # Soft radial outer neon bloom
    glow = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([cx - r - 6 * ss, cy - r - 6 * ss, cx + r + 6 * ss, cy + r + 6 * ss], fill=(*color, 155))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=6.5 * ss))

    # Crisp glass sphere body + inner core + top-left specular crescent
    core = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    cd = ImageDraw.Draw(core)
    cd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*color, 215), outline=(255, 255, 255, 240), width=2 * ss)

    inner_r = max(2, int(r * 0.56))
    cd.ellipse(
        [cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r],
        fill=(min(255, color[0] + 70), min(255, color[1] + 70), min(255, color[2] + 70), 210),
    )
    hr = max(2, int(r * 0.36))
    hx = cx - int(r * 0.34)
    hy = cy - int(r * 0.34)
    cd.ellipse([hx - hr // 2, hy - hr // 2, hx + hr, hy + hr], fill=(255, 255, 255, 235))

    combined = Image.alpha_composite(glow, core)
    return combined.resize((sz1, sz1), Image.Resampling.LANCZOS)


def make_glow_dot_sprite(color: Tuple[int, int, int], radius: int, alpha: int = 180) -> Image.Image:
    """2x supersampled soft anti-aliased glow dot for smooth trails and impact sparks."""
    ss = 2
    r1 = max(2, int(radius))
    pad = max(4, r1)
    sz1 = (r1 + pad) * 2
    sz = sz1 * ss
    c = sz // 2
    r = r1 * ss
    im = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse([c - r, c - r, c + r, c + r], fill=(*color, max(0, min(255, int(alpha)))))
    im = im.filter(ImageFilter.GaussianBlur(radius=max(1.2, r1 * 0.45) * ss))
    return im.resize((sz1, sz1), Image.Resampling.LANCZOS)


def make_barrier_panel(
    width: int,
    height: int,
    color: Tuple[int, int, int],
    ratio: float,
    flash: int,
    is_front: bool,
) -> Image.Image:
    """2x supersampled anti-aliased glass neon barrier with outer glow, HP fill, and specular edge."""
    ss = 2
    glow_pad = 12
    cw = width + glow_pad * 2
    ch = height + glow_pad * 2
    im = Image.new("RGBA", (cw * ss, ch * ss), (0, 0, 0, 0))

    x0 = glow_pad * ss
    y0 = glow_pad * ss
    x1 = (glow_pad + width) * ss
    y1 = (glow_pad + height) * ss

    # Outer glow halo on active or flashing barrier
    if is_front or flash > 0:
        glow = Image.new("RGBA", (cw * ss, ch * ss), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        g_col = (255, 255, 255, 165) if flash > 0 else (*color, 130)
        gd.rounded_rectangle([x0 - 3 * ss, y0 - 3 * ss, x1 + 3 * ss, y1 + 3 * ss], radius=14 * ss, fill=g_col)
        glow = glow.filter(ImageFilter.GaussianBlur(radius=(7 if flash > 0 else 5) * ss))
        im = Image.alpha_composite(im, glow)

    d = ImageDraw.Draw(im)
    # Subtle drop shadow
    d.rounded_rectangle([x0, y0 + 3 * ss, x1, y1 + 4 * ss], radius=12 * ss, fill=(0, 0, 0, 125))
    # Dark glass shell
    shell_bg = (30, 40, 62, 240) if flash > 0 else (10, 15, 28, 230)
    border_col = (255, 255, 255, 250) if flash > 0 else (*color, 235 if is_front else 160)
    d.rounded_rectangle([x0, y0, x1, y1], radius=12 * ss, fill=shell_bg, outline=border_col, width=(4 if flash > 0 else 3) * ss)

    # Inner translucent neon HP fill
    fill_w = int((width - 8) * max(0.0, min(1.0, ratio))) * ss
    if fill_w > 10 * ss:
        d.rounded_rectangle(
            [x0 + 4 * ss, y0 + 4 * ss, x0 + 4 * ss + fill_w, y1 - 4 * ss],
            radius=9 * ss,
            fill=(*color, 185 if is_front else 105),
        )

    # Top specular glass reflection line
    d.line([(x0 + 14 * ss, y0 + 3 * ss), (x1 - 14 * ss, y0 + 3 * ss)], fill=(255, 255, 255, 170), width=2 * ss)

    # Progressive crack lines when damaged
    mx = (x0 + x1) // 2
    if ratio < 0.65:
        d.line(
            [(mx - 58 * ss, y0 + 4 * ss), (mx - 42 * ss, y0 + 22 * ss), (mx - 54 * ss, y1 - 5 * ss)],
            fill=(255, 255, 255, 175),
            width=2 * ss,
        )
    if ratio < 0.35:
        d.line(
            [(mx + 56 * ss, y0 + 4 * ss), (mx + 38 * ss, y0 + 24 * ss), (mx + 49 * ss, y1 - 5 * ss)],
            fill=(255, 255, 255, 205),
            width=2 * ss,
        )

    return im.resize((cw, ch), Image.Resampling.LANCZOS)


def synthesize_audio(
    events: Sequence[Tuple[float, str, int, int]],
    total_sec: float,
    out_wav: Path,
    *,
    sample_rate: int = AUDIO_SR,
) -> Dict[str, float | int | str]:
    """Synthesize lush 48kHz stereo harmonic marimba/kalimba + impact audio with continuity & polyphony control."""
    sr = int(sample_rate)
    dur_total = max(1.0, float(total_sec))
    n_samples = int(sr * (dur_total + 0.25))
    buf_l = np.zeros(n_samples, dtype=np.float32)
    buf_r = np.zeros(n_samples, dtype=np.float32)

    scale = [523.25, 587.33, 659.25, 783.99, 880.00, 1046.50, 1174.66, 1318.51]
    ev_list = sorted(list(events or []), key=lambda e: float(e[0]))
    if not ev_list or float(ev_list[0][0]) > 0.25:
        ev_list.insert(0, (0.04, "hit", 0, 0))

    # Fill any >1.9s silent gap with gentle pentatonic sparkle notes so audio never drops out
    filled: List[Tuple[float, str, int, int]] = []
    prev_t = 0.0
    sparkle_idx = 0
    for ev in ev_list:
        t_cur = max(0.0, min(dur_total, float(ev[0])))
        while (t_cur - prev_t) > 1.9:
            prev_t = round(prev_t + 1.55, 3)
            if prev_t >= t_cur - 0.18:
                break
            filled.append((prev_t, "hit", sparkle_idx % 2, sparkle_idx % len(scale)))
            sparkle_idx += 1
        filled.append((t_cur, str(ev[1]), int(ev[2]), int(ev[3])))
        prev_t = max(prev_t, t_cur)
    while (dur_total - prev_t) > 1.9:
        prev_t = round(prev_t + 1.55, 3)
        if prev_t >= dur_total - 0.15:
            break
        filled.append((prev_t, "hit", sparkle_idx % 2, sparkle_idx % len(scale)))
        sparkle_idx += 1

    last_hit_t = -1.0
    last_break_t = -1.0
    active_ends: List[float] = []
    rendered_count = 0

    for t, kind, side, intensity in filled:
        idx = int(t * sr)
        if idx < 0 or idx >= n_samples:
            continue
        active_ends = [et for et in active_ends if et > t]

        if kind == "hit":
            if (t - last_break_t) < 0.075 or (t - last_hit_t) < 0.055 or len(active_ends) >= 7:
                continue
            last_hit_t = t
            dur = 0.18
            m = min(int(sr * dur), n_samples - idx)
            tt = np.arange(m, dtype=np.float32) / float(sr)
            freq = scale[intensity % len(scale)] * (1.0 if side == 0 else 1.12246)  # warm major-2nd stereo split
            att = np.minimum(1.0, tt / 0.003)
            poly_scale = 1.0 / math.sqrt(len(active_ends) + 1)
            wave_s = (
                0.66 * np.sin(2.0 * np.pi * freq * tt) * np.exp(-tt * 15.0)
                + 0.24 * np.sin(2.0 * np.pi * freq * 2.0 * tt) * np.exp(-tt * 24.0)
                + 0.10 * np.sin(2.0 * np.pi * freq * 3.0 * tt) * np.exp(-tt * 38.0)
            ) * att * 0.18 * poly_scale
            pan_l = 0.74 if side == 0 else 0.34
            buf_l[idx:idx + m] += wave_s * pan_l
            buf_r[idx:idx + m] += wave_s * (1.08 - pan_l)
            active_ends.append(t + dur)
            rendered_count += 1
        elif kind == "break":
            last_break_t = t
            dur = 0.34
            m = min(int(sr * dur), n_samples - idx)
            tt = np.arange(m, dtype=np.float32) / float(sr)
            freq_sweep = 190.0 * np.exp(-tt * 9.5) + 52.0
            phase = 2.0 * np.pi * np.cumsum(freq_sweep) / float(sr)
            thump = np.sin(phase) * np.exp(-tt * 12.0) * 0.42
            shatter = (
                np.sin(2.0 * np.pi * 1318.5 * tt)
                + 0.55 * np.sin(2.0 * np.pi * 1760.0 * tt)
                + 0.30 * np.sin(2.0 * np.pi * 2093.0 * tt)
            ) * np.exp(-tt * 20.0) * 0.14
            sig = (thump + shatter) * np.minimum(1.0, tt / 0.0025)
            buf_l[idx:idx + m] += sig
            buf_r[idx:idx + m] += sig
            active_ends.append(t + dur)
            rendered_count += 1
        elif kind == "riser":
            dur = 0.95
            m = min(int(sr * dur), n_samples - idx)
            tt = np.arange(m, dtype=np.float32) / float(sr)
            u = tt / max(1e-4, dur)
            f_curve = 329.63 * (2.0 ** (u * 1.15))
            ph = 2.0 * np.pi * np.cumsum(f_curve) / float(sr)
            env = (np.sin(u * np.pi * 0.5) ** 1.3) * np.minimum(1.0, (1.0 - u) / 0.10)
            sig = (0.55 * np.sin(ph) + 0.25 * np.sin(2.0 * ph)) * env * 0.20
            buf_l[idx:idx + m] += sig
            buf_r[idx:idx + m] += sig
            active_ends.append(t + dur)
            rendered_count += 1
        elif kind == "win":
            dur = 1.65
            m = min(int(sr * dur), n_samples - idx)
            tt = np.arange(m, dtype=np.float32) / float(sr)
            sig = np.zeros(m, dtype=np.float32)
            for ci, f in enumerate((523.25, 659.25, 783.99, 1046.50, 1318.51)):
                delay = int(ci * 0.055 * sr)
                if delay < m:
                    sub = tt[:m - delay]
                    att = np.minimum(1.0, sub / 0.004)
                    sig[delay:] += (
                        0.72 * np.sin(2.0 * np.pi * f * sub)
                        + 0.22 * np.sin(2.0 * np.pi * f * 2.0 * sub) * np.exp(-sub * 8.0)
                    ) * att * np.exp(-sub * 2.6) * 0.18
            buf_l[idx:idx + m] += sig
            buf_r[idx:idx + m] += sig
            active_ends.append(t + dur)
            rendered_count += 1

    # Lightweight stereo early-reflection sheen
    wet_l = np.zeros(n_samples, dtype=np.float32)
    wet_r = np.zeros(n_samples, dtype=np.float32)
    for delay_s, amp in ((0.031, 0.18), (0.057, 0.12), (0.093, 0.08)):
        d = int(delay_s * sr)
        if 0 < d < n_samples:
            wet_l[d:] += buf_r[:n_samples - d] * amp
            wet_r[d:] += buf_l[:n_samples - d] * amp
    out_l = 0.94 * buf_l + 0.18 * wet_l
    out_r = 0.94 * buf_r + 0.18 * wet_r

    # Clean fade-in / fade-out + RMS-aware soft limiter
    fi = min(n_samples, int(0.008 * sr))
    fo = min(n_samples, int(0.065 * sr))
    if fi > 1:
        ramp_in = np.linspace(0.0, 1.0, fi, dtype=np.float32)
        out_l[:fi] *= ramp_in
        out_r[:fi] *= ramp_in
    if fo > 1:
        ramp_out = np.linspace(1.0, 0.0, fo, dtype=np.float32)
        out_l[-fo:] *= ramp_out
        out_r[-fo:] *= ramp_out

    rms = float(np.sqrt(0.5 * (np.mean(out_l ** 2) + np.mean(out_r ** 2)) + 1e-12))
    gain = max(0.6, min(4.8, 0.14 / max(rms, 1e-4)))
    out_l = np.tanh(out_l * gain) * 0.78
    out_r = np.tanh(out_r * gain) * 0.78

    stereo = np.empty(n_samples * 2, dtype=np.int16)
    stereo[0::2] = np.clip(out_l * 32767.0, -32767, 32767).astype(np.int16)
    stereo[1::2] = np.clip(out_r * 32767.0, -32767, 32767).astype(np.int16)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())

    return {
        "wav_path": str(out_wav),
        "sample_rate": sr,
        "channels": 2,
        "duration_sec": round(n_samples / float(sr), 3),
        "raw_events": len(events or ()),
        "synthesized_events": rendered_count,
    }


def validate_audio_wav(
    wav_path: Path,
    *,
    min_sec: float = MIN_VALID_DUR_SEC,
    max_sec: float = MAX_SIM_SEC + 6.0,
    max_silence_sec: float = 3.2,
) -> Dict[str, float | int | bool]:
    """Basic audio sanity check: readable stereo 16-bit WAV, healthy duration, non-silent RMS, no >3.2s dead air."""
    p = Path(wav_path)
    if not p.is_file() or p.stat().st_size < 1024:
        raise RuntimeError(f"Math Battle audio WAV missing or too small: {p}")

    with wave.open(str(p), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    if ch != 2 or sw != 2 or sr < 22050 or n_frames <= 0:
        raise RuntimeError(f"Invalid WAV format: ch={ch} sw={sw} sr={sr} frames={n_frames}")

    dur = n_frames / float(sr)
    if not (min_sec <= dur <= max_sec):
        raise RuntimeError(f"Audio duration out of bounds: {dur:.2f}s (expected {min_sec:.1f}-{max_sec:.1f}s)")

    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32767.0
    rms = float(np.sqrt(np.mean(samples ** 2) + 1e-12))
    peak = float(np.max(np.abs(samples)))
    if rms < 0.005:
        raise RuntimeError(f"Audio track is effectively silent (rms={rms:.5f})")

    # Check consecutive silence windows (100ms chunks)
    win = max(1, int(sr * 0.1))
    mono = 0.5 * (samples[0::2] + samples[1::2])
    n_win = len(mono) // win
    max_silent_run = 0
    cur_run = 0
    for wi in range(n_win):
        seg = mono[wi * win:(wi + 1) * win]
        seg_rms = float(np.sqrt(np.mean(seg ** 2) + 1e-12))
        if seg_rms < 0.003:
            cur_run += 1
            if cur_run > max_silent_run:
                max_silent_run = cur_run
        else:
            cur_run = 0
    longest_silence = max_silent_run * 0.1
    if longest_silence > max_silence_sec:
        raise RuntimeError(f"Audio contains sustained silence gap of {longest_silence:.2f}s (> {max_silence_sec:.1f}s)")

    return {
        "ok": True,
        "duration_sec": round(dur, 3),
        "sample_rate": sr,
        "channels": ch,
        "rms": round(rms, 4),
        "peak": round(peak, 4),
        "longest_silence_sec": round(longest_silence, 2),
    }


def validate_duration_and_audio(
    video_duration_sec: float,
    wav_path: Path,
    *,
    min_sec: float = MIN_VALID_DUR_SEC,
    max_sec: float = MAX_SIM_SEC + 6.0,
) -> Dict[str, float | int | bool]:
    """Verify rendered clip duration and synthesized WAV audio sanity before final mux."""
    vd = float(video_duration_sec)
    if not (min_sec <= vd <= max_sec):
        raise RuntimeError(f"Math Battle duration out of bounds: {vd:.2f}s (expected {min_sec:.1f}-{max_sec:.1f}s)")
    audio_stats = validate_audio_wav(wav_path, min_sec=min_sec, max_sec=max_sec)
    if abs(float(audio_stats["duration_sec"]) - vd) > 1.5:
        raise RuntimeError(
            f"Video/audio duration drift too large: video={vd:.2f}s audio={audio_stats['duration_sec']:.2f}s"
        )
    return {
        "ok": True,
        "video_duration_sec": round(vd, 3),
        **audio_stats,
    }


def main() -> None:
    key = MATCHUP_MODE if MATCHUP_MODE in MATCHUPS else random.choice(list(MATCHUPS.keys()))
    cfg = MATCHUPS[key]
    print(f"✨ Generating Math Battle V3.0 (Studio Neon Anti-Aliased): {cfg['title']} ({key})", flush=True)

    font_title = load_font(46)
    font_hook = load_font(20)
    font_side = load_font(30)
    font_cnt = load_font(19)
    font_hp = load_font(25)
    font_badge = load_font(26)
    font_win = load_font(52)
    font_sub = load_font(25)

    arena_top = 248
    finish_y = 1168
    mid_x = W // 2
    pad = 16
    bounds = [(pad + 2, mid_x - 8), (mid_x + 8, W - pad - 2)]

    base_bg = make_background(
        arena_top,
        finish_y,
        mid_x,
        pad,
        left_color=cfg["left"]["color"],
        right_color=cfg["right"]["color"],
    )
    barrier_ys = [488, 622, 756, 890, 1024]
    barrier_h = 48
    tier_colors = [
        (0, 245, 255),
        (167, 139, 250),
        (244, 114, 182),
        (251, 146, 60),
        (250, 204, 21),
    ]

    sprite_cache: Dict[Tuple[Tuple[int, int, int], int], Image.Image] = {}
    dot_cache: Dict[Tuple[Tuple[int, int, int], int, int], Image.Image] = {}

    def get_sprite(color: Tuple[int, int, int], r: int) -> Image.Image:
        k = (color, r)
        if k not in sprite_cache:
            sprite_cache[k] = make_ball_sprite(color, r)
        return sprite_cache[k]

    def get_dot(color: Tuple[int, int, int], r: int, alpha_bucket: int) -> Image.Image:
        k = (color, max(2, r), alpha_bucket)
        if k not in dot_cache:
            dot_cache[k] = make_glow_dot_sprite(color, r, alpha_bucket)
        return dot_cache[k]

    sides = []
    for si, skey in enumerate(("left", "right")):
        scfg = cfg[skey]
        barriers = [
            {
                "y": barrier_ys[bi],
                "hp": cfg["barriers"][bi],
                "max_hp": cfg["barriers"][bi],
                "color": tier_colors[bi],
                "flash": 0,
                "recoil_y": 0.0,
            }
            for bi in range(len(barrier_ys))
        ]
        sides.append({
            "name": scfg["name"],
            "color": scfg["color"],
            "fn": scfg["fn"],
            "barriers": barriers,
            "balls": [],
            "total_spawned": 0,
            "wave": 0,
        })

    particles: List[List] = []
    confetti: List[List] = []
    rings: List[List] = []  # [x, y, radius, max_radius, color, alpha]
    audio_events: List[Tuple[float, str, int, int]] = []
    winner = None
    win_time = None
    riser_emitted = False
    shake_mag = 0.0
    shatter_slow_timer = 0.0
    win_chord_step = 0

    tmp_vid = Path("_battle_video.mp4")
    tmp_wav = Path("_battle_audio.wav")
    out_mp4 = Path(f"math_battle_{key.lower()}.mp4")

    ff_proc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
            "-i", "-",
            "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
            str(tmp_vid),
        ],
        stdin=subprocess.PIPE,
    )

    dt = 1.0 / FPS
    sub_steps = 4
    gravity = 940.0
    wave_interval = 2.0
    next_wave_t = 0.25
    frame_idx = 0
    max_frames = int(MAX_SIM_SEC * FPS)
    hold_after_win = 2.8

    while frame_idx < max_frames:
        t = frame_idx * dt

        # Check climax tension state: any side on its final barrier (<=45% HP) or sprinting to finish
        in_final_tension = False
        if winner is None:
            for sd in sides:
                rem_b = [b for b in sd["barriers"] if b["hp"] > 0]
                if len(rem_b) == 0 or (len(rem_b) == 1 and rem_b[0]["hp"] <= rem_b[0]["max_hp"] * 0.45):
                    in_final_tension = True
                    break

        time_scale = 1.0
        if winner is None and in_final_tension:
            time_scale = 0.68
            if not riser_emitted:
                riser_emitted = True
                audio_events.append((t, "riser", 0, 0))
        elif winner is not None and shatter_slow_timer > 0.0:
            shatter_slow_timer = max(0.0, shatter_slow_timer - dt)
            time_scale = 0.36

        sim_dt = dt * time_scale
        sub_dt = sim_dt / sub_steps

        # Spawn waves
        if winner is None and t >= next_wave_t:
            next_wave_t += wave_interval
            for si, sd in enumerate(sides):
                n = sd["wave"]
                qty = max(1, int(sd["fn"](n)))
                sd["wave"] += 1
                sd["total_spawned"] += qty

                room = max(0, 180 - len(sd["balls"]))
                spawn_n = min(qty, max(6, room))
                dmg = max(1, int(round(qty / max(1, spawn_n))))
                x0, x1 = bounds[si]
                cx = (x0 + x1) * 0.5
                for _ in range(spawn_n):
                    bx = cx + random.uniform(-65, 65)
                    by = arena_top + random.uniform(14, 46)
                    sd["balls"].append({
                        "x": bx,
                        "y": by,
                        "vx": random.uniform(-220, 220),
                        "vy": random.uniform(-40, 120),
                        "r": 9 if dmg == 1 else min(14, 9 + int(math.log2(dmg + 1))),
                        "dmg": dmg,
                        "trail": [(bx, by)],
                    })

        # Sub-stepped Anti-Tunneling Physics
        for _ in range(sub_steps):
            for si, sd in enumerate(sides):
                x0, x1 = bounds[si]
                top_b = next((b for b in sd["barriers"] if b["hp"] > 0), None)

                for ball in sd["balls"]:
                    ball["vy"] += gravity * sub_dt
                    ball["x"] += ball["vx"] * sub_dt
                    ball["y"] += ball["vy"] * sub_dt

                    r = ball["r"]
                    if ball["x"] - r < x0:
                        ball["x"] = x0 + r
                        ball["vx"] = abs(ball["vx"]) * 0.94
                    elif ball["x"] + r > x1:
                        ball["x"] = x1 - r
                        ball["vx"] = -abs(ball["vx"]) * 0.94

                    if ball["y"] - r < arena_top:
                        ball["y"] = arena_top + r
                        ball["vy"] = abs(ball["vy"]) * 0.85

                    # Strict Floor Block: IMPOSSIBLE to fall through unbroken barrier
                    if top_b is not None and top_b["hp"] > 0:
                        by0 = top_b["y"]
                        if ball["y"] + r >= by0:
                            ball["y"] = by0 - r
                            ball["vy"] = -max(300.0, abs(ball["vy"]) * 0.84)
                            ball["vx"] += random.uniform(-65, 65)
                            ball["vx"] = max(-360.0, min(360.0, ball["vx"]))

                            top_b["hp"] = max(0, top_b["hp"] - ball["dmg"])
                            top_b["flash"] = 4
                            top_b["recoil_y"] = min(3.5, top_b["recoil_y"] + 1.8)
                            audio_events.append((t, "hit", si, sd["wave"]))
                            if len(particles) < 180:
                                particles.append([
                                    ball["x"],
                                    by0,
                                    random.uniform(-170, 170),
                                    random.uniform(-220, -45),
                                    top_b["color"],
                                    18,
                                ])

                            if top_b["hp"] == 0:
                                audio_events.append((t, "break", si, 0))
                                shake_mag = max(shake_mag, 7.5)
                                rings.append([(x0 + x1) * 0.5, by0 + barrier_h * 0.5, 22.0, 235.0, top_b["color"], 235])
                                rings.append([(x0 + x1) * 0.5, by0 + barrier_h * 0.5, 14.0, 175.0, (255, 255, 255), 220])
                                for _ in range(32):
                                    particles.append([
                                        random.uniform(x0 + 10, x1 - 10),
                                        by0 + barrier_h * 0.5,
                                        random.uniform(-310, 310),
                                        random.uniform(-290, 130),
                                        top_b["color"],
                                        30,
                                    ])
                                top_b = next((b for b in sd["barriers"] if b["hp"] > 0), None)
                    else:
                        if winner is None and ball["y"] + r >= finish_y:
                            winner = si
                            win_time = t
                            shatter_slow_timer = 0.55
                            shake_mag = 14.0
                            audio_events.append((t, "win", si, 0))
                            rings.append([ball["x"], finish_y, 20.0, 320.0, sd["color"], 245])
                            rings.append([ball["x"], finish_y, 12.0, 230.0, (255, 255, 255), 235])
                            for _ in range(70):
                                particles.append([
                                    ball["x"], finish_y,
                                    random.uniform(-390, 390), random.uniform(-580, -140),
                                    sd["color"] if random.random() > 0.25 else (254, 240, 138),
                                    48,
                                ])
                            for _ in range(80):
                                confetti.append([
                                    ball["x"] + random.uniform(-90, 90),
                                    finish_y - random.uniform(10, 80),
                                    random.uniform(-260, 260),
                                    random.uniform(-620, -240),
                                    random.choice([sd["color"], (254, 240, 138), (255, 255, 255)]),
                                    random.randint(6, 11),
                                    random.randint(4, 7),
                                    90,
                                ])

        # Sparkle resolving hits during post-win hold so audio stays lush
        if winner is not None and win_time is not None:
            hold_elapsed = t - win_time
            if win_chord_step < 2 and hold_elapsed >= 0.85 + win_chord_step * 0.9:
                audio_events.append((t, "hit", winner, 5 + win_chord_step * 2))
                win_chord_step += 1

        # Update trails, barrier flashes/recoil, particles, confetti, rings, shake
        for sd in sides:
            for b in sd["barriers"]:
                if b["flash"] > 0:
                    b["flash"] -= 1
                if b["recoil_y"] > 0.05:
                    b["recoil_y"] *= 0.72
                else:
                    b["recoil_y"] = 0.0
            for ball in sd["balls"]:
                ball["trail"].append((ball["x"], ball["y"]))
                if len(ball["trail"]) > 6:
                    ball["trail"].pop(0)

        fx_dt = dt * (0.36 if shatter_slow_timer > 0.0 else time_scale)
        particles = [
            [p[0] + p[2] * fx_dt, p[1] + p[3] * fx_dt, p[2] * 0.985, p[3] + 500 * fx_dt, p[4], p[5] - 1]
            for p in particles
            if p[5] > 1
        ]
        confetti = [
            [c[0] + c[2] * fx_dt, c[1] + c[3] * fx_dt, c[2] * 0.98, c[3] + 540 * fx_dt, c[4], c[5], c[6], c[7] - 1]
            for c in confetti
            if c[7] > 1
        ]
        rings = [
            [rg[0], rg[1], rg[2] + 13.0 * (0.45 if shatter_slow_timer > 0.0 else 1.0), rg[3], rg[4], max(0, rg[5] - 11)]
            for rg in rings
            if rg[5] > 12 and rg[2] < rg[3]
        ]
        shake_mag *= 0.86
        if shake_mag < 0.2:
            shake_mag = 0.0

        # Render Frame (Studio Neon Anti-Aliased Glass Compositing)
        frame = base_bg.copy()
        shx = int(round(random.uniform(-shake_mag, shake_mag))) if shake_mag > 0 else 0
        shy = int(round(random.uniform(-shake_mag, shake_mag))) if shake_mag > 0 else 0

        # Header HUD Typography & Team Stat Pills
        draw_glow_text(frame, (W // 2, 46), cfg["title"], font_title, (255, 255, 255, 255), (56, 189, 248), glow_radius=5.5)
        draw_glow_text(frame, (W // 2, 92), cfg["hook"], font_hook, (254, 240, 138, 245), (245, 158, 11), glow_radius=3.0)

        hud_ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        hd = ImageDraw.Draw(hud_ov)
        for si, sd in enumerate(sides):
            bx0, bx1 = bounds[si]
            cleared = sum(1 for b in sd["barriers"] if b["hp"] <= 0)
            hd.rounded_rectangle(
                [bx0, 116, bx1, 232],
                radius=16,
                fill=(10, 16, 34, 215),
                outline=(*sd["color"], 215),
                width=2,
            )
            # Progress bar inside team pill
            pb_x0, pb_x1 = bx0 + 16, bx1 - 16
            hd.rounded_rectangle([pb_x0, 212, pb_x1, 222], radius=5, fill=(255, 255, 255, 28))
            if cleared > 0:
                pw = max(12, int((pb_x1 - pb_x0) * (cleared / len(sd["barriers"]))))
                hd.rounded_rectangle([pb_x0, 212, pb_x0 + pw, 222], radius=5, fill=(*sd["color"], 235))

        # Glass Finish Line
        hd.rounded_rectangle(
            [pad + shx, finish_y + shy, W - pad + shx, finish_y + 46 + shy],
            radius=13,
            fill=(16, 185, 129, 78),
            outline=(52, 211, 153, 240),
            width=3,
        )
        hd.line([(pad + 14 + shx, finish_y + 3 + shy), (W - pad - 14 + shx, finish_y + 3 + shy)], fill=(255, 255, 255, 155), width=2)
        frame = Image.alpha_composite(frame, hud_ov)

        for si, sd in enumerate(sides):
            cx = (bounds[si][0] + bounds[si][1]) // 2
            cleared = sum(1 for b in sd["barriers"] if b["hp"] <= 0)
            draw_glow_text(frame, (cx, 146), sd["name"], font_side, (*sd["color"], 255), sd["color"], glow_radius=4.5)
            draw_glow_text(
                frame,
                (cx, 186),
                f"BALLS: {sd['total_spawned']:,}  •  {cleared}/{len(sd['barriers'])}",
                font_cnt,
                (226, 232, 240, 245),
                None,
                shadow_offset=(0, 2),
            )
        draw_glow_text(frame, (W // 2 + shx, finish_y + 23 + shy), "FINISH LINE", font_hp, (255, 255, 255, 255), (16, 185, 129), glow_radius=4.0)

        # Anti-aliased Glass Barriers with glow, recoil, cracks & shadowed HP text
        for si, sd in enumerate(sides):
            x0, x1 = bounds[si]
            bx0, bx1 = x0 + 6, x1 - 6
            bw = bx1 - bx0
            first_alive_seen = False
            for b in sd["barriers"]:
                if b["hp"] <= 0:
                    continue
                is_front = not first_alive_seen
                first_alive_seen = True
                ratio = b["hp"] / max(1, b["max_hp"])
                panel = make_barrier_panel(bw, barrier_h, b["color"], ratio, b["flash"], is_front)
                py = int(round(b["y"] + b["recoil_y"])) + shy
                frame.alpha_composite(panel, (bx0 - 12 + shx, py - 12))
                draw_glow_text(
                    frame,
                    ((bx0 + bx1) // 2 + shx, py + barrier_h // 2),
                    f"{b['hp']:,}",
                    font_hp,
                    (255, 255, 255, 255),
                    b["color"] if is_front else None,
                    glow_radius=3.0 if is_front else 0.0,
                    shadow_offset=(0, 2),
                )

        # Smooth anti-aliased glowing motion trails
        for sd in sides:
            col = sd["color"]
            for ball in sd["balls"]:
                tr = ball["trail"]
                n_tr = len(tr)
                for ti, (tx, ty) in enumerate(tr[:-1]):
                    frac = (ti + 1) / max(1, n_tr)
                    tr_r = max(2, int(ball["r"] * frac * 0.68))
                    a_bkt = int(round((110 * frac * frac) / 20.0)) * 20
                    if a_bkt <= 0:
                        continue
                    dot = get_dot(col, tr_r, a_bkt)
                    dh = dot.width // 2
                    frame.alpha_composite(dot, (int(tx) - dh + shx, int(ty) - dh + shy))

        # Shockwave rings (anti-aliased via 2x local overlay when active)
        if rings or confetti:
            fx_ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            fd = ImageDraw.Draw(fx_ov)
            for rg in rings:
                rx, ry, rr, _, rcol, ralpha = rg
                fd.ellipse([rx - rr + shx, ry - rr + shy, rx + rr + shx, ry + rr + shy], outline=(*rcol, int(ralpha)), width=4)
            for cf in confetti:
                cx_p, cy_p, _, _, ccol, cw_p, ch_p, clife = cf
                ca = min(255, int(clife * 3.2))
                fd.rectangle([cx_p - cw_p // 2, cy_p - ch_p // 2, cx_p + cw_p // 2, cy_p + ch_p // 2], fill=(*ccol, ca))
            frame = Image.alpha_composite(frame, fx_ov)

        # Glowing sparks
        for p in particles:
            px, py, _, _, pcol, life = p
            pr = max(2, int(life * 0.20))
            a_bkt = min(240, max(40, int(round((life * 10) / 30.0)) * 30))
            dot = get_dot(pcol, pr, a_bkt)
            dh = dot.width // 2
            frame.alpha_composite(dot, (int(px) - dh + shx, int(py) - dh + shy))

        # Composite 2x supersampled glowing glass ball sprites
        for sd in sides:
            col = sd["color"]
            for ball in sd["balls"]:
                sp = get_sprite(col, ball["r"])
                half = sp.width // 2
                frame.alpha_composite(sp, (int(ball["x"]) - half + shx, int(ball["y"]) - half + shy))

        # Final tension badge during last barrier / sprint
        if winner is None and in_final_tension:
            pulse_a = int(175 + 60 * math.sin(t * 14.0))
            badge_ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            bd = ImageDraw.Draw(badge_ov)
            bd.rounded_rectangle([W // 2 - 170, finish_y - 68, W // 2 + 170, finish_y - 18], radius=25, fill=(32, 12, 46, pulse_a), outline=(250, 204, 21, 240), width=3)
            frame = Image.alpha_composite(frame, badge_ov)
            draw_glow_text(frame, (W // 2, finish_y - 43), "FINAL SPRINT!", font_badge, (254, 240, 138, 255), (245, 158, 11), glow_radius=4.0)

        # Glowing Glass Winner Banner (fades in right after slow-mo victory beat)
        if winner is not None and win_time is not None and (t - win_time) >= 0.40:
            wsd = sides[winner]
            fade = min(1.0, (t - win_time - 0.40) / 0.35)
            win_ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            wd = ImageDraw.Draw(win_ov)
            wd.rectangle([0, 0, W, H], fill=(2, 5, 14, int(95 * fade)))
            wd.rounded_rectangle(
                [58, 505, W - 58, 735],
                radius=28,
                fill=(10, 16, 36, int(235 * fade)),
                outline=(*wsd["color"], int(250 * fade)),
                width=5,
            )
            wd.line([(92, 511), (W - 92, 511)], fill=(255, 255, 255, int(165 * fade)), width=2)
            frame = Image.alpha_composite(frame, win_ov)
            if fade > 0.25:
                draw_glow_text(frame, (W // 2, 584), f"{wsd['name']} WINS!", font_win, (*wsd["color"], int(255 * fade)), wsd["color"], glow_radius=7.0)
                draw_glow_text(
                    frame,
                    (W // 2, 666),
                    f"Total Balls: {wsd['total_spawned']:,}  •  {win_time:.1f}s",
                    font_sub,
                    (241, 245, 249, int(245 * fade)),
                    None,
                    shadow_offset=(0, 2),
                )

        ff_proc.stdin.write(frame.convert("RGB").tobytes())
        frame_idx += 1

        if winner is not None and win_time is not None and (t - win_time) >= hold_after_win:
            break

    ff_proc.stdin.close()
    rc = ff_proc.wait()
    if rc != 0 or not tmp_vid.is_file():
        raise RuntimeError(f"Math Battle video encode failed (rc={rc})")

    total_dur = frame_idx / float(FPS)
    print(f"🎞️ Rendered {frame_idx} frames ({total_dur:.1f}s), synthesizing 48kHz stereo audio...", flush=True)

    synth_info = synthesize_audio(audio_events, total_dur, tmp_wav, sample_rate=AUDIO_SR)
    sanity = validate_duration_and_audio(total_dur, tmp_wav)
    print(
        f"🔊 [Math Battle Sanity OK] dur={sanity['video_duration_sec']}s "
        f"audio={sanity['duration_sec']}s sr={sanity['sample_rate']}Hz "
        f"rms={sanity['rms']} peak={sanity['peak']} maxSil={sanity['longest_silence_sec']}s "
        f"events={synth_info['synthesized_events']}/{synth_info['raw_events']}",
        flush=True,
    )

    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(tmp_vid), "-i", str(tmp_wav),
            "-vf", "scale=1080:1920:flags=lanczos,setsar=1,setdar=9/16",
            "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", str(AUDIO_SR), "-b:a", "192k", "-shortest", "-movflags", "+faststart",
            str(out_mp4),
        ],
        check=True,
    )
    tmp_vid.unlink(missing_ok=True)
    tmp_wav.unlink(missing_ok=True)

    win_name = sides[winner]["name"] if winner is not None else "DRAW"
    caption = (
        f"{cfg['title']} — Who did you bet on? 👇\n\n"
        f"Winner: {win_name} 🏆\n"
        f"Comment the next math battle you want to see!\n\n"
        f"#mathbattle #satisfying #oddlysatisfying #physics #simulation #reels #math"
    )
    write_gh_env_multiline("BATTLE_MP4", str(out_mp4))
    write_gh_env_multiline("BATTLE_CAPTION", caption)
    print(f"✅ Done V3.0: {out_mp4} ({out_mp4.stat().st_size / 1048576:.1f} MB)", flush=True)


if __name__ == "__main__":
    main()
