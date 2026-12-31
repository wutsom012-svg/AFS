#!/usr/bin/env python3
"""
Mode 12 Chapter Audio & TTS Mixer (100% Free Stack — Gemini TTS Primary + Edge-TTS Fallback).

- Primary Voice: Gemini TTS (`gemini-2.5-flash-preview-tts`) using `GEMINI_API_KEYS`
  with automatic key rotation on HTTP 429/quota errors, expressive `@lhoplay`-style
  Thai storytelling direction, distinct character voices, and 48kHz PCM/WAV conversion.
- Last-Resort Fallback: Edge-TTS (`th-TH-NiwatNeural`, `th-TH-PremwadeeNeural`) ONLY if
  all Gemini keys fail or are unset.
- Synthesizes tactile Foley SFX (`paper_slam`, `clock_tick`, `pen_write`, `school_bell`, `tag_slide`, `heartbeat`).
- Mixes voice-first 48kHz audio with sidechain-ducked local BGM from `assets/bgm/drama/` (fallback `assets/bgm/dharma/`).
- Produces exact shot + 1-line subtitle timeline timings for frame-exact 24fps Playwright rendering.
"""

from __future__ import annotations

import asyncio
import base64
import io
import math
import os
import re
import subprocess
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

try:
    from scipy import signal
except ImportError:
    signal = None  # type: ignore[assignment]

from . import REPO_ROOT
from .story_writer import sanitize_thai_narration, split_thai_subtitle_lines

SAMPLE_RATE = 48000
GEMINI_TTS_MODEL = "gemini-2.5-flash-preview-tts"
GEMINI_TTS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"

# Distinct expressive Gemini TTS prebuilt voices per Mode 12 character
GEMINI_VOICE_CAST: Dict[str, Dict[str, str]] = {
    "pete": {
        "voice": "Puck",
        "persona": "relatable young Thai high-school male protagonist narrating like @lhoplay",
    },
    "narrator": {
        "voice": "Puck",
        "persona": "warm expressive Thai YouTube storyteller like @lhoplay with engaging cadence",
    },
    "ton": {
        "voice": "Fenrir",
        "persona": "lively playful Thai teenage male best friend with upbeat humorous inflection",
    },
    "kru_somchai": {
        "voice": "Charon",
        "persona": "steady warm authoritative Thai male teacher with clear grounded delivery",
    },
    "may": {
        "voice": "Aoede",
        "persona": "bright expressive young Thai female classmate with clear heartfelt tone",
    },
    "mom": {
        "voice": "Kore",
        "persona": "warm gentle caring Thai mother with soft reassuring emotional delivery",
    },
}

# Last-resort Edge-TTS fallback voices (used ONLY if all GEMINI_API_KEYS fail)
VOICE_CAST: Dict[str, Dict[str, str]] = {
    "pete": {"voice": "th-TH-NiwatNeural", "rate": "+4%", "pitch": "+0Hz"},
    "narrator": {"voice": "th-TH-NiwatNeural", "rate": "+4%", "pitch": "+0Hz"},
    "may": {"voice": "th-TH-PremwadeeNeural", "rate": "+4%", "pitch": "+2Hz"},
    "ton": {"voice": "th-TH-NiwatNeural", "rate": "+8%", "pitch": "+5Hz"},
    "kru_somchai": {"voice": "th-TH-NiwatNeural", "rate": "-2%", "pitch": "-7Hz"},
    "mom": {"voice": "th-TH-PremwadeeNeural", "rate": "-3%", "pitch": "-3Hz"},
}

BGM_MOOD_POOL: Dict[str, List[str]] = {
    "warm_nostalgic": [
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3",
        "assets/bgm/dharma/bgm_dharma_01_River_Meditation.mp3",
    ],
    "emotional_piano": [
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
        "assets/bgm/dharma/bgm_dharma_02_Infinite_Peace.mp3",
    ],
    "study_focus": [
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/dharma/bgm_dharma_02_Infinite_Peace.mp3",
        "assets/bgm/dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3",
    ],
    "tense_clock": [
        "assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
        "assets/bgm/anime/bgm_anime_03_Beginning_of_Conflict.mp3",
    ],
    "triumph": [
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/anime/bgm_anime_01_Strength_of_the_Titans.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
    ],
}

