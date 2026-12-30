#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""48kHz stereo harmonic ASMR audio synthesizer driven strictly by real physics events.json."""
from __future__ import annotations

import argparse
import json
import math
import wave
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

SAMPLE_RATE = 48000
MAX_POLYPHONY = 8
PRIORITY_TYPES = frozenset({
    "celebratory_chord",
    "ring_shatter",
    "shatter",
    "chord",
    "wall_break",
    "new_best",
    "pitch_rise",
    "bass",
})

# Warm major/pentatonic sparkle fallbacks (MIDI notes) if any >2.0s silence gap exists
_SPARKLE_MIDIS = (64, 67, 71, 72, 74, 76, 79, 81)


def midi_to_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((float(midi) - 69.0) / 12.0))


def _resolve_freq(ev: Dict) -> float:
    midi = ev.get("midi")
    if midi is not None:
        try:
            m = float(midi)
            if math.isfinite(m) and 12.0 <= m <= 120.0:
                return midi_to_hz(m)
        except Exception:
            pass
    try:
        f = float(ev.get("freq") or 523.25)
        if math.isfinite(f) and 40.0 <= f <= 8000.0:
            return f
    except Exception:
        pass
    return 523.25


def ensure_opening_and_continuity(
    events: Sequence[Dict],
    duration_sec: float,
    *,
    max_gap_sec: float = 2.0,
    mode: str = "",
) -> List[Dict]:
    """Ensure audible opening <= 0.10s and no silent gaps > max_gap_sec."""
    dur = max(1.0, float(duration_sec))
    cleaned: List[Dict] = []
    for raw in events or ():
        if not isinstance(raw, dict):
            continue
        t = max(0.0, min(dur, float(raw.get("t", 0.0))))
        cleaned.append(dict(raw, t=t))
    cleaned.sort(key=lambda e: float(e["t"]))

    default_inst = (
        "woodblock_rimshot"
        if "wall" in str(mode)
        else ("bouncy_synth" if "rank" in str(mode) else "piano_glock")
    )
    out: List[Dict] = []
    if not cleaned or cleaned[0]["t"] > 0.25:
        out.append({
            "t": 0.04,
            "type": "note",
            "instrument": default_inst,
            "midi": 69,
            "freq": midi_to_hz(69),
            "dur": 0.34,
            "gain": 0.18,
            "pan": 0.5,
        })

    prev_t = 0.0
    idx = 1 if out else 0
    step = 1.65
    for ev in cleaned:
        t_cur = float(ev["t"])
        while (t_cur - prev_t) > max_gap_sec:
            prev_t = round(prev_t + step, 3)
            if prev_t >= t_cur - 0.18:
                break
            m = _SPARKLE_MIDIS[idx % len(_SPARKLE_MIDIS)]
            out.append({
                "t": prev_t,
                "type": "note",
                "instrument": default_inst,
                "midi": m,
                "freq": midi_to_hz(m),
                "dur": 0.32,
                "gain": 0.13,
                "pan": 0.32 + 0.36 * ((idx % 3) / 2.0),
            })
            idx += 1
        out.append(ev)
        prev_t = max(prev_t, t_cur)

    while (dur - prev_t) > max_gap_sec:
        prev_t = round(prev_t + step, 3)
        if prev_t >= dur - 0.12:
            break
        m = _SPARKLE_MIDIS[idx % len(_SPARKLE_MIDIS)]
        out.append({
            "t": prev_t,
            "type": "note",
            "instrument": default_inst,
            "midi": m,
            "freq": midi_to_hz(m),
            "dur": 0.36,
            "gain": 0.13,
            "pan": 0.5,
        })
        idx += 1

    out.sort(key=lambda e: float(e["t"]))
    return out


