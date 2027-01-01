#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Unified CC0 Audio Kit Builder (`scripts/build_audio_kit.py`).

Populates:
  - `assets/audio/bgm/` — 9 verified CC0-1.0 Public Domain BGM tracks mapped by mood:
      dharma_calm, mystery_history, tense_clock, drama_tense, study_focus,
      emotional_piano, warm_nostalgic, comedy_light, boss_theme
  - `assets/audio/sfx/` — 19 rich, layered, multi-harmonic stereo 48kHz CC0 SFX stingers:
      fanfare_ta_da, record_scratch, dun_dun, sparkle_ding, pop_boing, crickets,
      whoosh_in, gasp_hit, whoosh, pop, paper_slam, school_bell, clock_tick,
      heartbeat, pen_write, tag_slide, temple_bell, page_turn, dramatic_hit
  - `assets/audio/CREDITS.md` — CC0-1.0 provenance ledger.
"""
from __future__ import annotations

import math
import shutil
import wave
from pathlib import Path
from typing import Dict, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
BGM_OUT_DIR = REPO_ROOT / "assets" / "audio" / "bgm"
SFX_OUT_DIR = REPO_ROOT / "assets" / "audio" / "sfx"
SR = 48000

BGM_SOURCE_MAP: Dict[str, Tuple[str, str]] = {
    "dharma_calm.mp3": ("assets/bgm/dharma/bgm_dharma_01_River_Meditation.mp3", "FreePD.com — River Meditation (Jason Shaw, CC0-1.0)"),
    "mystery_history.mp3": ("assets/bgm/anime/bgm_anime_04_Dark_Hallway.mp3", "FreePD.com — Dark Hallway (Kevin MacLeod, CC0-1.0)"),
    "tense_clock.mp3": ("assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3", "FreePD.com — Driving Concern (CC0-1.0)"),
    "drama_tense.mp3": ("assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3", "FreePD.com — Driving Concern (CC0-1.0)"),
    "study_focus.mp3": ("assets/bgm/dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3", "FreePD.com — Calm Sketch for Piano (Kevin MacLeod, CC0-1.0)"),
    "emotional_piano.mp3": ("assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3", "FreePD.com — Emotional Piano (CC0-1.0)"),
    "warm_nostalgic.mp3": ("assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3", "FreePD.com — Piano Magic Motive (Kevin MacLeod, CC0-1.0)"),
    "comedy_light.mp3": ("assets/bgm/comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3", "FreePD.com — Happy Whistling Ukulele (CC0-1.0)"),
    "boss_theme.mp3": ("assets/bgm/anime/bgm_anime_01_Strength_of_the_Titans.mp3", "FreePD.com — Strength of the Titans (Kevin MacLeod, CC0-1.0)"),
}


def _fade(stereo: np.ndarray, in_ms: float = 4.0, out_ms: float = 28.0) -> np.ndarray:
    out = stereo.copy()
    n = out.shape[0]
    if n == 0:
        return out
    fi = min(n // 2, max(1, int(SR * in_ms / 1000.0)))
    fo = min(n // 2, max(1, int(SR * out_ms / 1000.0)))
    if fi > 1:
        r = (0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fi, dtype=np.float32))))[:, None]
        out[:fi] *= r
    if fo > 1:
        r = (0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, fo, dtype=np.float32))))[:, None]
        out[-fo:] *= r
    return out


def _add_stereo_reverb(stereo: np.ndarray, wet: float = 0.22) -> np.ndarray:
    """Lightweight multi-tap stereo comb reverb so stingers sound rich and studio-finished."""
    out = stereo.copy()
    taps = (
        (int(SR * 0.023), 0.34, 0.22),
        (int(SR * 0.041), 0.20, 0.30),
        (int(SR * 0.067), 0.22, 0.16),
        (int(SR * 0.103), 0.12, 0.18),
    )
    n = out.shape[0]
    for delay, g_l, g_r in taps:
        if delay < n:
            out[delay:, 0] += stereo[: n - delay, 0] * (wet * g_l)
            out[delay:, 1] += stereo[: n - delay, 1] * (wet * g_r)
    return out


def _bandpass_1d(x: np.ndarray, lo_hz: float, hi_hz: float) -> np.ndarray:
    """Zero-dependency FFT bandpass filter for crisp Foley shaping."""
    n = len(x)
    if n < 8:
        return x.astype(np.float32)
    freqs = np.fft.rfftfreq(n, d=1.0 / SR)
    spec = np.fft.rfft(x.astype(np.float64))
    mask = ((freqs >= lo_hz) & (freqs <= hi_hz)).astype(np.float64)
    # Soft cosine roll-off edges
    lo_edge = (freqs >= lo_hz * 0.7) & (freqs < lo_hz)
    hi_edge = (freqs > hi_hz) & (freqs <= hi_hz * 1.35)
    if np.any(lo_edge):
        mask[lo_edge] = 0.5 * (1.0 - np.cos(math.pi * (freqs[lo_edge] - lo_hz * 0.7) / max(1.0, lo_hz * 0.3)))
    if np.any(hi_edge):
        mask[hi_edge] = 0.5 * (1.0 + np.cos(math.pi * (freqs[hi_edge] - hi_hz) / max(1.0, hi_hz * 0.35)))
    return np.fft.irfft(spec * mask, n=n).astype(np.float32)


def _brass_note(freq: float, dur: float, amp: float = 0.55) -> np.ndarray:
    """Rich multi-harmonic brass/trumpet tone with lip-buzz attack and gentle vibrato."""
    n = max(8, int(SR * dur))
    t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
    vib = 1.0 + 0.008 * np.sin(2.0 * math.pi * 5.8 * t) * np.clip(t / 0.14, 0.0, 1.0)
    # Pitch scoop on brass attack
    scoop = 1.0 - 0.03 * np.exp(-t * 55.0)
    phase = 2.0 * math.pi * np.cumsum(freq * vib * scoop) / SR
    harmonics = (
        (1.0, 1.00),
        (2.0, 0.72),
        (3.0, 0.54),
        (4.0, 0.38),
        (5.0, 0.25),
        (6.0, 0.15),
        (7.0, 0.09),
    )
    sig = np.zeros(n, dtype=np.float64)
    # Brightness blooms during attack
    bloom = np.clip(t / 0.045, 0.0, 1.0)
    for mult, w in harmonics:
        h_env = 1.0 if mult <= 2.0 else (0.35 + 0.65 * bloom) * np.exp(-t * (0.25 * mult))
        sig += w * h_env * np.sin(mult * phase)
    attack = np.clip(t / 0.018, 0.0, 1.0)
    release = np.clip((dur - t) / min(0.12, dur * 0.35), 0.0, 1.0)
    env = attack * np.minimum(1.0, release) * np.exp(-t * 0.75)
    sig = np.tanh((sig / 2.6) * 1.35) * env * amp
    return sig.astype(np.float32)


def _bell_chime(freq: float, dur: float, amp: float = 0.5, decay: float = 2.6) -> np.ndarray:
    """Inharmonic metallic bell/chime partial stack."""
    n = max(8, int(SR * dur))
    t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
    partials = (
        (1.00, 1.00, 1.0),
        (2.00, 0.52, 1.3),
        (2.76, 0.34, 1.8),
        (4.07, 0.22, 2.4),
        (5.43, 0.12, 3.2),
    )
    sig = np.zeros(n, dtype=np.float64)
    for ratio, w, d_mult in partials:
        sig += w * np.sin(2.0 * math.pi * freq * ratio * t) * np.exp(-decay * d_mult * t)
    env = np.clip(t / 0.004, 0.0, 1.0)
    return (sig / 1.9 * env * amp).astype(np.float32)


def _mix_into(buf: np.ndarray, sig_mono: np.ndarray, start_s: float, pan: float = 0.0) -> None:
    idx = int(round(start_s * SR))
    end = min(buf.shape[0], idx + len(sig_mono))
    if end <= idx:
        return
    seg = sig_mono[: end - idx]
    l_gain = math.cos((pan + 1.0) * math.pi / 4.0)
    r_gain = math.sin((pan + 1.0) * math.pi / 4.0)
    buf[idx:end, 0] += seg * l_gain
    buf[idx:end, 1] += seg * r_gain


def _write_stereo_wav(path: Path, stereo: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = float(np.max(np.abs(stereo))) if stereo.size else 0.0
    if peak > 1e-5:
        stereo = stereo * (0.88 / peak)
    clipped = np.clip(np.nan_to_num(stereo, nan=0.0), -0.96, 0.96)
    pcm = (clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def generate_sfx_waveform(cue: str) -> np.ndarray:
    rng = np.random.default_rng(abs(hash(f"afs_cc0_sfx_{cue}")) % (2**31))

    if cue == "fanfare_ta_da":
        # Lively trumpet fanfare ("แต๊ด-แต้-แดด-แต๊ด-แต๊!") + triumphant C-major brass chord + shimmer
        dur = 1.65
        buf = np.zeros((int(SR * dur), 2), dtype=np.float32)
        notes = [
            (0.02, 523.25, 0.14, 0.58, -0.15),  # C5
            (0.16, 659.25, 0.13, 0.60, 0.12),   # E5
            (0.29, 783.99, 0.15, 0.66, -0.10),  # G5
            (0.45, 783.99, 0.12, 0.64, 0.10),   # G5
            (0.58, 1046.50, 0.92, 0.85, 0.0),   # C6 grand hold!
            (0.58, 783.99, 0.88, 0.52, -0.35),  # G5 harmony
            (0.58, 659.25, 0.86, 0.48, 0.35),   # E5 harmony
            (0.58, 261.63, 0.82, 0.42, 0.0),    # C4 bass brass punch
        ]
        for st, hz, nd, amp, pan in notes:
            _mix_into(buf, _brass_note(hz, nd, amp), st, pan=pan)
        # Bright cymbal shimmer + timpani hit at climax 0.58s
        sh_n = int(SR * 0.75)
        t_sh = np.linspace(0.0, 0.75, sh_n, dtype=np.float32)
        cym = _bandpass_1d(rng.normal(0, 1.0, sh_n), 4800.0, 12500.0) * np.exp(-4.2 * t_sh) * 0.24
        timp = np.sin(2.0 * math.pi * (130.8 * np.exp(-4.0 * t_sh) + 65.4) * t_sh) * np.exp(-6.5 * t_sh) * 0.45
        _mix_into(buf, cym, 0.58, pan=0.25)
        _mix_into(buf, timp, 0.58, pan=-0.1)
        return _fade(_add_stereo_reverb(buf, wet=0.28), 4.0, 90.0)

    if cue == "record_scratch":
        dur = 0.58
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
        # Rapid upward zip then gritty downward turntable stop
        f_inst = np.where(t < 0.14, 240.0 + 1850.0 * (t / 0.14), 2090.0 * np.exp(-6.8 * (t - 0.14)) + 68.0)
        ph = 2.0 * math.pi * np.cumsum(f_inst) / SR
        scratch = (np.sin(ph) * 0.65 + np.sin(2.0 * ph) * 0.35 + np.sin(3.0 * ph) * 0.22)
        scratch = np.tanh(scratch * 2.1)
        crackle = _bandpass_1d(rng.normal(0, 1.0, n), 1600.0, 7200.0) * 0.38
        env = np.clip(t / 0.012, 0.0, 1.0) * np.exp(-3.4 * t)
        mono = (scratch * 0.72 + crackle) * env
        buf = np.stack([mono, mono * 0.92], axis=1).astype(np.float32)
        return _fade(buf, 3.0, 35.0)

    if cue == "dun_dun":
        # Classic dramatic plot-twist double brass+timpani hit (F2 -> E2 minor-second tension!)
        dur = 1.55
        buf = np.zeros((int(SR * dur), 2), dtype=np.float32)
        for st, root_hz, nd, scale in ((0.03, 98.0, 0.36, 0.80), (0.38, 73.42, 1.08, 1.0)):
            _mix_into(buf, _brass_note(root_hz, nd, 0.72 * scale), st, pan=-0.25)
            _mix_into(buf, _brass_note(root_hz * 1.5, nd, 0.50 * scale), st, pan=0.25)
            _mix_into(buf, _brass_note(root_hz * 2.0, nd, 0.42 * scale), st, pan=0.0)
            sn = int(SR * nd)
            tt = np.linspace(0.0, nd, sn, dtype=np.float64)
            sub = np.sin(2.0 * math.pi * (root_hz * 0.75 * np.exp(-6.0 * tt) + root_hz * 0.5) * tt) * np.exp(-3.2 * tt) * 0.65 * scale
            impact = _bandpass_1d(rng.normal(0, 1.0, sn), 180.0, 1800.0) * np.exp(-16.0 * tt) * 0.40 * scale
            _mix_into(buf, (sub + impact).astype(np.float32), st, pan=0.0)
        return _fade(_add_stereo_reverb(buf, wet=0.35), 4.0, 120.0)

    if cue == "sparkle_ding":
        dur = 1.15
        buf = np.zeros((int(SR * dur), 2), dtype=np.float32)
        arp = [
            (0.00, 1046.50, 0.85, 0.65, -0.35),
            (0.06, 1318.51, 0.80, 0.58, -0.10),
            (0.12, 1567.98, 0.82, 0.62, 0.15),
            (0.18, 2093.00, 0.90, 0.75, 0.35),
            (0.24, 2637.02, 0.78, 0.45, -0.20),
        ]
        for st, hz, nd, amp, pan in arp:
            _mix_into(buf, _bell_chime(hz, nd, amp=amp, decay=3.6), st, pan=pan)
        return _fade(_add_stereo_reverb(buf, wet=0.32), 2.0, 90.0)

    if cue == "pop_boing":
        dur = 0.68
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
        # Crisp cork pop in first 45ms + elastic spring boing
        pop_f = 220.0 + 980.0 * np.exp(-55.0 * t)
        pop_ph = 2.0 * math.pi * np.cumsum(pop_f) / SR
        pop_sig = np.sin(pop_ph) * np.exp(-42.0 * t) * 0.70
        boing_f = 240.0 + 180.0 * np.sin(2.0 * math.pi * 13.5 * t) * np.exp(-3.2 * t) + 190.0 * np.clip(t / 0.18, 0.0, 1.0)
        boing_ph = 2.0 * math.pi * np.cumsum(boing_f) / SR
        boing_sig = (np.sin(boing_ph) * 0.65 + np.sin(2.0 * boing_ph) * 0.28 + np.sin(3.0 * boing_ph) * 0.12) * np.exp(-4.2 * t) * (t >= 0.03)
        mono = (pop_sig + boing_sig * 0.85).astype(np.float32)
        buf = np.stack([mono, mono], axis=1)
        return _fade(_add_stereo_reverb(buf, wet=0.14), 2.0, 40.0)

    if cue == "crickets":
        dur = 1.80
        buf = np.zeros((int(SR * dur), 2), dtype=np.float32)
        # Two stereo crickets with realistic 4.4kHz + 8.8kHz rhythmic 3-pulse bursts
        for c_pan, base_f, starts in ((-0.45, 4380.0, (0.08, 0.68, 1.28)), (0.45, 4560.0, (0.24, 0.86, 1.44))):
            for st in starts:
                for p_i in range(3):
                    p_st = st + p_i * 0.048
                    pn = int(SR * 0.032)
                    tt = np.linspace(0.0, 0.032, pn, dtype=np.float64)
                    env = np.sin(math.pi * tt / 0.032) ** 1.4
                    chirp = (np.sin(2.0 * math.pi * base_f * tt) + 0.35 * np.sin(2.0 * math.pi * base_f * 2.0 * tt)) * env * 0.42
                    _mix_into(buf, chirp.astype(np.float32), p_st, pan=c_pan)
        return _fade(_add_stereo_reverb(buf, wet=0.18), 10.0, 80.0)

    if cue in ("whoosh_in", "whoosh"):
        dur = 0.46 if cue == "whoosh_in" else 0.38
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
        noise_l = rng.normal(0, 1.0, n)
        noise_r = rng.normal(0, 1.0, n)
        lo_band = _bandpass_1d(noise_l, 220.0, 1100.0)
        hi_band = _bandpass_1d(noise_r, 1100.0, 4800.0)
        prog = t / dur
        env = np.sin(math.pi * np.clip(prog, 0.0, 1.0)) ** 1.35
        l_sig = (lo_band * (1.0 - prog * 0.4) + hi_band * prog * 0.85) * env * 0.85
        r_sig = (lo_band * (0.6 + prog * 0.4) + hi_band * (1.0 - prog * 0.3) * 0.85) * env * 0.85
        buf = np.stack([l_sig, r_sig], axis=1).astype(np.float32)
        return _fade(buf, 6.0, 40.0)

    if cue in ("gasp_hit", "dramatic_hit"):
        dur = 0.95
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
        # Brief reverse swell -> massive cinematic impact at 0.14s
        swell = _bandpass_1d(rng.normal(0, 1.0, n), 600.0, 3800.0) * np.where(t < 0.14, (t / 0.14) ** 2, 0.0) * 0.45
        th = np.maximum(0.0, t - 0.14)
        active = (t >= 0.14).astype(np.float64)
        sub = np.sin(2.0 * math.pi * (115.0 * np.exp(-9.5 * th) + 42.0) * th) * np.exp(-4.2 * th) * active * 0.88
        crack = _bandpass_1d(rng.normal(0, 1.0, n), 750.0, 5600.0) * np.exp(-15.0 * th) * active * 0.55
        clang = _bell_chime(311.13, dur, amp=0.30, decay=4.5) * active
        mono = (swell + sub + crack + clang).astype(np.float32)
        buf = np.stack([mono, mono * 0.96], axis=1)
        return _fade(_add_stereo_reverb(buf, wet=0.30), 4.0, 90.0)

    if cue == "pop":
        dur = 0.18
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
        f = 280.0 + 760.0 * np.exp(-42.0 * t)
        ph = 2.0 * math.pi * np.cumsum(f) / SR
        mono = ((np.sin(ph) + 0.30 * np.sin(2.0 * ph)) * np.exp(-26.0 * t) * 0.85).astype(np.float32)
        return _fade(np.stack([mono, mono], axis=1), 2.0, 18.0)

    if cue == "paper_slam":
        dur = 0.45
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
        thud = np.sin(2.0 * math.pi * (96.0 * np.exp(-13.0 * t) + 46.0) * t) * np.exp(-16.0 * t) * 0.72
        slap = _bandpass_1d(rng.normal(0, 1.0, n), 850.0, 5200.0) * np.exp(-22.0 * t) * 0.62
        mono = (thud + slap).astype(np.float32)
        return _fade(_add_stereo_reverb(np.stack([mono, mono], axis=1), wet=0.14), 2.0, 45.0)

    if cue == "school_bell":
        dur = 1.65
        buf = np.zeros((int(SR * dur), 2), dtype=np.float32)
        _mix_into(buf, _bell_chime(659.25, 1.15, amp=0.62, decay=2.4), 0.02, pan=-0.15)
        _mix_into(buf, _bell_chime(523.25, 1.15, amp=0.65, decay=2.2), 0.44, pan=0.15)
        return _fade(_add_stereo_reverb(buf, wet=0.28), 4.0, 120.0)

    if cue == "temple_bell":
        # Warm resonant Thai bronze monastery bell (rich deep overtones + warm shimmer)
        dur = 2.60
        buf = np.zeros((int(SR * dur), 2), dtype=np.float32)
        _mix_into(buf, _bell_chime(220.0, 2.55, amp=0.72, decay=1.25), 0.02, pan=-0.08)
        _mix_into(buf, _bell_chime(440.0, 2.10, amp=0.35, decay=1.65), 0.02, pan=0.08)
        return _fade(_add_stereo_reverb(buf, wet=0.36), 6.0, 220.0)

    if cue == "clock_tick":
        dur = 1.60
        buf = np.zeros((int(SR * dur), 2), dtype=np.float32)
        for idx_t, sec in enumerate((0.08, 0.58, 1.08)):
            ln = int(SR * 0.04)
            tt = np.linspace(0.0, 0.04, ln, dtype=np.float64)
            base_hz = 2250.0 if idx_t % 2 == 0 else 1850.0
            tick = (np.sin(2.0 * math.pi * base_hz * tt) * 0.55 + np.sin(2.0 * math.pi * (base_hz * 1.65) * tt) * 0.35) * np.exp(-125.0 * tt)
            _mix_into(buf, tick.astype(np.float32), sec, pan=(-0.12 if idx_t % 2 == 0 else 0.12))
        return _fade(buf, 2.0, 30.0)

    if cue == "page_turn":
        dur = 0.42
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
        rustle = _bandpass_1d(rng.normal(0, 1.0, n), 1400.0, 6800.0)
        env = (np.sin(math.pi * np.clip(t / dur, 0.0, 1.0)) ** 1.2) * (0.65 + 0.35 * np.sin(2.0 * math.pi * 11.0 * t))
        mono = (rustle * env * 0.72).astype(np.float32)
        return _fade(np.stack([mono, mono * 0.9], axis=1), 6.0, 45.0)

    if cue == "pen_write":
        dur = 0.80
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
        scrib = _bandpass_1d(rng.normal(0, 1.0, n), 1600.0, 5600.0)
        env = (np.maximum(0.0, np.sin(2.0 * math.pi * 4.2 * t)) ** 1.5) * np.exp(-1.1 * t)
        mono = (scrib * env * 0.65).astype(np.float32)
        return _fade(np.stack([mono, mono], axis=1), 10.0, 50.0)

    if cue == "tag_slide":
        dur = 0.44
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
        sw = _bandpass_1d(rng.normal(0, 1.0, n), 520.0, 2900.0) * (np.sin(math.pi * t / dur) ** 1.3)
        tap = np.sin(2.0 * math.pi * 480.0 * np.maximum(0.0, t - 0.28)) * np.exp(-38.0 * np.maximum(0.0, t - 0.28)) * (t >= 0.28)
        mono = (sw * 0.6 + tap * 0.4).astype(np.float32)
        return _fade(np.stack([mono, mono], axis=1), 6.0, 35.0)

    if cue == "heartbeat":
        dur = 1.05
        n = int(SR * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
        b1 = np.sin(2.0 * math.pi * 56.0 * t) * np.exp(-20.0 * np.maximum(0.0, t - 0.05)) * (t >= 0.05)
        b2 = np.sin(2.0 * math.pi * 50.0 * t) * np.exp(-22.0 * np.maximum(0.0, t - 0.30)) * (t >= 0.30)
        mono = (b1 * 0.85 + b2 * 0.62).astype(np.float32)
        return _fade(np.stack([mono, mono], axis=1), 4.0, 60.0)

    raise ValueError(f"Unknown SFX cue: {cue}")


ALL_SFX_CUES = (
    "fanfare_ta_da",
    "record_scratch",
    "dun_dun",
    "sparkle_ding",
    "pop_boing",
    "crickets",
    "whoosh_in",
    "gasp_hit",
    "whoosh",
    "pop",
    "paper_slam",
    "school_bell",
    "clock_tick",
    "heartbeat",
    "pen_write",
    "tag_slide",
    "temple_bell",
    "page_turn",
    "dramatic_hit",
)


def build_audio_kit() -> None:
    BGM_OUT_DIR.mkdir(parents=True, exist_ok=True)
    SFX_OUT_DIR.mkdir(parents=True, exist_ok=True)

    credits_lines = [
        "# Unified CC0 Audio Kit Credits (`assets/audio/`)",
        "",
        "All BGM and SFX assets in this folder are 100% copyright-safe (`CC0-1.0 Public Domain`).",
        "",
        "## BGM (`assets/audio/bgm/`)",
        "| File | License | Provenance |",
        "| :--- | :--- | :--- |",
    ]
    for dst_name, (src_rel, credit) in BGM_SOURCE_MAP.items():
        src = REPO_ROOT / src_rel
        dst = BGM_OUT_DIR / dst_name
        if not src.is_file():
            raise FileNotFoundError(f"Missing CC0 source BGM: {src}")
        shutil.copy2(src, dst)
        credits_lines.append(f"| `bgm/{dst_name}` | `CC0-1.0` | {credit} |")
        print(f"🎵 BGM ready: {dst.relative_to(REPO_ROOT)} ({dst.stat().st_size // 1024} KB)")

    credits_lines.extend([
        "",
        "## SFX (`assets/audio/sfx/`)",
        "| File | License | Description |",
        "| :--- | :--- | :--- |",
    ])
    for cue in ALL_SFX_CUES:
        wav_path = SFX_OUT_DIR / f"{cue}.wav"
        stereo = generate_sfx_waveform(cue)
        _write_stereo_wav(wav_path, stereo)
        credits_lines.append(f"| `sfx/{cue}.wav` | `CC0-1.0` | Multi-harmonic layered procedural stereo stinger (48kHz) |")
        print(f"🔊 SFX ready: {wav_path.relative_to(REPO_ROOT)} ({wav_path.stat().st_size // 1024} KB)")

    (REPO_ROOT / "assets" / "audio" / "CREDITS.md").write_text("\n".join(credits_lines) + "\n", encoding="utf-8")
    print(f"✅ Unified CC0 Audio Kit complete ({len(BGM_SOURCE_MAP)} BGM + {len(ALL_SFX_CUES)} SFX)")


if __name__ == "__main__":
    build_audio_kit()