# Key rotation & per-key 429 cooldown tracker
_KEY_COOLDOWN_UNTIL: Dict[str, float] = {}
_KEY_RR_INDEX: int = 0


def get_gemini_api_keys(env: Optional[Dict[str, str]] = None) -> List[str]:
    """Parse deduplicated free Gemini API keys from GEMINI_API_KEYS / GEMINI_API_KEY."""
    src = os.environ if env is None else env
    raw_chunks = [
        str(src.get("GEMINI_API_KEYS") or ""),
        str(src.get("GEMINI_API_KEY") or ""),
    ]
    seen = set()
    keys: List[str] = []
    for chunk in raw_chunks:
        for tok in re.split(r"[\s,;]+", chunk.strip()):
            k = tok.strip()
            if k and k not in seen:
                seen.add(k)
                keys.append(k)
    return keys


def build_gemini_tts_prompt(
    clean_text: str,
    speaker: str = "pete",
    mood: str = "warm_nostalgic",
    emotion: str = "neutral",
    template: str = "",
) -> str:
    """
    Build expressive Thai storytelling style direction for `gemini-2.5-flash-preview-tts`
    so narration feels natural, emotional, and paced like @lhoplay.
    """
    cfg = GEMINI_VOICE_CAST.get(speaker, GEMINI_VOICE_CAST["pete"])
    persona = cfg["persona"]

    emo_low = str(emotion or "neutral").strip().lower()
    mood_low = str(mood or "warm_nostalgic").strip().lower()
    tpl_low = str(template or "").strip().lower()

    if emo_low in ("shock", "worried", "tired") or mood_low == "tense_clock":
        tone = "tense, breathless, gripping dramatic inflection with subtle suspenseful pauses"
    elif emo_low in ("happy", "laugh", "proud") or mood_low == "triumph":
        tone = "warm, excited, relieved and uplifting inflection with lively rhythm"
    elif emo_low in ("determined", "serious", "stern") or tpl_low == "paper_slam_montage":
        tone = "focused, firm, heartfelt conviction with crisp emphasis on key moments"
    elif emo_low == "smirk":
        tone = "confident, lightly teasing conversational tone with playful timing"
    elif tpl_low == "spotlight_monologue" or mood_low == "emotional_piano":
        tone = "intimate, emotionally moving reflective storytelling with natural breathing pauses"
    else:
        tone = "warm, natural conversational Thai storytelling with expressive inflection and gentle breathing pauses"

    return f"Speak in Thai as a {persona}, using {tone}:\n{clean_text}"