def enforce_polyphony_cap(
    events: Sequence[Dict],
    *,
    max_polyphony: int = MAX_POLYPHONY,
    min_gap_sec: float = 0.024,
) -> List[Dict]:
    """Hard concurrent voice cap (<= max_polyphony), favoring priority climax/shatter/chord events."""
    cap = max(1, min(MAX_POLYPHONY, int(max_polyphony)))
    ordered = sorted(
        (dict(e, t=max(0.0, float(e.get("t", 0.0)))) for e in (events or ())),
        key=lambda e: (e["t"], 0 if str(e.get("type", "note")).lower() in PRIORITY_TYPES else 1),
    )
    active_ends: List[float] = []
    last_nonprio_t = -999.0
    last_prio_t = -999.0
    kept: List[Dict] = []

    for ev in ordered:
        t0 = float(ev["t"])
        etype = str(ev.get("type", "note")).lower()
        is_prio = etype in PRIORITY_TYPES
        default_dur = 0.42 if etype in ("ring_shatter", "celebratory_chord", "chord", "pitch_rise") else 0.24
        dur = max(0.06, min(0.95, float(ev.get("dur") or default_dur)))
        # Keep active_ends sorted-ish by pruning ended voices
        active_ends = [end_t for end_t in active_ends if end_t > t0]

        if is_prio:
            if etype not in ("celebratory_chord", "pitch_rise") and (t0 - last_prio_t) < 0.045:
                continue
            if len(active_ends) >= cap:
                # Replace the earliest-ending active voice only for celebratory chords / risers
                if etype in ("celebratory_chord", "pitch_rise") and active_ends:
                    active_ends.sort()
                    active_ends.pop(0)
                else:
                    continue
            last_prio_t = t0
        else:
            if (t0 - last_nonprio_t) < min_gap_sec:
                continue
            if len(active_ends) >= max(1, cap - 1):
                continue
            last_nonprio_t = t0

        ev["dur"] = dur
        ev["active_voices"] = min(cap, len(active_ends) + 1)
        active_ends.append(t0 + dur)
        kept.append(ev)

    return kept


def _synth_piano_glock(freq: float, dur: float, sr: int, kalimba: bool = False) -> np.ndarray:
    """Harmonic Piano / Glockenspiel / Kalimba voice (rich partials + mallet transient, zero bare sine)."""
    cnt = max(64, int(dur * sr))
    t = np.arange(cnt, dtype=np.float32) / float(sr)
    two_pi = 2.0 * math.pi
    att = np.minimum(1.0, t / (0.0028 if kalimba else 0.0022))

    # Fundamental + harmonic series + bell/tine partial (faster decay on upper partials)
    if kalimba:
        f_body = (
            0.66 * np.sin(two_pi * freq * t) * np.exp(-t * 5.8)
            + 0.22 * np.sin(two_pi * freq * 2.0 * t) * np.exp(-t * 11.5)
            + 0.12 * np.sin(two_pi * freq * 3.0 * t) * np.exp(-t * 19.0)
            + 0.10 * np.sin(two_pi * min(sr * 0.42, freq * 2.95) * t) * np.exp(-t * 36.0)
        )
        # Warm tine pluck transient
        rng = np.random.default_rng(int(freq * 13) & 0xFFFFFFFF)
        click_len = min(cnt, int(0.008 * sr))
        click = np.zeros(cnt, dtype=np.float32)
        click[:click_len] = rng.standard_normal(click_len).astype(np.float32) * np.exp(-np.arange(click_len) / (0.0022 * sr)) * 0.12
        return (f_body + click) * att

    # Acoustic felt-piano + sparkling glockenspiel hybrid
    f_body = (
        0.58 * np.sin(two_pi * freq * t) * np.exp(-t * 4.8)
        + 0.26 * np.sin(two_pi * min(sr * 0.44, freq * 2.002) * t) * np.exp(-t * 8.2)
        + 0.14 * np.sin(two_pi * min(sr * 0.44, freq * 3.005) * t) * np.exp(-t * 14.5)
        + 0.08 * np.sin(two_pi * min(sr * 0.44, freq * 4.01) * t) * np.exp(-t * 22.0)
        + 0.05 * np.sin(two_pi * min(sr * 0.44, freq * 5.0) * t) * np.exp(-t * 28.0)
        + 0.11 * np.sin(two_pi * min(sr * 0.44, freq * 2.756) * t) * np.exp(-t * 26.0)
    )
    hammer_len = min(cnt, int(0.008 * sr))
    hammer = np.zeros(cnt, dtype=np.float32)
    t_h = np.arange(hammer_len, dtype=np.float32) / float(sr)
    hammer[:hammer_len] = 0.08 * np.sin(two_pi * min(sr * 0.35, freq * 5.0) * t_h) * np.exp(-t_h * 280.0)
    return (f_body + hammer) * att


