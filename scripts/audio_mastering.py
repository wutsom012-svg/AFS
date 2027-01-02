#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FFmpeg audio mastering: -14 LUFS loudness normalization and BGM auto-ducking.

Preserves the repository's Zero-Drone BGM policy:
  - Only mixes real BGM files (explicit `--bgm` or local tracks in `assets/bgm/`).
  - Never synthesizes ambient drone / sine / noise audio when no BGM file is found;
    falls back cleanly to voice-only -14 LUFS normalization.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

TARGET_LUFS = -14.0
TARGET_TRUE_PEAK_DB = -1.5
TARGET_LRA = 11.0
TARGET_LUFS_MIN = -16.0
TARGET_LUFS_MAX = -14.0
MAX_TRUE_PEAK_LIMIT_DB = -1.0
MAX_OPENING_SILENCE_SEC = 0.5
OPENING_SILENCE_NOISE_DB = -45.0
OPENING_PREROLL_SEC = 0.10
DEFAULT_BGM_PRE_LUFS = -14.0

DEFAULT_BGM_VOLUME = 0.14
MODE_DEFAULT_BGM_VOLUMES: Dict[str, float] = {
    "01": 0.10,
    "02": 0.08,
    "03": 0.10,
    "04": 0.08,
    "05": 0.10,
    "06": 0.10,
    "07": 0.10,
    "09": 0.52,
    "10": 0.10,
    "92": 0.10,
}
DEFAULT_DUCK_THRESHOLD = 0.025
DEFAULT_DUCK_RATIO = 5.0
DEFAULT_DUCK_ATTACK_MS = 25.0
DEFAULT_DUCK_RELEASE_MS = 600.0
DEFAULT_FADE_IN_SEC = 2.0
DEFAULT_FADE_OUT_SEC = 2.5

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BGM_ROOT = REPO_ROOT / "assets" / "bgm"

ALLOWED_AUDIO_EXTS = frozenset({".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"})
VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".webm"})

_SILENCE_START_RE = re.compile(r"silence_start:\s*([-+]?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(
    r"silence_end:\s*([-+]?\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s*([-+]?\d+(?:\.\d+)?)"
)

_DHARMA_CATEGORY_HINTS: Tuple[str, ...] = (
    "dharma",
    "calm",
    "soft",
    "piano",
    "walk",
    "01",
    "02",
    "03",
    "04",
    "05",
    "06",
    "07",
    "10",
    "92",
    "audiobook",
)


def get_default_bgm_volume(mode_or_category: str = "") -> float:
    """Return gentle default BGM gain for a channel mode code or category."""
    raw = str(mode_or_category or "").strip()
    if not raw:
        return DEFAULT_BGM_VOLUME
    if raw.isdigit() and len(raw) == 1:
        raw = raw.zfill(2)
    if raw in MODE_DEFAULT_BGM_VOLUMES:
        return MODE_DEFAULT_BGM_VOLUMES[raw]
    low = raw.lower()
    if low == "anime" or "anime" in low:
        return MODE_DEFAULT_BGM_VOLUMES["09"]
    if any(hint in low for hint in _DHARMA_CATEGORY_HINTS):
        return 0.09
    return DEFAULT_BGM_VOLUME


def _fmt_num(val: float) -> str:
    num = float(val)
    if num.is_integer():
        return str(int(num))
    return f"{num:.2f}".rstrip("0").rstrip(".")


def _probe_duration(media_path: Path) -> float:
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if r.returncode == 0 and r.stdout.strip():
            val = float(r.stdout.strip())
            if math.isfinite(val) and val > 0:
                return val
    except Exception:
        pass
    return 0.0


def parse_opening_silence_sec(stderr_text: str, *, start_tol_sec: float = 0.05) -> float:
    """Return the duration of leading silence starting at <= `start_tol_sec`, else 0.0."""
    open_start: Optional[float] = None
    for line in str(stderr_text or "").splitlines():
        m_end = _SILENCE_END_RE.search(line)
        if m_end:
            end_t = float(m_end.group(1))
            dur = float(m_end.group(2))
            start_t = open_start if open_start is not None else max(0.0, end_t - dur)
            if start_t <= start_tol_sec:
                return round(max(0.0, dur), 3)
            return 0.0
        m_start = _SILENCE_START_RE.search(line)
        if m_start:
            st = float(m_start.group(1))
            if st <= start_tol_sec:
                open_start = st
            else:
                return 0.0
    return 0.0


def detect_opening_silence_sec(
    media_path: Union[str, Path],
    *,
    noise_db: float = OPENING_SILENCE_NOISE_DB,
    probe_sec: float = 5.0,
    timeout: int = 30,
) -> float:
    """Detect leading dead-air silence duration (seconds) using FFmpeg silencedetect."""
    mp = Path(media_path)
    if not mp.is_file():
        return 0.0
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-t",
        f"{float(probe_sec):.2f}",
        "-i",
        str(mp),
        "-vn",
        "-af",
        f"silencedetect=noise={float(noise_db):.1f}dB:d=0.05",
        "-f",
        "null",
        "-",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            return 0.0
        return parse_opening_silence_sec(r.stderr or "")
    except Exception:
        return 0.0