def _decode_gemini_audio_bytes(raw_bytes: bytes, mime_type: str, target_sr: int = SAMPLE_RATE) -> np.ndarray:
    """Decode Gemini TTS inline audio (L16 PCM or WAV/MP3/OGG) cleanly to target_sr mono float32."""
    mime_low = str(mime_type or "audio/L16;rate=24000").lower()
    if raw_bytes[:4] == b"RIFF" or "wav" in mime_low:
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            in_sr = wf.getframerate()
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        else:
            arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if n_ch > 1:
            arr = arr.reshape(-1, n_ch).mean(axis=1)
        return _resample_mono_float(arr, in_sr, target_sr)

    if "l16" in mime_low or "pcm" in mime_low or not any(ext in mime_low for ext in ("mpeg", "mp3", "ogg", "opus", "aac", "mp4")):
        m = re.search(r"rate=(\d+)", mime_low)
        in_sr = int(m.group(1)) if m else 24000
        # Ensure even byte length for int16
        even_len = len(raw_bytes) - (len(raw_bytes) % 2)
        arr = np.frombuffer(raw_bytes[:even_len], dtype="<i2").astype(np.float32) / 32768.0
        return _resample_mono_float(arr, in_sr, target_sr)

    # Encoded container (mp3/ogg/etc.) -> decode directly via ffmpeg to target_sr f32le
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            "pipe:0",
            "-ac",
            "1",
            "-ar",
            str(target_sr),
            "-f",
            "f32le",
            "pipe:1",
        ],
        input=raw_bytes,
        capture_output=True,
        check=True,
    )
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def _resample_mono_float(arr: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """High-quality resample from src_sr (e.g. 24kHz) to dst_sr (48kHz) mono float32."""
    if len(arr) == 0 or src_sr == dst_sr:
        return arr.astype(np.float32, copy=False)
    if signal is not None:
        g = math.gcd(int(src_sr), int(dst_sr))
        up = int(dst_sr) // g
        down = int(src_sr) // g
        return signal.resample_poly(arr.astype(np.float32), up, down).astype(np.float32)
    # Clean linear interpolation fallback if scipy is absent
    out_len = max(1, int(round(len(arr) * (float(dst_sr) / float(src_sr)))))
    x_old = np.linspace(0.0, 1.0, len(arr), dtype=np.float64)
    x_new = np.linspace(0.0, 1.0, out_len, dtype=np.float64)
    return np.interp(x_new, x_old, arr.astype(np.float64)).astype(np.float32)


def _synthesize_gemini_tts_shot(
    clean_text: str,
    speaker: str,
    *,
    mood: str = "warm_nostalgic",
    emotion: str = "neutral",
    template: str = "",
    keys: Optional[List[str]] = None,
    timeout: int = 40,
) -> Optional[Tuple[np.ndarray, str]]:
    """
    Call Gemini TTS (`gemini-2.5-flash-preview-tts`) with key rotation on 429/quota errors.
    Returns (48kHz mono float32 array, engine_label) on success, or None if all keys fail.
    """
    global _KEY_RR_INDEX
    if requests is None:
        return None
    pool = list(keys) if keys is not None else get_gemini_api_keys()
    if not pool:
        return None

    cfg = GEMINI_VOICE_CAST.get(speaker, GEMINI_VOICE_CAST["pete"])
    voice_name = cfg["voice"]
    styled_prompt = build_gemini_tts_prompt(
        clean_text, speaker=speaker, mood=mood, emotion=emotion, template=template
    )

    now_t = time.time()
    n_pool = len(pool)
    rotated = [pool[(_KEY_RR_INDEX + i) % n_pool] for i in range(n_pool)]
    _KEY_RR_INDEX = (_KEY_RR_INDEX + 1) % n_pool

    ready = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get(k, 0.0) <= now_t]
    cooling = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get(k, 0.0) > now_t]
    ordered = ready + cooling

    max_expected_dur = max(6.5, len(clean_text) / 4.8 + 4.5)

    for attempt_text in (styled_prompt, clean_text):
        for k_idx, key in enumerate(ordered, start=1):
            k_tag = f"...{key[-4:]}" if len(key) >= 4 else f"#{k_idx}"
            url = f"{GEMINI_TTS_ENDPOINT}/{GEMINI_TTS_MODEL}:generateContent?key={key}"
            payload = {
                "contents": [{"parts": [{"text": attempt_text}]}],
                "generationConfig": {
                    "temperature": 0.65,
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": voice_name}
                        }
                    },
                },
            }
            try:
                resp = requests.post(url, json=payload, timeout=timeout)
                if resp.status_code == 429:
                    _KEY_COOLDOWN_UNTIL[key] = time.time() + 60.0
                    print(
                        f"  ⏳ [Mode 12 Gemini TTS {k_tag}] HTTP 429 quota -> rotating key (cooldown 60s)",
                        flush=True,
                    )
                    continue
                if resp.status_code in (403, 500, 502, 503, 504):
                    print(
                        f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] HTTP {resp.status_code} -> rotating key",
                        flush=True,
                    )
                    continue
                if resp.status_code != 200:
                    continue

                data = resp.json()
                parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                for pt in parts:
                    inl = pt.get("inlineData") or pt.get("inline_data") or {}
                    b64 = inl.get("data")
                    if not b64:
                        continue
                    raw_bytes = base64.b64decode(b64)
                    if len(raw_bytes) < 2400:
                        continue
                    mime = str(inl.get("mimeType") or inl.get("mime_type") or "audio/L16;rate=24000")
                    samples = _decode_gemini_audio_bytes(raw_bytes, mime, target_sr=SAMPLE_RATE)
                    trimmed = _trim_silence_safe(samples, sr=SAMPLE_RATE)
                    dur = len(trimmed) / float(SAMPLE_RATE)
                    # Guard against style-directive echo on first styled attempt
                    if attempt_text is styled_prompt and dur > max_expected_dur:
                        print(
                            f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] duration {dur:.1f}s > guard {max_expected_dur:.1f}s -> retrying bare Thai text",
                            flush=True,
                        )
                        break
                    if dur >= 0.35:
                        print(
                            f"  🎙️ [Mode 12 Gemini TTS] {speaker} ({voice_name} | {k_tag}) -> {dur:.2f}s @ {SAMPLE_RATE}Hz",
                            flush=True,
                        )
                        return trimmed, f"gemini_tts:{GEMINI_TTS_MODEL}"
                else:
                    continue
                # If we broke out due to duration guard, jump to bare clean_text retry
                break
            except Exception as ex:
                safe_err = re.sub(r"AIza[0-9A-Za-z_-]+", "***", str(ex))[:80]
                print(f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] {safe_err}", flush=True)
                continue

    return None