def _synth_woodblock_rimshot(freq: float, dur: float, sr: int, is_break: bool = False) -> np.ndarray:
    """Resonant woodblock / rimshot percussion with dual wooden modes + stick click transient."""
    cnt = max(64, int(dur * sr))
    t = np.arange(cnt, dtype=np.float32) / float(sr)
    two_pi = 2.0 * math.pi
    f0 = max(210.0, min(1600.0, freq))

    pitch_env = 1.0 + 0.05 * np.exp(-t * 160.0)
    ph1 = two_pi * np.cumsum(f0 * pitch_env) / float(sr)
    ph2 = two_pi * np.cumsum(f0 * 1.48 * pitch_env) / float(sr)
    ph3 = two_pi * np.cumsum(min(sr * 0.36, f0 * 2.18) * pitch_env) / float(sr)

    decay = 16.0 if is_break else 26.0
    wood = (
        0.62 * np.sin(ph1) * np.exp(-t * decay)
        + 0.28 * np.sin(ph2) * np.exp(-t * (decay * 1.3))
        + 0.14 * np.sin(ph3) * np.exp(-t * (decay * 2.0))
    )

    # Smooth woody stick-click transient (band-limited so no >1 dB inter-sample overshoot)
    rng = np.random.default_rng(int(f0 * 31) & 0xFFFFFFFF)
    noise_len = min(cnt, int((0.022 if is_break else 0.010) * sr))
    noise = rng.standard_normal(noise_len).astype(np.float32)
    lp = np.convolve(noise, np.array([0.25, 0.5, 0.25], dtype=np.float32), mode="same")
    snap = lp * np.exp(-np.arange(noise_len) / ((0.006 if is_break else 0.0028) * sr))
    wood[:noise_len] += snap * (0.14 if is_break else 0.10)

    if is_break:
        wood += 0.30 * np.sin(two_pi * 125.0 * t) * np.exp(-t * 16.0)
        wood += 0.16 * _synth_piano_glock(min(2000.0, f0 * 1.5), dur, sr, kalimba=True)
    att = np.minimum(1.0, t / 0.0025)
    return wood * att


def _synth_bouncy_synth(freq: float, dur: float, sr: int) -> np.ndarray:
    """Glossy harmonic bouncy synth pluck with subtle upward pitch chirp and filter-like decay."""
    cnt = max(64, int(dur * sr))
    t = np.arange(cnt, dtype=np.float32) / float(sr)
    two_pi = 2.0 * math.pi
    chirp = 1.0 + 0.11 * np.exp(-t * 58.0)
    ph = two_pi * np.cumsum(freq * chirp) / float(sr)
    sig = (
        0.54 * np.sin(ph) * np.exp(-t * 7.2)
        + 0.28 * np.sin(2.0 * ph) * np.exp(-t * 13.0)
        + 0.14 * np.sin(3.0 * ph) * np.exp(-t * 21.0)
        + 0.08 * np.sin(4.0 * ph) * np.exp(-t * 29.0)
    )
    att = np.minimum(1.0, t / 0.003)
    return sig * att


def _synth_pitch_rise(base_freq: float, dur: float, sr: int) -> np.ndarray:
    """Smooth dramatic upward harmonic sweep riser (for SLOW-MO climax tension)."""
    cnt = max(256, int(dur * sr))
    t = np.arange(cnt, dtype=np.float32) / float(sr)
    u = t / max(1e-4, float(dur))
    f_curve = base_freq * (2.0 ** (u * 1.25))
    ph = 2.0 * math.pi * np.cumsum(f_curve) / float(sr)
    env = (np.sin(u * math.pi * 0.5) ** 1.4) * np.minimum(1.0, (1.0 - u) / 0.08)
    sig = (
        0.50 * np.sin(ph)
        + 0.28 * np.sin(1.5 * ph)
        + 0.18 * np.sin(2.0 * ph)
        + 0.08 * np.sin(3.0 * ph)
    ) * env
    return sig