def trim_opening_dead_air(
    input_path: Union[str, Path],
    output_path: Union[str, Path],
    *,
    max_opening_silence_sec: float = MAX_OPENING_SILENCE_SEC,
    keep_preroll_sec: float = OPENING_PREROLL_SEC,
    noise_db: float = OPENING_SILENCE_NOISE_DB,
    opening_silence_sec: Optional[float] = None,
    timeout: int = 180,
) -> Dict[str, Any]:
    """Opening Hook Guard: trim leading dead air so opening silence stays <= `max_opening_silence_sec`."""
    import shutil

    in_p = Path(input_path)
    out_p = Path(output_path)
    if not in_p.is_file():
        raise FileNotFoundError(f"Input media not found: {in_p}")
    out_p.parent.mkdir(parents=True, exist_ok=True)

    lead_sil = (
        float(opening_silence_sec)
        if opening_silence_sec is not None
        else detect_opening_silence_sec(in_p, noise_db=noise_db, timeout=min(timeout, 30))
    )
    if lead_sil <= float(max_opening_silence_sec):
        if in_p.resolve() != out_p.resolve():
            shutil.copy2(in_p, out_p)
        return {
            "trimmed": False,
            "opening_silence_before_sec": round(lead_sil, 3),
            "cut_sec": 0.0,
            "output_path": out_p,
        }

    cut_sec = max(0.0, lead_sil - max(0.0, float(keep_preroll_sec)))
    in_place = in_p.resolve() == out_p.resolve()
    target_p = out_p.with_name(f"{out_p.stem}._trim_tmp{out_p.suffix}") if in_place else out_p
    is_video = in_p.suffix.lower() in VIDEO_EXTS or out_p.suffix.lower() in VIDEO_EXTS

    if is_video:
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{cut_sec:.3f}",
            "-i",
            str(in_p),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(target_p),
        ]
    else:
        codec_args = _audio_codec_args(out_p, audio_bitrate="192k", sample_rate=44100)
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(in_p),
            "-af",
            f"atrim=start={cut_sec:.3f},asetpts=PTS-STARTPTS",
        ] + codec_args + [str(target_p)]

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            if in_place and target_p.exists():
                target_p.unlink(missing_ok=True)
            err = (r.stderr or r.stdout or "ffmpeg trim failed").strip()[:240]
            raise RuntimeError(f"Opening dead-air trim failed (exit {r.returncode}): {err}")
        if in_place:
            os.replace(str(target_p), str(out_p))
    except Exception:
        if in_place and target_p.exists():
            target_p.unlink(missing_ok=True)
        raise

    return {
        "trimmed": True,
        "opening_silence_before_sec": round(lead_sil, 3),
        "cut_sec": round(cut_sec, 3),
        "output_path": out_p,
    }


AUDIO_KIT_BGM_DIR = REPO_ROOT / "assets" / "bgm"
AUDIO_KIT_SFX_DIR = REPO_ROOT / "assets" / "audio" / "sfx"
INLINE_SFX_TAG_RE = re.compile(r"\[sfx\s*=\s*([a-zA-Z0-9_-]+)\]", re.IGNORECASE)

AUDIO_KIT_BGM_ALIASES: Dict[str, str] = {
    "dharma": "dharma/bgm_dharma_01_River_Meditation.mp3",
    "dharma_calm": "dharma/bgm_dharma_01_River_Meditation.mp3",
    "calm": "dharma/bgm_dharma_01_River_Meditation.mp3",
    "02": "dharma/bgm_dharma_01_River_Meditation.mp3",
    "06": "dharma/bgm_dharma_01_River_Meditation.mp3",
    "10": "dharma/bgm_dharma_01_River_Meditation.mp3",
    "mystery": "anime/bgm_anime_04_Dark_Hallway.mp3",
    "mystery_history": "anime/bgm_anime_04_Dark_Hallway.mp3",
    "history": "anime/bgm_anime_04_Dark_Hallway.mp3",
    "03": "anime/bgm_anime_04_Dark_Hallway.mp3",
    "tense": "drama/bgm_drama_03_Driving_Concern.mp3",
    "tense_clock": "drama/bgm_drama_03_Driving_Concern.mp3",
    "drama_tense": "drama/bgm_drama_03_Driving_Concern.mp3",
    "study": "dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3",
    "study_focus": "dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3",
    "emotional": "drama/bgm_drama_01_Emotional_Piano.mp3",
    "emotional_piano": "drama/bgm_drama_01_Emotional_Piano.mp3",
    "drama": "drama/bgm_drama_01_Emotional_Piano.mp3",
    "12": "drama/bgm_drama_01_Emotional_Piano.mp3",
    "warm": "dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
    "warm_nostalgic": "dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
    "comedy": "comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    "comedy_light": "comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    "psych": "comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    "shadian": "comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    "05": "comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    "07": "comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    "boss": "anime/bgm_anime_01_Strength_of_the_Titans.mp3",
    "boss_theme": "anime/bgm_anime_01_Strength_of_the_Titans.mp3",
    "anime": "anime/bgm_anime_01_Strength_of_the_Titans.mp3",
    "09": "anime/bgm_anime_01_Strength_of_the_Titans.mp3",
}


def resolve_audio_kit_bgm(mood_or_mode: str = "dharma_calm") -> Optional[Path]:
    """Resolve a CC0 BGM track from canonical `assets/bgm/` by mood or mode code."""
    raw = str(mood_or_mode or "").strip().lower()
    if raw.endswith(".mp3"):
        raw = raw[:-4]
    key = re.sub(r"[^a-z0-9_]+", "_", raw).strip("_")
    if key.isdigit() and len(key) == 1:
        key = key.zfill(2)
    mapped = AUDIO_KIT_BGM_ALIASES.get(key)
    if mapped:
        p = AUDIO_KIT_BGM_DIR / mapped
        if p.is_file() and p.stat().st_size > 4096:
            return p
    direct = AUDIO_KIT_BGM_DIR / f"{key}.mp3"
    if key and direct.is_file() and direct.stat().st_size > 4096:
        return direct
    return None


def resolve_audio_kit_sfx(sfx_id: str) -> Optional[Path]:
    """Resolve a CC0 multi-harmonic SFX stinger from `assets/audio/sfx/`."""
    clean = re.sub(r"[^a-z0-9_]+", "_", str(sfx_id or "").strip().lower()).strip("_")
    if not clean or clean == "none":
        return None
    for ext in (".wav", ".mp3"):
        cand = AUDIO_KIT_SFX_DIR / f"{clean}{ext}"
        if cand.is_file() and cand.stat().st_size > 1000:
            return cand
    return None