def resolve_bgm_path(mood: str) -> Optional[Path]:
    cands = BGM_MOOD_POOL.get(mood, BGM_MOOD_POOL["warm_nostalgic"])
    for rel in cands:
        p = REPO_ROOT / rel
        if p.exists() and p.stat().st_size > 10_000:
            return p
    # Prefer any track in assets/bgm/drama/ first, then clean fallback to assets/bgm/dharma/
    for folder in ("drama", "dharma"):
        sub = REPO_ROOT / "assets" / "bgm" / folder
        if sub.is_dir():
            for p in sorted(sub.glob("*.mp3")):
                if p.stat().st_size > 10_000:
                    return p
    # Final fallback to any mp3 inside assets/bgm
    for p in sorted((REPO_ROOT / "assets" / "bgm").rglob("*.mp3")):
        if p.stat().st_size > 10_000:
            return p
    return None


def _write_wav_mono(path: Path, samples: np.ndarray, sr: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    safe = np.nan_to_num(samples, nan=0.0, posinf=0.98, neginf=-0.98)
    clipped = np.clip(safe, -0.98, 0.98)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _read_audio_mono_float(path: Path, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Decode any MP3/WAV/M4A cleanly to mono float32 numpy array via ffmpeg."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-f",
        "f32le",
        "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, check=True)
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def _apply_edge_fades(arr: np.ndarray, fade_in_ms: float = 20.0, fade_out_ms: float = 40.0, sr: int = SAMPLE_RATE) -> np.ndarray:
    out = arr.copy()
    n = len(out)
    if n == 0:
        return out
    fi = min(n // 2, int(sr * fade_in_ms / 1000.0))
    fo = min(n // 2, int(sr * fade_out_ms / 1000.0))
    if fi > 1:
        out[:fi] *= 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fi, dtype=np.float32)))
    if fo > 1:
        out[-fo:] *= 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, fo, dtype=np.float32)))
    return out


