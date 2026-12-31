#!/usr/bin/env python3
"""
Mode 12 Chapter Audio & TTS Mixer (100% Free Stack).

- Synthesizes Thai narrator & character voices per shot via Edge-TTS (`th-TH-NiwatNeural`, `th-TH-PremwadeeNeural`).
- Falls back gracefully to clean cadence timing WAV if offline/network-restricted.
- Synthesizes tactile Foley SFX (`paper_slam`, `clock_tick`, `pen_write`, `school_bell`, `tag_slide`, `heartbeat`).
- Mixes voice-first audio with sidechain-ducked local BGM from `assets/bgm/` (zero synthetic ghost drones).
- Produces exact shot + 1-line subtitle timeline timings for frame-exact 24fps Playwright rendering.
"""

from __future__ import annotations

import asyncio
import math
import subprocess
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

try:
    from scipy import signal
except ImportError:
    signal = None  # type: ignore[assignment]

from . import REPO_ROOT
from .story_writer import sanitize_thai_narration, split_thai_subtitle_lines

SAMPLE_RATE = 44100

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


def synthesize_sfx(cue: str, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Generate subtle, crisp procedural Foley SFX (paper slam, clock tick, pen write, chime, tag slide, heartbeat)."""
    rng = np.random.default_rng(abs(hash(cue)) % (2**31))

    if cue == "paper_slam":
        # Crisp paper slap + wooden desk thud
        dur = 0.42
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        thud = np.sin(2 * math.pi * (92.0 * np.exp(-12.0 * t) + 48.0) * t) * np.exp(-18.0 * t) * 0.55
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        b, a = signal.butter(2, [900 / (sr / 2), 4800 / (sr / 2)], btype="band")
        slap = signal.lfilter(b, a, noise) * np.exp(-24.0 * t) * 0.42
        return _apply_edge_fades((thud + slap).astype(np.float32), 3.0, 40.0, sr)

    if cue == "clock_tick":
        # 3 subtle mechanical analog clock ticks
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
        # Soft graphite/marker strokes on paper
        dur = 0.85
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        b, a = signal.butter(2, [1400 / (sr / 2), 5200 / (sr / 2)], btype="band")
        env = np.maximum(0.0, np.sin(2 * math.pi * 3.8 * t)) ** 1.5 * np.exp(-1.2 * t)
        scribble = signal.lfilter(b, a, noise) * env * 0.16
        return _apply_edge_fades(scribble.astype(np.float32), 15.0, 60.0, sr)

    if cue == "school_bell":
        # Warm nostalgic Thai school chime (two-tone Westminster-like bell)
        dur = 1.6
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        n1 = (np.sin(2 * math.pi * 659.25 * t) + 0.35 * np.sin(2 * math.pi * 1318.5 * t)) * np.exp(-2.8 * t)
        shift = int(0.45 * sr)
        n2 = np.zeros_like(t)
        t2 = t[: len(t) - shift]
        n2[shift:] = (np.sin(2 * math.pi * 523.25 * t2) + 0.35 * np.sin(2 * math.pi * 1046.5 * t2)) * np.exp(-2.4 * t2)
        return _apply_edge_fades(((n1 + n2) * 0.14).astype(np.float32), 8.0, 120.0, sr)

    if cue == "tag_slide":
        # Soft kraft-paper whoosh as hanging card slides in
        dur = 0.45
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        b, a = signal.butter(2, [450 / (sr / 2), 2400 / (sr / 2)], btype="band")
        env = np.maximum(0.0, np.sin(math.pi * np.clip(t / dur, 0.0, 1.0))) ** 1.4
        return _apply_edge_fades((signal.lfilter(b, a, noise) * env * 0.22).astype(np.float32), 10.0, 40.0, sr)

    if cue == "heartbeat":
        # Subtle dramatic double low-frequency thump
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
) -> Tuple[np.ndarray, float, str]:
    """Synthesize a single shot's Thai voice audio and return (samples, duration_sec, engine_used)."""
    clean = sanitize_thai_narration(text)
    tmp_mp3 = out_wav.with_suffix(".edge.mp3")
    engine = "edge_tts"

    try:
        asyncio.run(_edge_tts_save(clean, tmp_mp3, speaker))
        if tmp_mp3.exists() and tmp_mp3.stat().st_size > 1200:
            raw = _read_audio_mono_float(tmp_mp3, sr=SAMPLE_RATE)
            trimmed = _trim_silence_safe(raw, sr=SAMPLE_RATE)
            # Peak normalize voice gently to -3 dBFS (~0.71)
            peak = float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0
            if peak > 1e-4:
                trimmed = trimmed * (0.72 / peak)
            _write_wav_mono(out_wav, trimmed, sr=SAMPLE_RATE)
            tmp_mp3.unlink(missing_ok=True)
            return trimmed, len(trimmed) / SAMPLE_RATE, engine
    except Exception:
        tmp_mp3.unlink(missing_ok=True)
        if not allow_offline_fallback:
            raise

    # Offline fallback (only if Edge-TTS unreachable): deterministic Thai speech cadence duration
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


def mix_chapter_audio(
    chapter: Dict[str, Any],
    work_dir: Path,
    allow_offline_fallback: bool = True,
) -> Dict[str, Any]:
    """
    Synthesize all shots in a chapter, mix voice-first track + sidechain-ducked local BGM + Foley SFX,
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

    for shot in chapter["shots"]:
        shot_id = shot["shot_id"]
        wav_path = ch_dir / f"{shot_id}.wav"
        samples, v_dur, eng = synthesize_shot_voice(
            shot["narration"],
            speaker=shot.get("speaker", "pete"),
            out_wav=wav_path,
            allow_offline_fallback=allow_offline_fallback,
        )
        engines_used.add(eng)

        shot_start = max(0.0, cursor - 0.18) if not timed_shots else cursor - 0.12
        voice_start = cursor
        voice_end = cursor + v_dur
        shot_end = voice_end + between_shot_pause_sec

        # Give special templates like eyelid_wakeup / paper_slam_montage comfortable breathing room
        min_tpl_dur = 4.6 if shot.get("template") in ("eyelid_wakeup", "paper_slam_montage", "group_classroom_pan") else 3.6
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

    # Smooth sidechain ducking envelope (voice active -> BGM ducked to 0.10, pauses -> 0.24)
    smooth_win = max(1, int(SAMPLE_RATE * 0.35))
    kernel = np.ones(smooth_win, dtype=np.float32) / float(smooth_win)
    env_voice = np.convolve(voice_activity, kernel, mode="same")
    bgm_gain_env = 0.22 - 0.13 * np.clip(env_voice, 0.0, 1.0)

    bgm_bus = np.zeros(total_samples, dtype=np.float32)
    bgm_path = resolve_bgm_path(chapter.get("bgm", "warm_nostalgic"))
    if bgm_path is not None:
        try:
            bgm_raw = _read_audio_mono_float(bgm_path, sr=SAMPLE_RATE)
            if len(bgm_raw) > SAMPLE_RATE:
                # Loop seamlessly across chapter duration
                reps = math.ceil(total_samples / len(bgm_raw))
                bgm_tiled = np.tile(bgm_raw, reps)[:total_samples]
                # Normalize BGM RMS safely before applying ducking gain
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
        "bgm": chapter.get("bgm", "warm_nostalgic"),
        "bgm_file": str(bgm_path) if bgm_path else "",
        "tts_engines": sorted(engines_used),
        "audio_wav": str(chapter_wav),
        "duration_sec": round(total_dur, 3),
        "shots": timed_shots,
    }