def extract_inline_sfx_tags(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Strip inline `[sfx=<sfx_id>]` triggers from spoken/subtitle text and return
    `(clean_text, [{"sfx": sfx_id, "position_ratio": 0.0..1.0}, ...])`.
    """
    raw = str(text or "")
    if "[sfx" not in raw.lower():
        return raw.strip(), []
    events: List[Dict[str, Any]] = []
    out_parts: List[str] = []
    last = 0
    for m in INLINE_SFX_TAG_RE.finditer(raw):
        out_parts.append(raw[last : m.start()])
        before_len = len(re.sub(r"\s+", "", "".join(out_parts)))
        sfx_id = re.sub(r"[^a-z0-9_]+", "_", m.group(1).strip().lower()).strip("_")
        if sfx_id and sfx_id != "none":
            events.append({"sfx": sfx_id, "_char_pos": before_len})
        last = m.end()
    out_parts.append(raw[last:])
    clean = re.sub(r"\s{2,}", " ", "".join(out_parts)).strip()
    total_chars = max(1, len(re.sub(r"\s+", "", clean)))
    for ev in events:
        pos = int(ev.pop("_char_pos", 0))
        ev["position_ratio"] = round(max(0.0, min(1.0, pos / float(total_chars))), 3)
    return clean, events


def mix_sfx_events_into_wav(
    master_wav: Union[str, Path],
    sfx_events: Sequence[Tuple[float, str]],
    *,
    sfx_gain_db: float = -7.5,
) -> int:
    """Overlay crisp SFX stingers (-6 dB to -9 dB relative to voice) onto a stereo/mono PCM WAV in-place."""
    import wave as _wave
    import numpy as _np

    mp = Path(master_wav)
    if not mp.is_file() or not sfx_events:
        return 0
    with _wave.open(str(mp), "rb") as wf:
        n_ch = wf.getnchannels()
        sr = wf.getframerate()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if sw != 2 or not raw:
        return 0
    base = _np.frombuffer(raw, dtype="<i2").astype(_np.float32) / 32768.0
    if n_ch > 1:
        base = base.reshape(-1, n_ch).copy()
    else:
        base = base[:, None].copy()
    total_frames = base.shape[0]
    gain_lin = 10.0 ** (float(sfx_gain_db) / 20.0)
    mixed_count = 0

    for ev_sec, cue in sfx_events:
        sfx_p = resolve_audio_kit_sfx(cue)
        if sfx_p is None:
            continue
        try:
            s_arr = None
            if sfx_p.suffix.lower() == ".wav":
                with _wave.open(str(sfx_p), "rb") as swf:
                    s_ch = swf.getnchannels()
                    s_sr = swf.getframerate()
                    s_sw = swf.getsampwidth()
                    s_raw = swf.readframes(swf.getnframes())
                if s_sw == 2 and s_raw:
                    arr = _np.frombuffer(s_raw, dtype="<i2").astype(_np.float32) / 32768.0
                    arr = arr.reshape(-1, s_ch) if s_ch > 1 else arr[:, None]
                    if s_ch == 1 and n_ch == 2:
                        arr = _np.repeat(arr, 2, axis=1)
                    elif s_ch > n_ch:
                        arr = arr[:, :n_ch]
                    if s_sr != sr and arr.shape[0] > 1:
                        out_len = max(1, int(round(arr.shape[0] * (sr / float(s_sr)))))
                        x_old = _np.linspace(0.0, 1.0, arr.shape[0], dtype=_np.float64)
                        x_new = _np.linspace(0.0, 1.0, out_len, dtype=_np.float64)
                        arr = _np.column_stack([
                            _np.interp(x_new, x_old, arr[:, ch]).astype(_np.float32)
                            for ch in range(n_ch)
                        ])
                    s_arr = arr
            if s_arr is None:
                r = subprocess.run(
                    [
                        "ffmpeg", "-v", "error",
                        "-i", str(sfx_p),
                        "-ac", str(n_ch),
                        "-ar", str(sr),
                        "-f", "f32le",
                        "pipe:1",
                    ],
                    capture_output=True,
                    check=True,
                )
                raw_f = _np.frombuffer(r.stdout, dtype=_np.float32)
                s_frames = len(raw_f) // n_ch
                if s_frames <= 0:
                    continue
                s_arr = raw_f[: s_frames * n_ch].reshape(s_frames, n_ch)
            s_frames = s_arr.shape[0]
            if s_frames <= 0:
                continue
            idx = max(0, int(round(float(ev_sec) * sr)))
            end = min(total_frames, idx + s_frames)
            if end > idx:
                base[idx:end] += s_arr[: end - idx] * gain_lin
                mixed_count += 1
        except Exception:
            continue

    if mixed_count > 0:
        clipped = _np.clip(_np.nan_to_num(base, nan=0.0), -0.97, 0.97)
        pcm = (clipped * 32767.0).astype("<i2")
        with _wave.open(str(mp), "wb") as wf:
            wf.setnchannels(n_ch)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
    return mixed_count


def resolve_local_bgm(
    bgm_path: Optional[Union[str, Path]] = None,
    *,
    category: str = "dharma",
    auto_pick_bgm: bool = True,
    bgm_root: Optional[Union[str, Path]] = None,
    min_bytes: int = 4096,
) -> Optional[Path]:
    """Resolve a real BGM file while strictly enforcing the Zero-Drone BGM policy."""
    if bgm_path is not None and str(bgm_path).strip():
        cand = Path(bgm_path)
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
        print(
            f"⚠️ [AudioMastering] BGM file missing/empty ({cand}) -> voice-only -14 LUFS (Zero-Drone policy)",
            flush=True,
        )
        return None

    if not auto_pick_bgm:
        return None

    if bgm_root is None:
        kit_hit = resolve_audio_kit_bgm(category)
        if kit_hit is not None and kit_hit.stat().st_size >= int(min_bytes):
            return kit_hit

    root = Path(bgm_root) if bgm_root is not None else DEFAULT_BGM_ROOT
    cat_low = str(category or "").strip().lower()
    if any(h in cat_low for h in ("comedy", "psych", "shadian", "05", "07")):
        search_dirs = (root / "comedy", root / "dharma", root)
    elif any(h in cat_low for h in ("drama", "cutout", "12")):
        search_dirs = (root / "drama", root / "dharma", root)
    else:
        sub = "dharma" if any(hint in cat_low for hint in _DHARMA_CATEGORY_HINTS) else "anime"
        search_dirs = (root / sub, root)

    pool: List[Path] = []
    for search_dir in search_dirs:
        if not search_dir.is_dir():
            continue
        for p in sorted(search_dir.iterdir()):
            try:
                if (
                    p.is_file()
                    and p.suffix.lower() in ALLOWED_AUDIO_EXTS
                    and p.stat().st_size >= int(min_bytes)
                ):
                    pool.append(p)
            except OSError:
                continue
        if pool:
            break

    if not pool:
        print(
            f"ℹ️ [AudioMastering] No real BGM found in {root} -> voice-only -14 LUFS (Zero-Drone policy)",
            flush=True,
        )
        return None

    return random.choice(pool)


def build_loudnorm_filter(
    target_lufs: float = TARGET_LUFS,
    true_peak_db: float = TARGET_TRUE_PEAK_DB,
    lra: float = TARGET_LRA,
    measured: Optional[Dict[str, float]] = None,
    linear: bool = True,
) -> str:
    """Build the canonical FFmpeg `loudnorm` filter string (single-pass or 2-pass linear)."""
    base = (
        f"loudnorm=I={_fmt_num(target_lufs)}"
        f":TP={_fmt_num(true_peak_db)}"
        f":LRA={_fmt_num(lra)}"
    )
    if measured:
        req_keys = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
        if all(k in measured and math.isfinite(float(measured[k])) for k in req_keys):
            lin_str = "true" if linear else "false"
            return (
                f"{base}"
                f":measured_I={float(measured['input_i']):.2f}"
                f":measured_TP={float(measured['input_tp']):.2f}"
                f":measured_LRA={float(measured['input_lra']):.2f}"
                f":measured_thresh={float(measured['input_thresh']):.2f}"
                f":offset={float(measured['target_offset']):.2f}"
                f":linear={lin_str}"
            )
    return base


def _measure_loudnorm_stats(
    input_path: Path,
    target_lufs: float = TARGET_LUFS,
    true_peak_db: float = TARGET_TRUE_PEAK_DB,
    lra: float = TARGET_LRA,
    pre_filter: str = "",
    detect_opening: bool = False,
    timeout: int = 120,
) -> Optional[Dict[str, float]]:
    """Run FFmpeg loudnorm pass 1 to measure program loudness stats (and optional opening silence)."""
    base_af = (
        pre_filter
        if pre_filter
        else "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo"
    )
    sil_tail = (
        f",silencedetect=noise={OPENING_SILENCE_NOISE_DB:.1f}dB:d=0.05"
        if detect_opening
        else ""
    )
    probe_af = (
        f"{base_af},"
        f"{build_loudnorm_filter(target_lufs=target_lufs, true_peak_db=true_peak_db, lra=lra)}:print_format=json"
        f"{sil_tail}"
    )
    try:
        r = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(input_path),
                "-vn",
                "-af",
                probe_af,
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if r.returncode != 0:
            return None
        stderr_txt = str(r.stderr or "")
        blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_txt, flags=re.DOTALL)
        if not blocks:
            return None
        data = json.loads(blocks[-1])
        stats: Dict[str, float] = {}
        for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset"):
            val = float(data[k])
            if not math.isfinite(val):
                return None
            stats[k] = val
        if stats["input_i"] <= -70.0:
            return None
        if detect_opening:
            stats["opening_silence_sec"] = parse_opening_silence_sec(stderr_txt)
        return stats
    except Exception:
        return None


def build_ducking_and_master_filter(
    *,
    duration_sec: float = 0.0,
    target_lufs: float = TARGET_LUFS,
    true_peak_db: float = TARGET_TRUE_PEAK_DB,
    lra: float = TARGET_LRA,
    bgm_volume: float = DEFAULT_BGM_VOLUME,
    bgm_pre_lufs: float = DEFAULT_BGM_PRE_LUFS,
    duck_threshold: float = DEFAULT_DUCK_THRESHOLD,
    duck_ratio: float = DEFAULT_DUCK_RATIO,
    duck_attack_ms: float = DEFAULT_DUCK_ATTACK_MS,
    duck_release_ms: float = DEFAULT_DUCK_RELEASE_MS,
    fade_in_sec: float = DEFAULT_FADE_IN_SEC,
    fade_out_sec: float = DEFAULT_FADE_OUT_SEC,
    trim_opening_sec: float = 0.0,
    sample_rate: int = 44100,
    split_stems_only: bool = False,
) -> str:
    """Build FFmpeg filter_complex normalizing voice BEFORE mixing and strongly ducking BGM during speech."""
    sr = int(sample_rate)
    dur = float(duration_sec) if (duration_sec and math.isfinite(duration_sec) and duration_sec > 0) else 0.0
    eff_dur = max(0.2, dur - max(0.0, float(trim_opening_sec))) if dur > 0 else 0.0
    voice_trim = (
        f"atrim=start={float(trim_opening_sec):.3f},asetpts=PTS-STARTPTS,"
        if float(trim_opening_sec) > 0.0
        else ""
    )
    trim_part = f"atrim=0:{eff_dur:.3f},asetpts=PTS-STARTPTS," if eff_dur > 0 else ""
    fade_in_d = min(float(fade_in_sec), eff_dur * 0.4) if eff_dur > 0 else max(0.0, float(fade_in_sec))
    fade_in_part = f"afade=t=in:st=0:d={max(0.0, fade_in_d):.2f}"
    fade_out_part = ""
    if eff_dur > 0 and fade_out_sec > 0:
        fade_out_d = min(float(fade_out_sec), eff_dur * 0.5)
        fade_out_st = max(0.0, eff_dur - fade_out_d)
        fade_out_part = f",afade=t=out:st={fade_out_st:.3f}:d={fade_out_d:.2f}"

    loudnorm = build_loudnorm_filter(
        target_lufs=target_lufs,
        true_peak_db=true_peak_db,
        lra=lra,
    )
    lim_lin = min(0.841, 10 ** (float(true_peak_db) / 20.0))
    graph = (
        f"[0:a]aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts=stereo,"
        f"{voice_trim}{loudnorm},asplit=2[v_main][v_sc];"
        f"[1:a]aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts=stereo,"
        f"loudnorm=I={_fmt_num(bgm_pre_lufs)}:TP=-2:LRA=11,"
        f"{trim_part}{fade_in_part}{fade_out_part},volume={float(bgm_volume):.3f}[bgm_pre];"
        f"[bgm_pre][v_sc]sidechaincompress="
        f"threshold={float(duck_threshold):.3f}"
        f":ratio={float(duck_ratio):.2f}"
        f":attack={float(duck_attack_ms):.1f}"
        f":release={float(duck_release_ms):.1f}"
        f":makeup=1[bgm_duck]"
    )
    if split_stems_only:
        return graph
    return (
        f"{graph};"
        f"[v_main][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
        f"alimiter=limit={lim_lin:.3f}:level=disabled[aout]"
    )


def _audio_codec_args(out_path: Path, audio_bitrate: str, sample_rate: int) -> List[str]:
    ext = out_path.suffix.lower()
    if ext == ".wav":
        return ["-c:a", "pcm_s16le", "-ar", str(int(sample_rate)), "-ac", "2"]
    if ext == ".mp3":
        return ["-c:a", "libmp3lame", "-b:a", audio_bitrate, "-ar", str(int(sample_rate)), "-ac", "2"]
    if ext == ".flac":
        return ["-c:a", "flac", "-ar", str(int(sample_rate)), "-ac", "2"]
    return ["-c:a", "aac", "-b:a", audio_bitrate, "-ar", str(int(sample_rate)), "-ac", "2"]


def _pcm_rms_db(samples: Any) -> float:
    import numpy as np

    if len(samples) == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
    if rms <= 1e-9:
        return -120.0
    return 20.0 * math.log10(rms)


def measure_voice_bgm_separation_db(
    voice_path: Union[str, Path],
    bgm_path: Union[str, Path],
    *,
    mode: str = "09",
    bgm_volume: Optional[float] = None,
    bgm_pre_lufs: float = DEFAULT_BGM_PRE_LUFS,
    duck_threshold: float = DEFAULT_DUCK_THRESHOLD,
    duck_ratio: float = DEFAULT_DUCK_RATIO,
    duck_attack_ms: float = DEFAULT_DUCK_ATTACK_MS,
    duck_release_ms: float = DEFAULT_DUCK_RELEASE_MS,
    target_lufs: float = TARGET_LUFS,
    true_peak_db: float = TARGET_TRUE_PEAK_DB,
    timeout: int = 120,
) -> Dict[str, float]:
    """Render normalized voice and sidechain-ducked BGM stems to measure true speech-window separation (dB)."""
    import tempfile
    import numpy as np

    vp = Path(voice_path)
    bp = Path(bgm_path)
    if not vp.is_file():
        raise FileNotFoundError(f"Voice file not found: {vp}")
    if not bp.is_file():
        raise FileNotFoundError(f"BGM file not found: {bp}")

    eff_vol = float(bgm_volume) if bgm_volume is not None else get_default_bgm_volume(mode)
    dur = _probe_duration(vp)
    fc = build_ducking_and_master_filter(
        duration_sec=dur,
        target_lufs=target_lufs,
        true_peak_db=true_peak_db,
        bgm_volume=eff_vol,
        bgm_pre_lufs=bgm_pre_lufs,
        duck_threshold=duck_threshold,
        duck_ratio=duck_ratio,
        duck_attack_ms=duck_attack_ms,
        duck_release_ms=duck_release_ms,
        split_stems_only=True,
    )
    sr_m = 16000
    with tempfile.TemporaryDirectory(prefix="sep_meas_") as td:
        v_raw = Path(td) / "v.f32"
        b_raw = Path(td) / "b.f32"
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(vp),
            "-stream_loop",
            "-1",
            "-i",
            str(bp),
            "-filter_complex",
            fc,
            "-map",
            "[v_main]",
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(sr_m),
            "-shortest",
            str(v_raw),
            "-map",
            "[bgm_duck]",
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(sr_m),
            "-shortest",
            str(b_raw),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError(f"FFmpeg stem separation render failed: {(r.stderr or '')[:240]}")
        v_arr = np.fromfile(str(v_raw), dtype=np.float32)
        b_arr = np.fromfile(str(b_raw), dtype=np.float32)
        n = min(len(v_arr), len(b_arr))
        if n < sr_m // 10:
            raise RuntimeError("Audio stems too short to measure separation")
        win = sr_m // 10  # 100ms frames
        n_frames = n // win
        v_frames = v_arr[: n_frames * win].reshape(n_frames, win)
        b_frames = b_arr[: n_frames * win].reshape(n_frames, win)
        v_rms = np.sqrt(np.mean(v_frames.astype(np.float64) ** 2, axis=1))
        b_rms = np.sqrt(np.mean(b_frames.astype(np.float64) ** 2, axis=1))
        # Active speech windows: voice RMS > -32 dBFS (linear ~ 0.025)
        speech_mask = v_rms > (10.0 ** (-32.0 / 20.0))
        if not np.any(speech_mask):
            raise RuntimeError("No active speech frames detected (> -32 dBFS)")
        pause_mask = ~speech_mask

        v_speech_db = _pcm_rms_db(v_frames[speech_mask].ravel())
        b_speech_db = _pcm_rms_db(b_frames[speech_mask].ravel())
        b_pause_db = _pcm_rms_db(b_frames[pause_mask].ravel()) if np.any(pause_mask) else b_speech_db

        sep_db = v_speech_db - b_speech_db

        # Accurate integrated LUFS using wav container for both stems
        import wave

        def _write_wav(dst: Path, arr: Any) -> None:
            pcm16 = np.clip(arr, -1.0, 1.0)
            pcm16 = (pcm16 * 32767.0).astype(np.int16)
            with wave.open(str(dst), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr_m)
                wf.writeframes(pcm16.tobytes())

        v_wav = Path(td) / "v.wav"
        b_wav = Path(td) / "b.wav"
        _write_wav(v_wav, v_arr[:n])
        _write_wav(b_wav, b_arr[:n])
        vs = _measure_loudnorm_stats(v_wav, target_lufs=target_lufs, true_peak_db=true_peak_db, timeout=30)
        bs = _measure_loudnorm_stats(b_wav, target_lufs=target_lufs, true_peak_db=true_peak_db, timeout=30)
        return {
            "voice_speech_db": round(v_speech_db, 2),
            "bgm_ducked_speech_db": round(b_speech_db, 2),
            "bgm_pause_db": round(b_pause_db, 2),
            "separation_db": round(sep_db, 2),
            "voice_lufs": round(float(vs["input_i"]), 2) if vs else round(v_speech_db, 2),
            "bgm_ducked_lufs": round(float(bs["input_i"]), 2) if bs else round(b_speech_db, 2),
            "speech_frame_ratio": round(float(np.mean(speech_mask)), 3),
        }


def normalize_and_duck_audio(
    input_path: Union[str, Path],
    output_path: Union[str, Path],
    *,
    bgm_path: Optional[Union[str, Path]] = None,
    bgm_category: str = "dharma",
    auto_pick_bgm: bool = True,
    bgm_root: Optional[Union[str, Path]] = None,
    target_lufs: float = TARGET_LUFS,
    true_peak_db: float = TARGET_TRUE_PEAK_DB,
    lra: float = TARGET_LRA,
    bgm_volume: float = DEFAULT_BGM_VOLUME,
    bgm_pre_lufs: float = DEFAULT_BGM_PRE_LUFS,
    duck_threshold: float = DEFAULT_DUCK_THRESHOLD,
    duck_ratio: float = DEFAULT_DUCK_RATIO,
    duck_attack_ms: float = DEFAULT_DUCK_ATTACK_MS,
    duck_release_ms: float = DEFAULT_DUCK_RELEASE_MS,
    fade_in_sec: float = DEFAULT_FADE_IN_SEC,
    fade_out_sec: float = DEFAULT_FADE_OUT_SEC,
    audio_bitrate: str = "192k",
    sample_rate: int = 44100,
    two_pass_linear: bool = False,
    compress_transients: bool = False,
    trim_opening_silence: bool = False,
    max_opening_silence_sec: float = MAX_OPENING_SILENCE_SEC,
    timeout: int = 300,
) -> Dict[str, Any]:
    """Master audio/video to -14 LUFS (TP=-1.5) with optional sidechaincompress BGM auto-ducking.

    Follows the Zero-Drone BGM policy: if no real BGM file is provided or found,
    normalizes voice-only (or premixed) audio to -14 LUFS without synthesizing any drone/sine bed.
    When `two_pass_linear=True` and `bgm_path`/auto-pick is disabled, applies 2-pass linear loudnorm
    so premixed BGM is never dynamically pumped during silent pauses.
    When `compress_transients=True` (e.g., high-crest Mode 08 SFX), compresses sharp peaks before
    2-pass gain+limiter and performs a post-limiter trim/offset check (up to 2 retries) so final
    loudness lands inside -16.0..-14.0 LUFS with TP <= -1.0 dBTP.
    When `trim_opening_silence=True`, trims leading dead air so opening silence <= `max_opening_silence_sec`.
    """
    in_p = Path(input_path)
    out_p = Path(output_path)
    if not in_p.is_file():
        raise FileNotFoundError(f"Input media not found: {in_p}")

    out_p.parent.mkdir(parents=True, exist_ok=True)
    in_place = in_p.resolve() == out_p.resolve()
    target_p = out_p.with_name(f"{out_p.stem}._master_tmp{out_p.suffix}") if in_place else out_p

    resolved_bgm = resolve_local_bgm(
        bgm_path=bgm_path,
        category=bgm_category,
        auto_pick_bgm=auto_pick_bgm,
        bgm_root=bgm_root,
    )
    is_video = in_p.suffix.lower() in VIDEO_EXTS or out_p.suffix.lower() in VIDEO_EXTS
    codec_args = _audio_codec_args(out_p, audio_bitrate=audio_bitrate, sample_rate=sample_rate)
    measured_stats: Optional[Dict[str, float]] = None
    opening_silence_before: float = 0.0
    opening_cut_sec: float = 0.0
    post_trim_iterations = 0
    final_measured_lufs: Optional[float] = None
    final_measured_tp: Optional[float] = None
    voice_bgm_sep_db: Optional[float] = None

    if resolved_bgm is not None:
        if trim_opening_silence:
            opening_silence_before = detect_opening_silence_sec(in_p, timeout=min(timeout, 30))
            if opening_silence_before > float(max_opening_silence_sec):
                opening_cut_sec = max(0.0, opening_silence_before - OPENING_PREROLL_SEC)
        dur = _probe_duration(in_p)
        fc = build_ducking_and_master_filter(
            duration_sec=dur,
            target_lufs=target_lufs,
            true_peak_db=true_peak_db,
            lra=lra,
            bgm_volume=bgm_volume,
            bgm_pre_lufs=bgm_pre_lufs,
            duck_threshold=duck_threshold,
            duck_ratio=duck_ratio,
            duck_attack_ms=duck_attack_ms,
            duck_release_ms=duck_release_ms,
            fade_in_sec=fade_in_sec,
            fade_out_sec=fade_out_sec,
            trim_opening_sec=opening_cut_sec,
            sample_rate=sample_rate,
        )
        cmd: List[str] = ["ffmpeg", "-y", "-v", "error"]
        if is_video and opening_cut_sec > 0.0:
            cmd += ["-ss", f"{opening_cut_sec:.3f}"]
            # Video already seeked; remove duplicate atrim on [0:a]
            fc = fc.replace(f"atrim=start={opening_cut_sec:.3f},asetpts=PTS-STARTPTS,", "")
        cmd += [
            "-i",
            str(in_p),
            "-stream_loop",
            "-1",
            "-i",
            str(resolved_bgm),
            "-filter_complex",
            fc,
        ]
        if is_video:
            if opening_cut_sec > 0.0:
                cmd += [
                    "-map", "0:v:0", "-map", "[aout]",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
                ]
            else:
                cmd += ["-map", "0:v:0", "-map", "[aout]", "-c:v", "copy"]
        else:
            cmd += ["-map", "[aout]"]
        cmd += codec_args + ["-shortest"]
        if out_p.suffix.lower() == ".mp4":
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(target_p))
        bgm_used = True
        zero_drone_fallback = False
        ducking_enabled = True
    else:
        if compress_transients:
            pre_af = (
                f"aformat=sample_fmts=fltp:sample_rates={int(sample_rate)}:channel_layouts=stereo,"
                "acompressor=threshold=-24dB:ratio=5:attack=2:release=100:makeup=6dB"
            )
            measured_stats = _measure_loudnorm_stats(
                in_p,
                target_lufs=target_lufs,
                true_peak_db=true_peak_db,
                lra=lra,
                pre_filter=pre_af,
                detect_opening=trim_opening_silence,
                timeout=min(timeout, 120),
            )
            if trim_opening_silence and measured_stats is not None:
                opening_silence_before = float(measured_stats.get("opening_silence_sec", 0.0))
                if opening_silence_before > float(max_opening_silence_sec):
                    opening_cut_sec = max(0.0, opening_silence_before - OPENING_PREROLL_SEC)
            lim_lin = min(0.841, 10 ** (float(true_peak_db) / 20.0))
            if measured_stats is not None:
                delta_db = max(-18.0, min(24.0, float(target_lufs) - float(measured_stats["input_i"])))
                af = (
                    f"{pre_af},"
                    f"volume={delta_db:+.2f}dB,"
                    f"alimiter=limit={lim_lin:.3f}:level=disabled:attack=3:release=50"
                )
            else:
                delta_db = 0.0
                af = (
                    f"{pre_af},"
                    f"loudnorm=I={_fmt_num(target_lufs)}:TP={_fmt_num(true_peak_db)}:LRA={_fmt_num(lra)}:linear=false,"
                    f"alimiter=limit={lim_lin:.3f}:level=disabled:attack=3:release=50"
                )
        else:
            if two_pass_linear or trim_opening_silence:
                measured_stats = _measure_loudnorm_stats(
                    in_p,
                    target_lufs=target_lufs,
                    true_peak_db=true_peak_db,
                    lra=lra,
                    detect_opening=trim_opening_silence,
                    timeout=min(timeout, 120),
                )
                if trim_opening_silence and measured_stats is not None:
                    opening_silence_before = float(measured_stats.get("opening_silence_sec", 0.0))
                    if opening_silence_before > float(max_opening_silence_sec):
                        opening_cut_sec = max(0.0, opening_silence_before - OPENING_PREROLL_SEC)
            delta_db = 0.0
            lim_lin = 0.750
            pre_af = f"aformat=sample_fmts=fltp:sample_rates={int(sample_rate)}:channel_layouts=stereo"
            ln_stats = measured_stats if two_pass_linear else None
            af = (
                f"{pre_af},"
                f"{build_loudnorm_filter(target_lufs=target_lufs, true_peak_db=true_peak_db, lra=lra, measured=ln_stats, linear=True)}"
                ",alimiter=limit=0.750:level=disabled:attack=5:release=50"
            )
            if not is_video and opening_cut_sec > 0.0:
                af = f"atrim=start={opening_cut_sec:.3f},asetpts=PTS-STARTPTS,{af}"

        cmd = ["ffmpeg", "-y", "-v", "error"]
        if is_video and opening_cut_sec > 0.0:
            cmd += ["-ss", f"{opening_cut_sec:.3f}"]
        cmd += [
            "-i",
            str(in_p),
            "-af",
            af,
        ]
        if is_video:
            if opening_cut_sec > 0.0:
                cmd += [
                    "-map", "0:v:0", "-map", "0:a:0",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
                ]
            else:
                cmd += ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy"]
        cmd += codec_args
        if out_p.suffix.lower() == ".mp4":
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(target_p))
        bgm_used = False
        zero_drone_fallback = bool(auto_pick_bgm or (bgm_path is not None and str(bgm_path).strip()))
        ducking_enabled = False

    def _run_ffmpeg_cmd(run_cmd: List[str]) -> None:
        res = subprocess.run(run_cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            if in_place and target_p.exists():
                target_p.unlink(missing_ok=True)
            err = (res.stderr or res.stdout or "ffmpeg failed").strip()[:300]
            raise RuntimeError(f"FFmpeg audio mastering failed (exit {res.returncode}): {err}")

    try:
        _run_ffmpeg_cmd(cmd)

        # Post-limiter trim/offset loop for high-crest SFX (e.g. Mode 08 where -16.20 misses -16.0..-14.0)
        if compress_transients and not bgm_used and target_p.is_file():
            eff_min = max(TARGET_LUFS_MIN, float(target_lufs) - 0.8)
            eff_max = min(TARGET_LUFS_MAX, float(target_lufs) + 0.4)
            eff_tp_cap = min(MAX_TRUE_PEAK_LIMIT_DB - 0.05, float(true_peak_db) + 0.45)
            cur_pre_af = pre_af
            cur_delta = delta_db
            cur_lim = lim_lin
            for retry_idx in range(3):
                post_stats = _measure_loudnorm_stats(
                    target_p,
                    target_lufs=target_lufs,
                    true_peak_db=true_peak_db,
                    lra=lra,
                    timeout=min(timeout, 90),
                )
                if post_stats is None:
                    break
                post_i = float(post_stats["input_i"])
                post_tp = float(post_stats["input_tp"])
                final_measured_lufs = round(post_i, 2)
                final_measured_tp = round(post_tp, 2)
                in_lufs_band = eff_min <= post_i <= eff_max
                in_tp_band = post_tp <= eff_tp_cap
                if in_lufs_band and in_tp_band:
                    break
                if retry_idx >= 2:
                    break
                post_trim_iterations += 1
                err_db = float(target_lufs) - post_i
                if err_db > 0:
                    # Compensate gently for limiter peak reduction when boosting transients
                    step_db = min(8.0, err_db * 1.25)
                    cur_delta = max(-18.0, min(28.0, cur_delta + step_db))
                    if retry_idx == 1 and err_db > 1.0:
                        cur_pre_af = (
                            f"aformat=sample_fmts=fltp:sample_rates={int(sample_rate)}:channel_layouts=stereo,"
                            "acompressor=threshold=-26dB:ratio=6:attack=1.5:release=90:makeup=7dB,"
                            "acompressor=threshold=-18dB:ratio=4:attack=2:release=60"
                        )
                else:
                    cur_delta = max(-18.0, min(28.0, cur_delta + err_db))
                if not in_tp_band:
                    cur_lim = min(cur_lim, 0.813)  # ~-1.8 dBTP safety headroom
                retry_af = (
                    f"{cur_pre_af},"
                    f"volume={cur_delta:+.2f}dB,"
                    f"alimiter=limit={cur_lim:.3f}:level=disabled:attack=3:release=50"
                )
                cmd = ["ffmpeg", "-y", "-v", "error"]
                if is_video and opening_cut_sec > 0.0:
                    cmd += ["-ss", f"{opening_cut_sec:.3f}"]
                cmd += ["-i", str(in_p), "-af", retry_af]
                if is_video:
                    if opening_cut_sec > 0.0:
                        cmd += [
                            "-map", "0:v:0", "-map", "0:a:0",
                            "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
                        ]
                    else:
                        cmd += ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy"]
                cmd += codec_args
                if out_p.suffix.lower() == ".mp4":
                    cmd += ["-movflags", "+faststart"]
                cmd.append(str(target_p))
                _run_ffmpeg_cmd(cmd)

        if in_place:
            os.replace(str(target_p), str(out_p))
    except Exception:
        if in_place and target_p.exists():
            target_p.unlink(missing_ok=True)
        raise

    return {
        "output_path": out_p,
        "bgm_used": bgm_used,
        "bgm_path": resolved_bgm,
        "zero_drone_fallback": zero_drone_fallback,
        "target_lufs": float(target_lufs),
        "true_peak_db": float(true_peak_db),
        "lra": float(lra),
        "ducking_enabled": ducking_enabled,
        "linear_loudnorm": bool(measured_stats is not None),
        "opening_silence_before_sec": round(opening_silence_before, 3),
        "opening_cut_sec": round(opening_cut_sec, 3),
        "post_trim_iterations": post_trim_iterations,
        "measured_lufs": final_measured_lufs,
        "measured_tp_dbtp": final_measured_tp,
        "voice_bgm_separation_db": voice_bgm_sep_db,
        "command": cmd,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Normalize audio/video to -14 LUFS with optional sidechaincompress BGM auto-ducking."
    )
    parser.add_argument("--input", required=True, help="Input audio or video file.")
    parser.add_argument("--output", required=True, help="Output audio or video file.")
    parser.add_argument("--bgm", default="", help="Optional explicit BGM audio file path.")
    parser.add_argument("--category", default="dharma", help="Local BGM pool category (dharma/anime).")
    parser.add_argument("--no-bgm", action="store_true", help="Disable BGM auto-picking (voice-only -14 LUFS).")
    parser.add_argument("--lufs", type=float, default=TARGET_LUFS, help="Target integrated loudness (LUFS).")
    parser.add_argument("--tp", type=float, default=TARGET_TRUE_PEAK_DB, help="Target true peak (dBTP).")
    parser.add_argument("--bgm-volume", type=float, default=DEFAULT_BGM_VOLUME, help="BGM gain before ducking.")
    parser.add_argument("--trim-opening", action="store_true", help="Trim opening dead air to <= 0.5s.")
    parser.add_argument("--compress-transients", action="store_true", help="Use transient compression + post-limiter trim loop.")
    args = parser.parse_args(argv)

    res = normalize_and_duck_audio(
        args.input,
        args.output,
        bgm_path=args.bgm or None,
        bgm_category=args.category,
        auto_pick_bgm=not args.no_bgm,
        target_lufs=args.lufs,
        true_peak_db=args.tp,
        bgm_volume=args.bgm_volume,
        trim_opening_silence=bool(args.trim_opening),
        compress_transients=bool(args.compress_transients),
    )
    mode_lbl = f"BGM={res['bgm_path'].name}" if res["bgm_used"] else "voice-only (Zero-Drone)"
    print(f"✅ Audio mastered ({res['target_lufs']} LUFS, TP={res['true_peak_db']}, {mode_lbl}): {res['output_path']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