def _trim_silence_safe(arr: np.ndarray, sr: int = SAMPLE_RATE, thresh_db: float = -46.0, pad_ms: float = 120.0) -> np.ndarray:
    """Trim leading/trailing dead silence safely while keeping natural Thai tail breath."""
    if len(arr) < sr // 10:
        return arr
    thresh = 10.0 ** (thresh_db / 20.0)
    idx = np.flatnonzero(np.abs(arr) > thresh)
    if len(idx) == 0:
        return arr
    pad = int(sr * pad_ms / 1000.0)
    start = max(0, int(idx[0]) - int(sr * 0.04))
    end = min(len(arr), int(idx[-1]) + pad)
    return _apply_edge_fades(arr[start:end], fade_in_ms=18.0, fade_out_ms=45.0, sr=sr)


def _bandpass_noise(noise: np.ndarray, lo_hz: float, hi_hz: float, sr: int) -> np.ndarray:
    if signal is not None:
        b, a = signal.butter(2, [lo_hz / (sr / 2.0), hi_hz / (sr / 2.0)], btype="band")
        return signal.lfilter(b, a, noise).astype(np.float32)
    # Pure numpy fallback when scipy is absent in minimal CI
    diff = np.diff(noise, prepend=noise[0])
    win = max(2, int(sr / max(200.0, hi_hz)))
    ker = np.ones(win, dtype=np.float32) / float(win)
    return np.convolve(diff, ker, mode="same").astype(np.float32)