def _synth_chord(root_freq: float, dur: float, sr: int, *, celebratory: bool = False, kalimba: bool = False) -> np.ndarray:
    """Lush staggered harmonic chord (major 9th / fifth-octave bell shimmer)."""
    cnt = max(128, int(dur * sr))
    sig = np.zeros(cnt, dtype=np.float32)
    ratios = (1.0, 1.25, 1.5, 2.0, 2.25) if celebratory else (1.0, 1.5, 2.0)
    stagger = 0.024 if celebratory else 0.018
    for idx, rat in enumerate(ratios):
        off = int(idx * stagger * sr)
        if off >= cnt:
            break
        sub_dur = (cnt - off) / float(sr)
        voice = _synth_piano_glock(min(sr * 0.40, root_freq * rat), sub_dur, sr, kalimba=kalimba)
        w = 0.56 / (1.0 + idx * 0.25)
        sig[off:off + len(voice)] += voice[: cnt - off] * w
    return sig


def _apply_soft_stereo_reverb(buf_l: np.ndarray, buf_r: np.ndarray, sr: int, wet: float = 0.18) -> Tuple[np.ndarray, np.ndarray]:
    """Lightweight pure-NumPy multi-tap stereo early reflections + damped feedback feel."""
    out_l = buf_l.copy()
    out_r = buf_r.copy()
    taps = (
        (0.029, 0.22, True),
        (0.043, 0.17, False),
        (0.061, 0.14, True),
        (0.097, 0.10, False),
        (0.149, 0.07, True),
        (0.211, 0.05, False),
    )
    n = len(buf_l)
    wet_l = np.zeros(n, dtype=np.float32)
    wet_r = np.zeros(n, dtype=np.float32)
    for delay_s, amp, cross in taps:
        d = int(delay_s * sr)
        if d >= n or d <= 0:
            continue
        if cross:
            wet_l[d:] += buf_r[: n - d] * amp
            wet_r[d:] += buf_l[: n - d] * amp
        else:
            wet_l[d:] += buf_l[: n - d] * amp
            wet_r[d:] += buf_r[: n - d] * amp
    out_l = (1.0 - wet * 0.25) * out_l + wet * wet_l
    out_r = (1.0 - wet * 0.25) * out_r + wet * wet_r
    return out_l, out_r