def synthesize_sfx(cue: str, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Generate subtle, crisp procedural Foley SFX (paper slam, clock tick, pen write, chime, tag slide, heartbeat)."""
    rng = np.random.default_rng(abs(hash(cue)) % (2**31))

    if cue == "paper_slam":
        dur = 0.42
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        thud = np.sin(2 * math.pi * (92.0 * np.exp(-12.0 * t) + 48.0) * t) * np.exp(-18.0 * t) * 0.55
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        slap = _bandpass_noise(noise, 900.0, 4800.0, sr) * np.exp(-24.0 * t) * 0.42
        return _apply_edge_fades((thud + slap).astype(np.float32), 3.0, 40.0, sr)

    if cue == "clock_tick":
        dur = 2.4
        out = np.zeros(int(sr * dur), dtype=np.float32)
        for sec in (0.15, 0.95, 1.75):
            idx = int(sec * sr)
            ln = int(0.035 * sr)
            t = np.linspace(0, 0.035, ln, dtype=np.float32)
            tick = (np.sin(2 * math.pi * 2400 * t) * 0.5 + np.sin(2 * math.pi * 3900 * t) * 0.35) * np.exp(-140.0 * t)
            out[idx : idx + ln] += tick * 0.24
        return out

    if cue == "pen_write":
        dur = 0.85
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        env = np.maximum(0.0, np.sin(2 * math.pi * 3.8 * t)) ** 1.5 * np.exp(-1.2 * t)
        scribble = _bandpass_noise(noise, 1400.0, 5200.0, sr) * env * 0.16
        return _apply_edge_fades(scribble.astype(np.float32), 15.0, 60.0, sr)

    if cue == "school_bell":
        dur = 1.6
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        n1 = (np.sin(2 * math.pi * 659.25 * t) + 0.35 * np.sin(2 * math.pi * 1318.5 * t)) * np.exp(-2.8 * t)
        shift = int(0.45 * sr)
        n2 = np.zeros_like(t)
        t2 = t[: len(t) - shift]
        n2[shift:] = (np.sin(2 * math.pi * 523.25 * t2) + 0.35 * np.sin(2 * math.pi * 1046.5 * t2)) * np.exp(-2.4 * t2)
        return _apply_edge_fades(((n1 + n2) * 0.14).astype(np.float32), 8.0, 120.0, sr)

    if cue == "tag_slide":
        dur = 0.45
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        env = np.maximum(0.0, np.sin(math.pi * np.clip(t / dur, 0.0, 1.0))) ** 1.4
        return _apply_edge_fades((_bandpass_noise(noise, 450.0, 2400.0, sr) * env * 0.22).astype(np.float32), 10.0, 40.0, sr)

    if cue == "heartbeat":
        dur = 1.1
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        b1 = np.sin(2 * math.pi * 58.0 * t) * np.exp(-22.0 * np.maximum(0.0, t - 0.05)) * (t >= 0.05)
        b2 = np.sin(2 * math.pi * 52.0 * t) * np.exp(-24.0 * np.maximum(0.0, t - 0.30)) * (t >= 0.30)
        return _apply_edge_fades(((b1 * 0.35 + b2 * 0.26)).astype(np.float32), 5.0, 80.0, sr)

    return np.zeros(0, dtype=np.float32)


async def _edge_tts_save(text: str, out_mp3: Path, speaker: str) -> None:
    import edge_tts

    cfg = VOICE_CAST.get(speaker, VOICE_CAST["pete"])
    comm = edge_tts.Communicate(
        text=text,
        voice=cfg["voice"],
        rate=cfg["rate"],
        pitch=cfg["pitch"],
    )
    await comm.save(str(out_mp3))


def synthesize_shot_voice(
    text: str,
    speaker: str,
    out_wav: Path,
    allow_offline_fallback: bool = True,
    *,
    mood: str = "warm_nostalgic",
    emotion: str = "neutral",
    template: str = "",
) -> Tuple[np.ndarray, float, str]:
    """
    Synthesize a single shot's Thai voice audio and return (samples_48k, duration_sec, engine_used).
    1) Primary: Gemini TTS (`gemini-2.5-flash-preview-tts`) with key rotation & expressive style direction.
    2) Last-resort fallback: Edge-TTS ONLY if all Gemini API keys fail or are unset.
    3) Offline cadence fallback ONLY if both engines are unreachable.
    """
    clean = sanitize_thai_narration(text)

    # 1) Primary: Gemini TTS (gemini-2.5-flash-preview-tts)
    gem_res = _synthesize_gemini_tts_shot(
        clean,
        speaker=speaker,
        mood=mood,
        emotion=emotion,
        template=template,
    )
    if gem_res is not None:
        trimmed, engine_lbl = gem_res
        peak = float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0
        if peak > 1e-4:
            trimmed = trimmed * (0.74 / peak)
        _write_wav_mono(out_wav, trimmed, sr=SAMPLE_RATE)
        return trimmed, len(trimmed) / float(SAMPLE_RATE), engine_lbl

    # 2) Last-resort fallback: Edge-TTS
    tmp_mp3 = out_wav.with_suffix(".edge.mp3")
    engine = "edge_tts_fallback"
    try:
        asyncio.run(_edge_tts_save(clean, tmp_mp3, speaker))
        if tmp_mp3.exists() and tmp_mp3.stat().st_size > 1200:
            raw = _read_audio_mono_float(tmp_mp3, sr=SAMPLE_RATE)
            trimmed = _trim_silence_safe(raw, sr=SAMPLE_RATE)
            peak = float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0
            if peak > 1e-4:
                trimmed = trimmed * (0.72 / peak)
            _write_wav_mono(out_wav, trimmed, sr=SAMPLE_RATE)
            tmp_mp3.unlink(missing_ok=True)
            print(f"  ⚠️ [Mode 12 TTS Fallback] Edge-TTS used for {speaker} ({len(trimmed)/SAMPLE_RATE:.2f}s)", flush=True)
            return trimmed, len(trimmed) / float(SAMPLE_RATE), engine
    except Exception:
        tmp_mp3.unlink(missing_ok=True)
        if not allow_offline_fallback:
            raise

    # 3) Offline cadence fallback (tests / airgapped)
    engine = "offline_cadence_fallback"
    est_dur = max(3.2, min(12.0, len(clean) / 13.5))
    samples = np.zeros(int(SAMPLE_RATE * est_dur), dtype=np.float32)
    _write_wav_mono(out_wav, samples, sr=SAMPLE_RATE)
    return samples, est_dur, engine


def build_subtitle_cues(text: str, start_sec: float, voice_dur_sec: float, max_chars: int = 44) -> List[Dict[str, Any]]:
    """Distribute 1-line Thai subtitle chunks proportionally by character count across the shot voice window."""
    chunks = split_thai_subtitle_lines(text, max_chars=max_chars)
    if not chunks:
        return []
    weights = [max(4, len(c)) for c in chunks]
    total_w = float(sum(weights))
    cues: List[Dict[str, Any]] = []
    cursor = start_sec
    for idx, (chunk, w) in enumerate(zip(chunks, weights)):
        seg_dur = voice_dur_sec * (w / total_w)
        end = start_sec + voice_dur_sec if idx == len(chunks) - 1 else cursor + seg_dur
        cues.append(
            {
                "text": chunk,
                "start_sec": round(cursor, 3),
                "end_sec": round(end, 3),
            }
        )
        cursor = end
    return cues


def _resolve_speaker_emotion(shot: Dict[str, Any]) -> str:
    speaker = str(shot.get("speaker") or "pete")
    for ch in shot.get("characters") or []:
        if ch.get("id") == speaker and ch.get("emotion"):
            return str(ch["emotion"])
    chars = shot.get("characters") or []
    if chars and chars[0].get("emotion"):
        return str(chars[0]["emotion"])
    return "neutral"


def mix_chapter_audio(
    chapter: Dict[str, Any],
    work_dir: Path,
    allow_offline_fallback: bool = True,
) -> Dict[str, Any]:
    """
    Synthesize all shots in a chapter, mix voice-first 48kHz track + sidechain-ducked local BGM + Foley SFX,
    and return chapter timeline metadata (audio_wav, duration_sec, timed_shots).
    """
    ch_id = int(chapter["chapter_id"])
    ch_dir = Path(work_dir) / f"ch{ch_id:02d}_audio"
    ch_dir.mkdir(parents=True, exist_ok=True)

    lead_in_sec = 0.45
    between_shot_pause_sec = 0.52
    tail_out_sec = 0.70

    voice_segments: List[Tuple[float, np.ndarray]] = []
    sfx_events: List[Tuple[float, str]] = []
    timed_shots: List[Dict[str, Any]] = []

    cursor = lead_in_sec
    engines_used = set()
    ch_bgm = str(chapter.get("bgm") or "warm_nostalgic")

    for shot in chapter["shots"]:
        shot_id = shot["shot_id"]
        wav_path = ch_dir / f"{shot_id}.wav"
        shot_mood = str(shot.get("bgm") or ch_bgm)
        shot_emotion = _resolve_speaker_emotion(shot)
        shot_tpl = str(shot.get("template") or "")
        samples, v_dur, eng = synthesize_shot_voice(
            shot["narration"],
            speaker=shot.get("speaker", "pete"),
            out_wav=wav_path,
            allow_offline_fallback=allow_offline_fallback,
            mood=shot_mood,
            emotion=shot_emotion,
            template=shot_tpl,
        )
        engines_used.add(eng)

        shot_start = max(0.0, cursor - 0.18) if not timed_shots else cursor - 0.12
        voice_start = cursor
        voice_end = cursor + v_dur
        shot_end = voice_end + between_shot_pause_sec

        # Give special templates like eyelid_wakeup / paper_slam_montage comfortable breathing room
        min_tpl_dur = 4.6 if shot_tpl in ("eyelid_wakeup", "paper_slam_montage", "group_classroom_pan") else 3.6
        if (shot_end - shot_start) < min_tpl_dur:
            shot_end = shot_start + min_tpl_dur

        voice_segments.append((voice_start, samples))
        sfx_cue = shot.get("sfx", "none")
        if sfx_cue and sfx_cue != "none":
            sfx_events.append((shot_start + 0.12, sfx_cue))

        sub_cues = build_subtitle_cues(shot["narration"], voice_start, v_dur, max_chars=44)

        timed_shot = dict(shot)
        timed_shot.update(
            {
                "start_sec": round(shot_start, 3),
                "end_sec": round(shot_end, 3),
                "voice_start_sec": round(voice_start, 3),
                "voice_end_sec": round(voice_end, 3),
                "duration_sec": round(shot_end - shot_start, 3),
                "subtitles": sub_cues,
            }
        )
        timed_shots.append(timed_shot)
        cursor = shot_end

    total_dur = max(1.0, cursor + tail_out_sec)
    total_samples = int(math.ceil(total_dur * SAMPLE_RATE))

    voice_bus = np.zeros(total_samples, dtype=np.float32)
    voice_activity = np.zeros(total_samples, dtype=np.float32)

    for v_start, seg in voice_segments:
        idx = int(round(v_start * SAMPLE_RATE))
        end_idx = min(total_samples, idx + len(seg))
        n = end_idx - idx
        if n > 0:
            voice_bus[idx:end_idx] += seg[:n]
            voice_activity[idx:end_idx] = 1.0

    # Smooth sidechain ducking envelope (voice active -> BGM ducked >= 18 dB under speech)
    smooth_win = max(1, int(SAMPLE_RATE * 0.35))
    kernel = np.ones(smooth_win, dtype=np.float32) / float(smooth_win)
    env_voice = np.convolve(voice_activity, kernel, mode="same")
    bgm_gain_env = 0.22 - 0.13 * np.clip(env_voice, 0.0, 1.0)

    bgm_bus = np.zeros(total_samples, dtype=np.float32)
    bgm_path = resolve_bgm_path(ch_bgm)
    if bgm_path is not None:
        try:
            bgm_raw = _read_audio_mono_float(bgm_path, sr=SAMPLE_RATE)
            if len(bgm_raw) > SAMPLE_RATE:
                reps = math.ceil(total_samples / len(bgm_raw))
                bgm_tiled = np.tile(bgm_raw, reps)[:total_samples]
                rms = float(np.sqrt(np.mean(bgm_tiled**2))) + 1e-6
                bgm_norm = bgm_tiled * (0.18 / rms)
                bgm_bus = _apply_edge_fades(bgm_norm * bgm_gain_env, fade_in_ms=600.0, fade_out_ms=900.0, sr=SAMPLE_RATE)
        except Exception:
            pass

    sfx_bus = np.zeros(total_samples, dtype=np.float32)
    for ev_sec, cue in sfx_events:
        sfx_arr = synthesize_sfx(cue, sr=SAMPLE_RATE)
        if len(sfx_arr) == 0:
            continue
        idx = int(round(ev_sec * SAMPLE_RATE))
        end_idx = min(total_samples, idx + len(sfx_arr))
        n = end_idx - idx
        if n > 0:
            sfx_bus[idx:end_idx] += sfx_arr[:n]

    # Voice-first master bus + gentle soft-clip limiter
    master = voice_bus * 1.0 + bgm_bus * 0.85 + sfx_bus * 0.72
    master = np.tanh(master * 1.05) / math.tanh(1.05)
    master = _apply_edge_fades(master, fade_in_ms=40.0, fade_out_ms=250.0, sr=SAMPLE_RATE)

    chapter_wav = ch_dir / f"ch{ch_id:02d}_mix.wav"
    _write_wav_mono(chapter_wav, master, sr=SAMPLE_RATE)

    return {
        "chapter_id": ch_id,
        "title": chapter["title"],
        "bgm": ch_bgm,
        "bgm_file": str(bgm_path) if bgm_path else "",
        "tts_engines": sorted(engines_used),
        "sample_rate": SAMPLE_RATE,
        "audio_wav": str(chapter_wav),
        "duration_sec": round(total_dur, 3),
        "shots": timed_shots,
    }