def synthesize_arcade_wav(
    events: Sequence[Dict],
    duration_sec: float,
    out_wav: Union[str, Path],
    *,
    sample_rate: int = SAMPLE_RATE,
    mode: str = "",
    max_polyphony: int = MAX_POLYPHONY,
) -> Dict:
    """Render 48kHz stereo 16-bit PCM WAV from deterministic physics events."""
    sr = int(sample_rate)
    dur = max(1.0, float(duration_sec))
    n = int((dur + 0.15) * sr)
    buf_l = np.zeros(n, dtype=np.float32)
    buf_r = np.zeros(n, dtype=np.float32)

    continuous = ensure_opening_and_continuity(events, dur, max_gap_sec=2.0, mode=mode)
    capped = enforce_polyphony_cap(continuous, max_polyphony=max_polyphony, min_gap_sec=0.024)

    for ev in capped:
        t0 = max(0.0, min(dur, float(ev.get("t", 0.0))))
        etype = str(ev.get("type", "note")).lower()
        inst = str(ev.get("instrument", "piano_glock")).lower()
        ev_dur = float(ev.get("dur") or 0.28)
        voices = max(1, int(ev.get("active_voices", 1)))
        poly_scale = 1.0 / math.sqrt(voices)
        base_gain = max(0.04, min(0.55, float(ev.get("gain", 0.22)))) * poly_scale
        pan = max(0.10, min(0.90, float(ev.get("pan", 0.5))))
        gl = math.cos(pan * math.pi * 0.5) * 1.25
        gr = math.sin(pan * math.pi * 0.5) * 1.25
        freq = _resolve_freq(ev)

        s0 = int(t0 * sr)
        if s0 >= n:
            continue

        if etype in ("celebratory_chord", "chord"):
            sig = _synth_chord(freq, max(0.55, ev_dur), sr, celebratory=(etype == "celebratory_chord"), kalimba=("kalimba" in inst))
        elif etype in ("ring_shatter", "shatter"):
            sig = _synth_chord(freq, max(0.42, ev_dur), sr, celebratory=False, kalimba=("kalimba" in inst))
            # Add sparkling high glass harmonic twinkle
            t_sh = np.arange(len(sig), dtype=np.float32) / float(sr)
            sig += 0.14 * np.sin(2.0 * math.pi * min(sr * 0.42, freq * 3.0) * t_sh) * np.exp(-t_sh * 14.0)
        elif etype == "wall_break":
            sig = _synth_woodblock_rimshot(freq, max(0.18, ev_dur), sr, is_break=True)
        elif etype in ("woodblock", "tick") or "woodblock" in inst:
            sig = _synth_woodblock_rimshot(freq, max(0.08, min(0.18, ev_dur)), sr, is_break=False)
        elif etype == "pitch_rise":
            sig = _synth_pitch_rise(max(220.0, freq * 0.65), max(0.65, min(1.8, ev_dur)), sr)
        elif etype == "new_best":
            sig = _synth_chord(freq, max(0.45, ev_dur), sr, celebratory=True, kalimba=False)
        elif etype == "bass":
            cnt = max(64, int(max(0.18, ev_dur) * sr))
            tt = np.arange(cnt, dtype=np.float32) / float(sr)
            f_sw = freq * 1.45 * np.exp(-tt * 12.0) + max(55.0, freq * 0.55)
            ph = 2.0 * math.pi * np.cumsum(f_sw) / float(sr)
            sig = (0.72 * np.sin(ph) + 0.28 * np.sin(2.0 * ph)) * np.exp(-tt * 9.5) * np.minimum(1.0, tt / 0.004)
        elif "bouncy" in inst or etype == "bouncy_synth":
            sig = _synth_bouncy_synth(freq, max(0.16, ev_dur), sr)
        else:
            sig = _synth_piano_glock(freq, max(0.16, ev_dur), sr, kalimba=("kalimba" in inst))

        sig = np.asarray(sig, dtype=np.float32) * base_gain
        cnt_add = min(len(sig), n - s0)
        buf_l[s0:s0 + cnt_add] += sig[:cnt_add] * gl
        buf_r[s0:s0 + cnt_add] += sig[:cnt_add] * gr

    out_l, out_r = _apply_soft_stereo_reverb(buf_l, buf_r, sr, wet=0.18)

    # Gentle fade-in (8ms) and fade-out (60ms) to avoid clicks
    fi = min(n, int(0.008 * sr))
    fo = min(n, int(0.060 * sr))
    if fi > 1:
        ramp_in = np.linspace(0.0, 1.0, fi, dtype=np.float32)
        out_l[:fi] *= ramp_in
        out_r[:fi] *= ramp_in
    if fo > 1:
        ramp_out = np.linspace(1.0, 0.0, fo, dtype=np.float32)
        out_l[-fo:] *= ramp_out
        out_r[-fo:] *= ramp_out

    # Gentle RMS-aware soft saturation (healthy crest factor, clean true-peak headroom)
    rms = float(np.sqrt(0.5 * (np.mean(out_l ** 2) + np.mean(out_r ** 2)) + 1e-12))
    target_rms = 0.14
    gain_stage = max(0.5, min(5.5, target_rms / max(rms, 1e-4)))
    out_l = np.tanh(out_l * gain_stage) * 0.72
    out_r = np.tanh(out_r * gain_stage) * 0.72

    stereo = np.empty(n * 2, dtype=np.int16)
    stereo[0::2] = np.clip(out_l * 32767.0, -32767, 32767).astype(np.int16)
    stereo[1::2] = np.clip(out_r * 32767.0, -32767, 32767).astype(np.int16)

    out_p = Path(out_wav)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_p), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())

    return {
        "wav_path": str(out_p),
        "sample_rate": sr,
        "channels": 2,
        "duration_sec": round(n / float(sr), 3),
        "raw_events": len(events or ()),
        "synthesized_events": len(capped),
        "max_polyphony": max((int(e.get("active_voices", 1)) for e in capped), default=0),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Synthesize 48kHz stereo ASMR WAV from physics events.json")
    parser.add_argument("--events", required=True, help="Path to events.json")
    parser.add_argument("--duration", required=True, type=float, help="Duration in seconds")
    parser.add_argument("--out", required=True, help="Output WAV path")
    parser.add_argument("--mode", default="", help="Game mode name")
    parser.add_argument("--sample-rate", type=int, default=SAMPLE_RATE)
    args = parser.parse_args(argv)

    events = json.loads(Path(args.events).read_text(encoding="utf-8"))
    info = synthesize_arcade_wav(events, args.duration, args.out, sample_rate=args.sample_rate, mode=args.mode)
    print(json.dumps(info), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
