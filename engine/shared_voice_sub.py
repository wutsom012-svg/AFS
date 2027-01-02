#!/usr/bin/env python3
"""
Shared Voice Synthesis, Pitch Gate & Thai Word-Boundary Subtitle Core (`engine/shared_voice_sub.py`).

Reusable across Mode 12 and Modes 01–11 (100% backward-compatible):
1. Per-Character Block TTS (`PER_CHAR_BLOCK`) + silence/forced-timestamp cue slicer with automatic
   per-speaker 3–4 line sub-block guardrail (never hard-crashes on segment count mismatch).
2. 190.0 Hz Male Pitch Gate + deeper grounded male voice retry order (`Charon` -> `Orus`,
   never repeating `Fenrir`).
3. Thai Word-Boundary Subtitle Wrapper (`pythainlp` if installed + Thai syllable/word-boundary regex
   splitter + measured visual width, fixing mid-word breaks like `ยอดพ / รีออเดอร์`, capped at 2 lines/cue)
   and Non-Truncating Thai Card Title wrapper with auto-scaled font sizing.
"""

from __future__ import annotations

import hashlib
import math
import re
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

try:
    from pythainlp.tokenize import word_tokenize as _pythainlp_word_tokenize
except Exception:  # pragma: no cover
    _pythainlp_word_tokenize = None

# ---------------------------------------------------------------------------
# 1. Shared Pitch Gate & Voice Constants (190Hz Male Ceiling + Charon / Orus)
# ---------------------------------------------------------------------------

DEFAULT_VOICE_MODE: str = "PER_CHAR_BLOCK"
VALID_VOICE_MODES: Tuple[str, ...] = ("PER_CHAR_BLOCK", "PER_LINE", "PER_SHOT")

MALE_PITCH_GATE_MAX_HZ: float = 190.0
FEMALE_PITCH_GATE_MIN_HZ: float = 155.0
DEEPER_MALE_RETRY_VOICES: Tuple[str, ...] = ("Charon", "Orus")

# Explicit character voice overrides shared across Mode 12 and helpers:
# - Never assign Fenrir to pond_student or pond_ceo (both use Charon primary, Orus fallback).
# - Explicitly map news_anchor to female voice Kore primary, Aoede fallback so opening lines
#   ("สวัสดีค่ะ") never fall back to a male narrator voice.
CHARACTER_VOICE_MAP: Dict[str, Dict[str, str]] = {
    "pond_student": {"voice": "Charon", "fallback": "Orus", "gender": "male"},
    "pond_ceo": {"voice": "Charon", "fallback": "Orus", "gender": "male"},
    "news_anchor": {"voice": "Kore", "fallback": "Aoede", "gender": "female"},
}

BLOCK_CUE_BREAK: str = "\n\n"
DEFAULT_SUB_BLOCK_SIZE: int = 3
DEFAULT_MAX_BLOCK_CUES: int = 12
DEFAULT_MAX_BLOCK_CHARS: int = 1200


def normalize_voice_mode(raw: Any, default: str = DEFAULT_VOICE_MODE) -> str:
    """Normalize voice synthesis mode (`PER_CHAR_BLOCK` | `PER_LINE` | `PER_SHOT`)."""
    val = str(raw or "").strip().upper().replace("-", "_")
    if val in VALID_VOICE_MODES:
        return val
    if val in ("BLOCK", "CHAR_BLOCK", "SPEAKER_BLOCK"):
        return "PER_CHAR_BLOCK"
    if val in ("LINE", "LINE_BY_LINE"):
        return "PER_LINE"
    if val in ("SHOT", "SHOT_GROUP"):
        return "PER_SHOT"
    return default if default in VALID_VOICE_MODES else DEFAULT_VOICE_MODE


def resolve_character_voice_config(speaker: str) -> Optional[Dict[str, str]]:
    """Return explicit voice config dict (`voice`, `fallback`, `gender`) for known cast roles."""
    s_low = str(speaker or "").strip().lower()
    cfg = CHARACTER_VOICE_MAP.get(s_low)
    return dict(cfg) if cfg is not None else None


def resolve_male_f0_ceiling(speaker: str = "", default_max_hz: float = MALE_PITCH_GATE_MAX_HZ) -> float:
    """
    Return the male F0 pitch ceiling in Hz (raised to 190.0 Hz for natural Thai male tones).
    Always at least `MALE_PITCH_GATE_MAX_HZ` (190.0 Hz).
    """
    _ = speaker
    try:
        val = float(default_max_hz)
    except (TypeError, ValueError):
        val = MALE_PITCH_GATE_MAX_HZ
    return max(MALE_PITCH_GATE_MAX_HZ, val)


def resolve_grounded_male_retry_voices(primary_voice: str, max_retries: int = 2) -> List[str]:
    """
    Return up to `max_retries` (default 2) deeper grounded male Gemini voices distinct from `primary_voice`.
    - For `Puck`, `Fenrir`, or any other non-deep voice: returns `["Charon", "Orus"]`
      so retry 1/2 uses `Charon` and retry 2/2 switches to `Orus` (NEVER repeating `Fenrir`).
    - For `Charon`: returns `["Orus", "Puck"]`.
    - For `Orus`: returns `["Charon", "Puck"]`.
    """
    limit = max(1, int(max_retries))
    pv = str(primary_voice or "").strip().lower()
    out: List[str] = [v for v in DEEPER_MALE_RETRY_VOICES if v.lower() != pv]
    if len(out) < limit:
        for fallback_v in ("Orus", "Charon", "Puck"):
            if fallback_v.lower() != pv and fallback_v not in out:
                out.append(fallback_v)
            if len(out) >= limit:
                break
    return out[:limit]


def resolve_fallback_voices(
    speaker: str,
    primary_voice: str,
    expected_gender: str = "male",
    max_retries: int = 2,
) -> List[str]:
    """
    Resolve ordered fallback Gemini voices for a speaker respecting explicit cast overrides:
    - `pond_student` / `pond_ceo` (primary `Charon`) -> `["Orus", ...]` (never `Fenrir`)
    - `news_anchor` (primary `Kore`) -> `["Aoede", ...]` (female only)
    """
    limit = max(1, int(max_retries))
    pv_low = str(primary_voice or "").strip().lower()
    g_low = str(expected_gender or "male").strip().lower()
    cfg = resolve_character_voice_config(speaker)
    out: List[str] = []
    if cfg:
        fb = str(cfg.get("fallback") or "").strip()
        if fb and fb.lower() != pv_low:
            out.append(fb)
        g_low = str(cfg.get("gender") or g_low).strip().lower()

    if g_low == "female":
        for cand in ("Aoede", "Leda", "Kore"):
            if cand.lower() != pv_low and cand not in out:
                out.append(cand)
            if len(out) >= limit:
                break
        return out[:limit]

    for cand in resolve_grounded_male_retry_voices(primary_voice, max_retries=max(limit, 2)):
        if cand.lower() != pv_low and cand not in out:
            out.append(cand)
        if len(out) >= limit:
            break
    return out[:limit]


def build_tts_cache_key(
    shot_id: str,
    line_idx: int,
    voice_id: str,
    text: str,
    *,
    salt: str = "verbatim_v2",
) -> Tuple[str, str]:
    """
    Build deterministic line-level TTS cache key `(cache_stem, sha256_hex)` that explicitly
    includes the resolved voice name (e.g. `Charon`, `Kore`) in BOTH the filename stem and
    the SHA-256 digest so stale cached `Fenrir`/`Puck` WAVs are never reused after voice changes.
    """
    clean_sid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(shot_id or "shot")).strip("_") or "shot"
    norm_voice = str(voice_id or "").strip()
    safe_voice = re.sub(r"[^A-Za-z0-9_-]+", "_", norm_voice).strip("_") or "default"
    norm_text = str(text or "").strip()
    digest = hashlib.sha256(f"{salt}|{norm_voice}|{norm_text}".encode("utf-8")).hexdigest()
    return f"{clean_sid}_l{int(line_idx):02d}_{safe_voice}_{digest[:16]}", digest


def _load_mono_samples_and_sr(
    audio_input: Union[str, Path, np.ndarray],
    sr: int = 48000,
) -> Tuple[np.ndarray, int]:
    if isinstance(audio_input, np.ndarray):
        arr = np.asarray(audio_input, dtype=np.float32)
        if arr.ndim > 1:
            arr = arr.mean(axis=1)
        return arr, int(sr)
    p = Path(audio_input)
    if not p.exists() or p.stat().st_size < 400:
        return np.zeros(0, dtype=np.float32), 0
    with wave.open(str(p), "rb") as wf:
        file_sr = int(wf.getframerate() or 0)
        n_frames = int(wf.getnframes())
        sw = int(wf.getsampwidth())
        ch = int(wf.getnchannels() or 1)
        raw = wf.readframes(n_frames)
    if file_sr <= 0 or sw != 2 or not raw:
        return np.zeros(0, dtype=np.float32), 0
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        samples = samples.reshape(-1, ch).mean(axis=1)
    return samples, file_sr


def estimate_f0_track_hz(
    audio_input: Union[str, Path, np.ndarray],
    sr: int = 48000,
    fmin_hz: float = 75.0,
    fmax_hz: float = 350.0,
    expected_gender: str = "",
) -> List[float]:
    """
    Pure-numpy voiced-frame NSDF (McLeod Pitch Method) F0 estimator (75-350 Hz)
    with 2x/3x octave-doubling harmonic rejection. Returns per-frame voiced F0 values in Hz.
    """
    try:
        samples, eff_input_sr = _load_mono_samples_and_sr(audio_input, sr=sr)
        if eff_input_sr <= 0 or len(samples) < int(eff_input_sr * 0.10):
            return []

        step = max(1, int(round(eff_input_sr / 8000.0)))
        if step > 1:
            usable = (len(samples) // step) * step
            if usable < step * 64:
                return []
            x = samples[:usable].reshape(-1, step).mean(axis=1)
            eff_sr = float(eff_input_sr) / float(step)
        else:
            x = samples
            eff_sr = float(eff_input_sr)

        rms_global = float(np.sqrt(np.mean(x * x) + 1e-12))
        if rms_global < 1e-4:
            return []

        win = max(64, int(round(eff_sr * 0.045)))
        hop = max(32, int(round(eff_sr * 0.020)))
        if len(x) < win:
            return []

        min_lag = max(1, int(np.floor(eff_sr / float(fmax_hz))))
        max_lag = min(win - 2, int(np.ceil(eff_sr / float(fmin_hz))))
        if max_lag <= min_lag:
            return []

        total_frames = 1 + (len(x) - win) // hop
        frame_stride = max(1, total_frames // 200)
        energy_thr = (rms_global * 0.35) ** 2
        n_fft = 1 << (2 * win - 1).bit_length()
        lags = np.arange(max_lag + 1, dtype=np.int32)
        exp_gender = str(expected_gender or "").strip().lower()
        f0s: List[float] = []

        for fi in range(0, total_frames, frame_stride):
            i0 = fi * hop
            frame = x[i0 : i0 + win]
            zf = frame - float(np.mean(frame))
            sq = zf * zf
            e0 = float(np.sum(sq))
            if e0 < energy_thr * win:
                continue

            spec = np.fft.rfft(zf, n=n_fft)
            ac = np.fft.irfft(spec * np.conj(spec), n=n_fft)[: max_lag + 1]
            cs = np.empty(win + 1, dtype=np.float64)
            cs[0] = 0.0
            np.cumsum(sq, out=cs[1:])
            denom_e = cs[win - lags] + (cs[win] - cs[lags])
            nsdf = (2.0 * ac) / (denom_e + 1e-12)

            band = nsdf[min_lag : max_lag + 1]
            max_idx = int(np.argmax(band))
            max_corr = float(band[max_idx])
            if max_corr < 0.35:
                continue

            key_thr = 0.90 * max_corr
            rel_idx = max_idx
            for k in range(1, len(band) - 1):
                vk = float(band[k])
                if vk >= key_thr and vk >= float(band[k - 1]) and vk >= float(band[k + 1]):
                    rel_idx = k
                    break

            best_corr = float(band[rel_idx])
            cand_lag = min_lag + rel_idx

            for mult in (2, 3):
                sub_center = cand_lag * mult
                if sub_center > max_lag:
                    continue
                sub_lo = max(min_lag, int(round(sub_center * 0.92)))
                sub_hi = min(max_lag, int(round(sub_center * 1.08)))
                if sub_hi <= sub_lo:
                    continue
                sub_slice = nsdf[sub_lo : sub_hi + 1]
                sub_rel = int(np.argmax(sub_slice))
                sub_corr = float(sub_slice[sub_rel])
                sub_lag_cand = sub_lo + sub_rel
                sub_hz_cand = eff_sr / float(sub_lag_cand)
                margin = 0.02 if (exp_gender == "male" and 75.0 <= sub_hz_cand <= 185.0) else 0.03
                if sub_corr > best_corr + margin:
                    cand_lag = sub_lag_cand
                    rel_idx = cand_lag - min_lag
                    best_corr = sub_corr

            best_lag = float(cand_lag)
            if 0 < rel_idx < len(band) - 1:
                y0 = float(band[rel_idx - 1])
                y1 = float(band[rel_idx])
                y2 = float(band[rel_idx + 1])
                denom = y0 - 2.0 * y1 + y2
                if abs(denom) > 1e-9:
                    delta = 0.5 * (y0 - y2) / denom
                    if abs(delta) <= 1.0:
                        best_lag += delta
            if best_lag > 0.0:
                hz = eff_sr / best_lag
                if fmin_hz <= hz <= fmax_hz:
                    f0s.append(hz)

        return f0s
    except Exception:
        return []


def estimate_f0_stats_hz(
    audio_input: Union[str, Path, np.ndarray],
    sr: int = 48000,
    fmin_hz: float = 75.0,
    fmax_hz: float = 350.0,
    expected_gender: str = "",
) -> Dict[str, float]:
    """Return `median_f0_hz`, `p90_f0_hz`, and `voiced_frames` for an audio segment or WAV file."""
    f0s = estimate_f0_track_hz(
        audio_input,
        sr=sr,
        fmin_hz=fmin_hz,
        fmax_hz=fmax_hz,
        expected_gender=expected_gender,
    )
    if not f0s:
        return {"median_f0_hz": 0.0, "p90_f0_hz": 0.0, "voiced_frames": 0.0}
    return {
        "median_f0_hz": round(float(np.median(f0s)), 1),
        "p90_f0_hz": round(float(np.percentile(f0s, 90)), 1),
        "voiced_frames": float(len(f0s)),
    }


def estimate_p90_f0_hz(
    audio_input: Union[str, Path, np.ndarray],
    sr: int = 48000,
    fmin_hz: float = 75.0,
    fmax_hz: float = 350.0,
    expected_gender: str = "",
) -> float:
    """Return the 90th-percentile (P90) voiced F0 in Hz to catch short high-pitched spikes."""
    return float(
        estimate_f0_stats_hz(
            audio_input,
            sr=sr,
            fmin_hz=fmin_hz,
            fmax_hz=fmax_hz,
            expected_gender=expected_gender,
        )["p90_f0_hz"]
    )


def check_voice_pitch_qc(
    audio_input: Union[str, Path, np.ndarray],
    *,
    expected_gender: str = "",
    male_f0_max_hz: float = MALE_PITCH_GATE_MAX_HZ,
    female_f0_min_hz: float = FEMALE_PITCH_GATE_MIN_HZ,
    sr: int = 48000,
) -> Tuple[bool, str, float]:
    """
    Validate sentence/segment pitch using **P90 F0** for male voices (catching short
    high-pitched spikes that `median F0` misses) and voiced F0 floor for female voices.

    Returns `(ok, reason, p90_f0_hz)`.
    """
    exp_g = str(expected_gender or "").strip().lower()
    stats = estimate_f0_stats_hz(audio_input, sr=sr, expected_gender=exp_g)
    med_f0 = float(stats["median_f0_hz"])
    p90_f0 = float(stats["p90_f0_hz"])
    if exp_g == "male":
        eff_max = float(male_f0_max_hz or MALE_PITCH_GATE_MAX_HZ)
        if p90_f0 > eff_max:
            return (
                False,
                f"เสียงชายมีช่วงแหลมสูง (P90 F0={p90_f0:.1f}Hz > {eff_max:.1f}Hz, median={med_f0:.1f}Hz)",
                p90_f0,
            )
    elif exp_g == "female":
        eff_min = float(female_f0_min_hz or FEMALE_PITCH_GATE_MIN_HZ)
        if med_f0 > 0.0 and med_f0 < eff_min:
            return (
                False,
                f"เสียงหญิงหลุดต่ำเป็นชาย (median F0={med_f0:.1f}Hz < {eff_min:.1f}Hz, P90={p90_f0:.1f}Hz)",
                p90_f0,
            )
    return True, "OK", p90_f0



# ---------------------------------------------------------------------------
# 2. Per-Character Block TTS + Silence/Forced-Timestamp Slicer & Guardrail
# ---------------------------------------------------------------------------


def apply_edge_fades(
    arr: np.ndarray,
    fade_in_ms: float = 12.0,
    fade_out_ms: float = 20.0,
    sr: int = 48000,
) -> np.ndarray:
    """Apply smooth half-Hann fade-in/out to prevent clicks at slice boundaries."""
    out = np.asarray(arr, dtype=np.float32).copy()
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


def detect_silence_intervals(
    samples: np.ndarray,
    sr: int = 48000,
    *,
    min_silence_ms: float = 170.0,
    silence_thresh_db: float = -36.0,
    edge_guard_ms: float = 120.0,
) -> List[Tuple[int, int]]:
    """
    Detect strictly interior low-energy silence intervals `(start_sample, end_sample)`
    using 20ms overlapping RMS windows (10ms hop).
    """
    arr = np.asarray(samples, dtype=np.float32)
    total_n = len(arr)
    if total_n < int(sr * 0.35):
        return []

    win = max(64, int(sr * 0.020))
    hop = max(32, int(sr * 0.010))
    n_frames = max(1, (total_n - win) // hop + 1)
    if n_frames < 5:
        return []

    sq = arr.astype(np.float64) ** 2
    csum = np.concatenate(([0.0], np.cumsum(sq)))
    starts = np.arange(n_frames) * hop
    ends = np.minimum(total_n, starts + win)
    lengths = np.maximum(1, ends - starts)
    rms = np.sqrt(np.maximum(0.0, csum[ends] - csum[starts]) / lengths)

    ref_rms = float(np.percentile(rms, 95)) if len(rms) else 0.0
    if ref_rms < 1e-5:
        return []

    abs_thresh = 10.0 ** (float(silence_thresh_db) / 20.0)
    thresh = max(abs_thresh, ref_rms * 0.06)
    is_silent = rms < thresh

    # Find first and last voiced frame so leading/trailing silence is excluded
    voiced_idx = np.flatnonzero(~is_silent)
    if len(voiced_idx) < 2:
        return []
    first_v = int(voiced_idx[0])
    last_v = int(voiced_idx[-1])

    min_sil_frames = max(2, int(math.ceil((min_silence_ms / 1000.0) * sr / hop)))
    edge_guard_samples = int(sr * edge_guard_ms / 1000.0)

    intervals: List[Tuple[int, int]] = []
    run_start: Optional[int] = None
    for fi in range(first_v, last_v + 1):
        if is_silent[fi]:
            if run_start is None:
                run_start = fi
        else:
            if run_start is not None:
                run_len = fi - run_start
                if run_len >= min_sil_frames:
                    s_samp = int(run_start * hop)
                    e_samp = min(total_n, int(fi * hop + win // 2))
                    if s_samp >= edge_guard_samples and (total_n - e_samp) >= edge_guard_samples:
                        intervals.append((s_samp, e_samp))
                run_start = None
    return intervals


def _select_best_silence_cuts_dp(
    silences: List[Tuple[int, int]],
    expected_cuts: List[int],
    total_n: int,
    min_seg_samples: int,
) -> Optional[List[int]]:
    """
    Monotonic DP selecting `K = len(expected_cuts)` distinct interior silence intervals
    from `M >= K` candidates minimizing timestamp deviation while rewarding longer pause breaks.
    """
    m = len(silences)
    k = len(expected_cuts)
    if k == 0:
        return []
    if m < k:
        return None

    mids = [(a + b) // 2 for a, b in silences]
    durs = [max(1, b - a) for a, b in silences]
    max_dur = float(max(durs))
    max_dev = max(float(total_n) * 0.28, float(min_seg_samples) * 3.0)

    inf = 1e18
    # dp[i][j] = best cost matching expected_cuts[0..i] ending at silence candidate j
    dp = [[inf] * m for _ in range(k)]
    parent = [[-1] * m for _ in range(k)]

    for j in range(m):
        if mids[j] < min_seg_samples:
            continue
        dev = abs(mids[j] - expected_cuts[0])
        if dev > max_dev:
            continue
        dur_bonus = (durs[j] / max_dur) * (total_n * 0.04)
        dp[0][j] = float(dev) - dur_bonus

    for i in range(1, k):
        for j in range(i, m):
            if total_n - mids[j] < min_seg_samples and i == k - 1:
                continue
            dev = abs(mids[j] - expected_cuts[i])
            if dev > max_dev:
                continue
            dur_bonus = (durs[j] / max_dur) * (total_n * 0.04)
            best_prev = inf
            best_p = -1
            for p in range(i - 1, j):
                if dp[i - 1][p] >= inf * 0.5:
                    continue
                if (mids[j] - mids[p]) < min_seg_samples:
                    continue
                cand = dp[i - 1][p] + float(dev) - dur_bonus
                if cand < best_prev:
                    best_prev = cand
                    best_p = p
            dp[i][j] = best_prev
            parent[i][j] = best_p

    best_end = -1
    best_cost = inf
    for j in range(k - 1, m):
        if (total_n - mids[j]) < min_seg_samples:
            continue
        if dp[k - 1][j] < best_cost:
            best_cost = dp[k - 1][j]
            best_end = j

    if best_end < 0 or best_cost >= inf * 0.5:
        return None

    chosen_idx: List[int] = []
    cur = best_end
    for i in range(k - 1, -1, -1):
        chosen_idx.append(cur)
        cur = parent[i][cur]
    chosen_idx.reverse()
    return [mids[idx] for idx in chosen_idx]


def slice_block_audio_to_cues(
    samples: np.ndarray,
    cue_texts: Sequence[str],
    sr: int = 48000,
    *,
    min_silence_ms: float = 170.0,
    silence_thresh_db: float = -36.0,
    min_seg_sec: float = 0.18,
    strict_exact: bool = False,
) -> Tuple[List[np.ndarray], Dict[str, Any]]:
    """
    Slice a coherent multi-cue speaker block take back into individual cue clips using
    silence detection + forced-timestamp DP matching.

    Returns `(clips, meta)` where `meta["matched"]` is True ONLY when `len(clips) == len(cue_texts)`
    with valid silence-aligned boundaries; otherwise `clips == []` and `meta["matched"] == False`
    so the caller triggers the per-speaker 3–4 line sub-block fallback guardrail.
    """
    arr = np.asarray(samples, dtype=np.float32)
    n_cues = len(cue_texts)
    if n_cues == 0:
        return [], {"matched": True, "method": "empty", "detected_segments": 0, "expected_cues": 0}
    if n_cues == 1:
        return [apply_edge_fades(arr, sr=sr)], {
            "matched": True,
            "method": "single",
            "detected_segments": 1,
            "expected_cues": 1,
        }

    total_n = len(arr)
    min_seg_samples = max(160, int(sr * min_seg_sec))
    silences = detect_silence_intervals(
        arr,
        sr=sr,
        min_silence_ms=min_silence_ms,
        silence_thresh_db=silence_thresh_db,
    )
    detected_segments = len(silences) + 1

    if detected_segments < n_cues:
        return [], {
            "matched": False,
            "method": "silence_count_mismatch",
            "detected_segments": detected_segments,
            "expected_cues": n_cues,
        }

    if detected_segments == n_cues:
        cut_points = [0] + [(a + b) // 2 for a, b in silences] + [total_n]
        method = "silence_exact"
    else:
        if strict_exact:
            return [], {
                "matched": False,
                "method": "silence_count_mismatch",
                "detected_segments": detected_segments,
                "expected_cues": n_cues,
            }
        weights = [max(4, len(re.sub(r"\s+", "", str(t or "")))) for t in cue_texts]
        tot_w = float(sum(weights))
        expected_cuts: List[int] = []
        cum = 0.0
        for w in weights[:-1]:
            cum += w
            expected_cuts.append(int(round(total_n * (cum / tot_w))))
        dp_cuts = _select_best_silence_cuts_dp(silences, expected_cuts, total_n, min_seg_samples)
        if dp_cuts is None or len(dp_cuts) != n_cues - 1:
            return [], {
                "matched": False,
                "method": "timestamp_dp_mismatch",
                "detected_segments": detected_segments,
                "expected_cues": n_cues,
            }
        cut_points = [0] + dp_cuts + [total_n]
        method = "silence_dp_timestamp"

    clips: List[np.ndarray] = []
    for a, b in zip(cut_points[:-1], cut_points[1:]):
        if b - a < min_seg_samples:
            return [], {
                "matched": False,
                "method": "segment_too_short",
                "detected_segments": detected_segments,
                "expected_cues": n_cues,
            }
        seg = arr[a:b]
        # Trim outer dead silence of each cue gently while keeping natural breath tail
        seg_rms = float(np.sqrt(np.mean(seg * seg) + 1e-12))
        if seg_rms < 1e-4:
            return [], {
                "matched": False,
                "method": "silent_segment",
                "detected_segments": detected_segments,
                "expected_cues": n_cues,
            }
        clips.append(apply_edge_fades(seg, fade_in_ms=10.0, fade_out_ms=18.0, sr=sr))

    return clips, {
        "matched": len(clips) == n_cues,
        "method": method,
        "detected_segments": detected_segments,
        "expected_cues": n_cues,
    }


def force_slice_audio_by_timestamps(
    samples: np.ndarray,
    cue_texts: Sequence[str],
    sr: int = 48000,
) -> List[np.ndarray]:
    """
    Guaranteed non-crashing forced-timestamp RMS-valley slicer.
    Splits `samples` into exactly `len(cue_texts)` clips proportional to character weight,
    snapping each boundary to the lowest-energy RMS valley within ±0.35s.
    """
    arr = np.asarray(samples, dtype=np.float32)
    n_lines = len(cue_texts)
    if n_lines <= 0:
        return []
    if n_lines == 1:
        return [apply_edge_fades(arr, fade_in_ms=10.0, fade_out_ms=18.0, sr=sr)]

    total_n = len(arr)
    if total_n < max(sr // 4, n_lines * 160):
        step = max(1, total_n // n_lines)
        return [
            apply_edge_fades(arr[i * step : (total_n if i == n_lines - 1 else (i + 1) * step)], sr=sr)
            for i in range(n_lines)
        ]

    weights = [max(4, len(re.sub(r"\s+", "", str(t or "")))) for t in cue_texts]
    tot_w = float(sum(weights))
    cuts: List[int] = [0]
    cum_w = 0.0
    win = max(64, int(sr * 0.025))
    search_rad = int(sr * 0.35)

    for i in range(n_lines - 1):
        cum_w += weights[i]
        target = int(round(total_n * (cum_w / tot_w)))
        min_pos = cuts[-1] + max(int(sr * 0.16), win * 2)
        max_pos = total_n - max(int(sr * 0.16), win * 2) * (n_lines - 1 - i)
        if min_pos >= max_pos:
            cuts.append(max(cuts[-1] + 1, min(total_n - 1, target)))
            continue
        lo = max(min_pos, target - search_rad)
        hi = min(max_pos, target + search_rad)
        best_pos = max(min_pos, min(max_pos, target))
        if hi > lo + win:
            seg = arr[lo:hi]
            sq = seg.astype(np.float64) ** 2
            csum = np.concatenate(([0.0], np.cumsum(sq)))
            energies = csum[win:] - csum[:-win]
            if len(energies) > 0:
                best_pos = lo + int(np.argmin(energies)) + win // 2
        cuts.append(best_pos)
    cuts.append(total_n)

    return [
        apply_edge_fades(arr[a:b], fade_in_ms=10.0, fade_out_ms=18.0, sr=sr)
        for a, b in zip(cuts[:-1], cuts[1:])
    ]


def _chunk_cues_by_limits(
    cues: Sequence[Dict[str, Any]],
    max_cues: int,
    max_chars: int,
) -> List[List[Dict[str, Any]]]:
    """Partition cues into coherent chunks respecting both cue-count and character caps."""
    chunks: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    cur_chars = 0
    for c in cues:
        txt = str(c.get("tts_text") or c.get("text") or "").strip()
        clen = len(txt)
        if cur and (
            (max_cues > 0 and len(cur) >= max_cues)
            or (max_chars > 0 and cur_chars + clen + 2 > max_chars)
        ):
            chunks.append(cur)
            cur = [c]
            cur_chars = clen
        else:
            cur.append(c)
            cur_chars += clen + (2 if cur_chars else 0)
    if cur:
        chunks.append(cur)
    return chunks


def synthesize_speaker_block_with_fallback(
    cues: Sequence[Dict[str, Any]],
    synth_fn: Callable[[str, List[Dict[str, Any]]], Tuple[np.ndarray, str]],
    *,
    speaker: str = "narrator",
    sr: int = 48000,
    sub_block_size: int = DEFAULT_SUB_BLOCK_SIZE,
    max_block_cues: int = DEFAULT_MAX_BLOCK_CUES,
    max_block_chars: int = DEFAULT_MAX_BLOCK_CHARS,
    cue_break: str = BLOCK_CUE_BREAK,
    slice_fn: Optional[Callable[[np.ndarray, Sequence[str], int], Tuple[List[np.ndarray], Dict[str, Any]]]] = None,
) -> Tuple[List[Tuple[np.ndarray, str]], Dict[str, Any]]:
    """
    Synthesize all cues for a single speaker in a chapter using `PER_CHAR_BLOCK` mode:
    1. Joins the speaker's cues with explicit pause breaks (`cue_break`) into coherent block take(s).
    2. Slices the block audio back to individual cue clips via silence/forced-timestamp matching.
    3. **Guardrail**: if sliced segment count != expected cue count for this speaker, automatically
       falls back for *ONLY this speaker* to 3–4 line sub-blocks (`sub_block_size`, clamped 3..4)
       with guaranteed non-crashing RMS-valley fallback inside sub-blocks (never hard-crashes).
    """
    cue_list = list(cues)
    n_total = len(cue_list)
    if n_total == 0:
        return [], {
            "speaker": speaker,
            "cue_count": 0,
            "api_calls": 0,
            "fallback_triggered": False,
            "fallback_reason": "",
            "sub_blocks_used": 0,
        }

    eff_sub_size = max(3, min(4, int(sub_block_size or DEFAULT_SUB_BLOCK_SIZE)))
    eff_slicer = slice_fn or (lambda arr, txts, rate: slice_block_audio_to_cues(arr, txts, sr=rate))

    if n_total == 1:
        txt = str(cue_list[0].get("text") or cue_list[0].get("tts_text") or "").strip()
        samples, engine = synth_fn(txt, cue_list)
        return [(samples, engine)], {
            "speaker": speaker,
            "cue_count": 1,
            "api_calls": 1,
            "fallback_triggered": False,
            "fallback_reason": "",
            "sub_blocks_used": 0,
        }

    blocks = _chunk_cues_by_limits(cue_list, max_cues=max_block_cues, max_chars=max_block_chars)
    results: List[Tuple[np.ndarray, str]] = []
    api_calls = 0
    fallback_triggered = False
    fallback_reasons: List[str] = []
    sub_blocks_used = 0

    for blk in blocks:
        blk_texts = [str(c.get("text") or "").strip() for c in blk]
        blk_tts_texts = [str(c.get("tts_text") or c.get("text") or "").strip() for c in blk]
        if len(blk) == 1:
            samples, engine = synth_fn(blk_texts[0], blk)
            api_calls += 1
            results.append((samples, engine))
            continue

        joined_text = cue_break.join(blk_texts)
        try:
            blk_samples, blk_engine = synth_fn(joined_text, blk)
            api_calls += 1
            sliced, meta = eff_slicer(blk_samples, blk_tts_texts, sr)
        except Exception as ex:
            sliced = []
            meta = {"matched": False, "method": f"synth_error:{str(ex)[:60]}", "detected_segments": 0, "expected_cues": len(blk)}
            blk_samples = np.zeros(0, dtype=np.float32)
            blk_engine = "fallback"

        if meta.get("matched") and len(sliced) == len(blk):
            for seg in sliced:
                results.append((seg, blk_engine))
            continue

        # Guardrail: mismatch for THIS speaker only -> fall back to 3-4 line sub-blocks (never hard-crash)
        fallback_triggered = True
        reason = (
            f"{meta.get('method', 'mismatch')}"
            f"(detected={meta.get('detected_segments', len(sliced))} != expected={len(blk)})"
        )
        fallback_reasons.append(reason)
        print(
            f"  ⚠️ [PER_CHAR_BLOCK Guardrail] speaker='{speaker}' {reason} -> falling back ONLY this speaker to {eff_sub_size}-line sub-blocks",
            flush=True,
        )

        # If the block was already <= eff_sub_size and we already have usable audio, force-slice cleanly
        if len(blk) <= eff_sub_size and len(blk_samples) > int(sr * 0.25):
            forced = force_slice_audio_by_timestamps(blk_samples, blk_tts_texts, sr=sr)
            sub_blocks_used += 1
            for seg in forced:
                results.append((seg, blk_engine))
            continue

        # If the block was already <= eff_sub_size and synth_fn itself failed (e.g. QC duration reject),
        # fall back to individual cue synthesis for this speaker rather than retrying the identical block.
        if len(blk) <= eff_sub_size:
            sub_blocks_used += len(blk)
            for single_cue in blk:
                s_txt = str(single_cue.get("text") or "").strip()
                s_arr, s_eng = synth_fn(s_txt, [single_cue])
                api_calls += 1
                results.append((s_arr, s_eng))
            continue

        for start_i in range(0, len(blk), eff_sub_size):
            sub_blk = blk[start_i : start_i + eff_sub_size]
            sub_texts = [str(c.get("text") or "").strip() for c in sub_blk]
            sub_tts_texts = [str(c.get("tts_text") or c.get("text") or "").strip() for c in sub_blk]
            sub_blocks_used += 1
            if len(sub_blk) == 1:
                s_arr, s_eng = synth_fn(sub_texts[0], sub_blk)
                api_calls += 1
                results.append((s_arr, s_eng))
                continue
            sub_joined = cue_break.join(sub_texts)
            try:
                sub_samples, sub_engine = synth_fn(sub_joined, sub_blk)
                api_calls += 1
            except Exception:
                # Sub-block failed QC/API -> synthesize each cue individually (never hard-crash)
                for single_cue in sub_blk:
                    s_txt = str(single_cue.get("text") or "").strip()
                    s_arr, s_eng = synth_fn(s_txt, [single_cue])
                    api_calls += 1
                    results.append((s_arr, s_eng))
                continue
            sub_sliced, sub_meta = eff_slicer(sub_samples, sub_tts_texts, sr)
            if sub_meta.get("matched") and len(sub_sliced) == len(sub_blk):
                for seg in sub_sliced:
                    results.append((seg, sub_engine))
            else:
                # Guaranteed non-crashing RMS-valley forced-timestamp slice on the 3-4 line sub-block
                forced = force_slice_audio_by_timestamps(sub_samples, sub_tts_texts, sr=sr)
                for seg in forced:
                    results.append((seg, sub_engine))

    return results, {
        "speaker": speaker,
        "cue_count": n_total,
        "api_calls": api_calls,
        "fallback_triggered": fallback_triggered,
        "fallback_reason": "; ".join(fallback_reasons),
        "sub_blocks_used": sub_blocks_used,
    }


# ---------------------------------------------------------------------------
# 3. Thai Word-Boundary Subtitle Wrapper & Non-Truncating Card Titles
# ---------------------------------------------------------------------------

# Zero-width Thai combining vowels & tone marks (do not consume horizontal glyph advance)
_THAI_ZERO_WIDTH_CHARS = frozenset(
    "\u0E31\u0E34\u0E35\u0E36\u0E37\u0E38\u0E39\u0E3A"
    "\u0E47\u0E48\u0E49\u0E4A\u0E4B\u0E4C\u0E4D\u0E4E"
)
_THAI_LEADING_VOWELS = frozenset("เแโใไ")
_THAI_CLUSTER_FIRST = frozenset("กขคตปผฝพฟบสหอ")
_THAI_CLUSTER_SECOND = frozenset("รลว")
_THAI_COMBINING_RE = re.compile(r"^[\u0E30-\u0E3A\u0E47-\u0E4E]+$")
_THAI_CHAR_RE = re.compile(r"[\u0E00-\u0E7F]")

# Atomic Thai compounds, loanwords & series terms that MUST NEVER be split mid-word
PROTECTED_THAI_UNITS: Tuple[str, ...] = tuple(
    sorted(
        {
            # Business / modern drama loanwords (explicitly fixes `ยอดพ / รีออเดอร์`!)
            "ยอดพรีออเดอร์",
            "พรีออเดอร์",
            "ออเดอร์",
            "ออร์เดอร์",
            "เดลิเวอรี่",
            "พาร์ทเนอร์",
            "มาร์เก็ตติ้ง",
            "แฟรนไชส์",
            "โปรโมชั่น",
            "สต็อกสินค้า",
            "สต็อก",
            "คอนเทนต์",
            "อินฟลูเอนเซอร์",
            "รีวิว",
            "ออนไลน์",
            "ออฟไลน์",
            "ไลฟ์สด",
            "สตรีมมิ่ง",
            "ดราม่า",
            "เพนต์เฮาส์",
            "สปอตไลต์",
            "คอลเซ็นเตอร์",
            "โปรเจกต์",
            "แพลตฟอร์ม",
            "แบรนด์",
            "ครีเอเตอร์",
            "ซูเปอร์มาร์เก็ต",
            "แคชเชียร์",
            "อีคอมเมิร์ซ",
            "ซัพพลายเออร์",
            "พรีเซนต์",
            "พรีเมียม",
            "พรีเมี่ยม",
            "คอมเมนต์",
            "คอมเม้นต์",
            "เปอร์เซ็นต์",
            # Exam / school drama terms
            "TGAT/TPAT",
            "A-Level",
            "O-NET",
            "TGAT",
            "TPAT",
            "TCAS",
            "ทีแกท",
            "ทีแพท",
            "ทีแกต",
            "ทีแพต",
            "ทีแคส",
            "เอเลเวล",
            "ม.6",
            "ม.5",
            "ม.4",
            "ครูสมชาย",
            "ครู สมชาย",
            "อาจารย์สมชาย",
            "พี่เมย์",
            "พี่พีท",
            "ไอ้ต้น",
            "แม่พีท",
            "น้องเมย์",
            "สามสิบวัน",
            "สามสิบ",
            "ยี่สิบ",
            "สี่สิบ",
            "ห้าสิบ",
            "หกสิบ",
            "เจ็ดสิบ",
            "แปดสิบ",
            "เก้าสิบ",
            "แดงเถือก",
            "โดนแดด",
            "โดน แดด",
            "ห้องสอบ",
            "ห้องเรียน",
            "โต๊ะเรียน",
            "กระดาษคำตอบ",
            "ข้อสอบ",
            "คะแนนสอบ",
            "ป้ายแขวน",
            "ย้อนเวลา",
            "ปฏิทิน",
            "อนาคต",
            "ความฝัน",
            "ตั้งใจ",
            "สอบติด",
            "สอบตก",
            "เพื่อนสนิท",
            "นักเรียน",
            "โรงเรียน",
            "มหาวิทยาลัย",
            "ตารางอ่านหนังสือ",
            "สมุดโน้ต",
            "หน้าต่าง",
            "แสงแดด",
            "วันแรก",
            "วันสุดท้าย",
            "ทั้งห้อง",
            "ทุกคน",
            "ทั้งที่วินาทีก่อน",
            "วินาทีก่อน",
            "นี่หว่า",
            "แคลคูลัส",
            "ชีตสรุป",
            "ชีทสรุป",
        },
        key=len,
        reverse=True,
    )
)

_THAI_NUMBER_WORDS_PATTERN = (
    r"(?:ศูนย์|หนึ่ง|เอ็ด|สอง|ยี่|สาม|สี่|ห้า|หก|เจ็ด|แปด|เก้า|สิบ|ร้อย|พัน|หมื่น|แสน|ล้าน|ครึ่ง)"
)
_THAI_QUANTITY_UNITS_PATTERN = (
    r"(?:ชุด|บาท|คน|วัน|คืน|ชั่วโมง|นาที|วินาที|เดือน|ปี|ครั้ง|รอบ|ชิ้น|อัน|ใบ|เล่ม|หน้า|ข้อ|คะแนน|"
    r"เปอร์เซ็นต์|กล่อง|ถุง|ขวด|แก้ว|จาน|ชาม|เม็ด|ตัว|คัน|หลัง|ห้อง|ชั้น|เมตร|กิโลกรัม|กิโล|กรัม|ลิตร|ตารางเมตร|ไร่)"
)
# Atomic Thai number + optional unit/classifier phrases (e.g. `ร้อยสี่สิบชุด`, `สองร้อยบาท`, `140 ชุด`)
_THAI_NUMBER_PHRASE_PATTERN = (
    rf"{_THAI_NUMBER_WORDS_PATTERN}{{2,}}(?:\s*{_THAI_QUANTITY_UNITS_PATTERN})?"
    rf"|{_THAI_NUMBER_WORDS_PATTERN}\s*{_THAI_QUANTITY_UNITS_PATTERN}"
    rf"|[0-9๐-๙]+(?:[.,/][0-9๐-๙]+)*(?:\s*{_THAI_QUANTITY_UNITS_PATTERN})?"
)

_PROTECTED_UNIT_RE = re.compile(
    "("
    + _THAI_NUMBER_PHRASE_PATTERN
    + "|"
    + "|".join(re.escape(u) for u in PROTECTED_THAI_UNITS)
    + r"|[A-Za-z0-9][A-Za-z0-9/._-]*"
    + ")"
)

_THAI_NON_BREAK_PREFIXES = frozenset(
    {
        "ครู",
        "อาจารย์",
        "พี่",
        "น้อง",
        "คุณ",
        "แม่",
        "พ่อ",
        "ไอ้",
        "เจ๊",
        "เฮีย",
        "โดน",
        "ถูก",
        "ความ",
        "การ",
        "ที่",
        "ทั้ง",
        "ทั้งที่",
        "สาม",
        "ยี่",
        "สี่",
        "ห้า",
        "หก",
        "เจ็ด",
        "แปด",
        "เก้า",
        "ไม่",
        "ยัง",
        "กำลัง",
        "ต้อง",
        "อยาก",
        "เคย",
    }
)

_THAI_CLAUSE_STARTERS: Tuple[str, ...] = (
    "เพราะว่า",
    "สำหรับ",
    "เหมือน",
    "แต่ว่า",
    "ทั้งที่",
    "ตั้งแต่",
    "จนถึง",
    "ก่อนที่",
    "หลังจาก",
    "ระหว่าง",
    "เพราะ",
    "เมื่อ",
    "ถ้า",
    "แต่",
    "และ",
    "หรือ",
    "เพื่อ",
    "จาก",
    "กับ",
    "ของ",
    "ใน",
    "ที่",
    "ว่า",
    "ให้",
    "จะ",
    "ก็",
    "แล้ว",
    "อยู่",
    "เป็น",
    "มี",
    "ตอน",
    "จน",
    "เลย",
    "จึง",
    "คือ",
    "ด้วย",
    "ไป",
    "มา",
)

# Thai syllable-boundary regex used as fallback when pythainlp is absent
_THAI_SYLLABLE_RE = re.compile(
    r"[เแโใไ]?[ก-ฮ](?:[รลว](?=[\u0E31\u0E34-\u0E3A\u0E47-\u0E4Eาำะ]))?"
    r"[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]*[ะาำ]?[\u0E47-\u0E4E]?"
    r"(?:[ก-ฮ](?![ะาำ\u0E31\u0E34-\u0E3A\u0E47-\u0E4E])(?![ก-ฮ][\u0E31\u0E34-\u0E3A]))?"
)

_UNSET = object()


def measure_thai_visual_width(text: str) -> float:
    """
    Estimate rendered horizontal column width for Thai + Latin text.
    Combining Thai vowels/tone marks (`\u0E31`, `\u0E34-\u0E3A`, `\u0E47-\u0E4E`) have 0.0 advance width.
    """
    w = 0.0
    for ch in str(text or ""):
        if ch in _THAI_ZERO_WIDTH_CHARS:
            continue
        if ch.isspace():
            w += 0.45
        elif "\u0E00" <= ch <= "\u0E7F":
            w += 1.0
        elif ch.isascii():
            w += 0.68
        else:
            w += 1.0
    return round(w, 2)


def _split_thai_syllable_word_fallback(span: str) -> List[str]:
    """
    Thai syllable + clause word-boundary splitter used when `pythainlp` is unavailable.
    Never splits inside a leading-vowel syllable or consonant cluster.
    """
    if not span:
        return []
    parts: List[str] = []
    for chunk in re.findall(r"\s+|\S+", span):
        if chunk.isspace() or len(chunk) <= 8 or not _THAI_CHAR_RE.search(chunk):
            parts.append(chunk)
            continue

        # 1) First try clause-starter boundaries (cleanest natural Thai phrasing)
        n = len(chunk)
        cut_points: List[int] = [0]
        i = 3
        while i < n - 2:
            matched_starter = False
            for st in _THAI_CLAUSE_STARTERS:
                if chunk.startswith(st, i):
                    prev_seg = chunk[cut_points[-1] : i]
                    if (
                        prev_seg
                        and prev_seg not in _THAI_NON_BREAK_PREFIXES
                        and not prev_seg.endswith(("ที่", "โดน", "ครู", "สาม", "ความ", "การ"))
                        and prev_seg[-1] not in _THAI_LEADING_VOWELS
                        and not (prev_seg[-1] in _THAI_CLUSTER_FIRST and chunk[i] in _THAI_CLUSTER_SECOND)
                    ):
                        cut_points.append(i)
                        i += max(len(st), 3)
                        matched_starter = True
                        break
            if not matched_starter:
                i += 1
        cut_points.append(n)
        for a, b in zip(cut_points, cut_points[1:]):
            seg = chunk[a:b]
            if not seg:
                continue
            # 2) If a segment is still very long (> 16 chars), break cleanly on Thai syllable boundaries
            if len(seg) > 16 and _THAI_CHAR_RE.search(seg):
                syls = [m.group(0) for m in _THAI_SYLLABLE_RE.finditer(seg)]
                if "".join(syls) == seg and len(syls) >= 2:
                    # Group syllables into 2-3 syllable chunks so we never emit tiny 1-char fragments
                    acc = ""
                    for syl in syls:
                        if acc and len(acc) + len(syl) > 10:
                            parts.append(acc)
                            acc = syl
                        else:
                            acc += syl
                    if acc:
                        parts.append(acc)
                    continue
            parts.append(seg)
    return parts


def tokenize_thai_words_safe(
    text: str,
    *,
    tokenize_fn: Any = _UNSET,
) -> List[str]:
    """
    Tokenize Thai subtitle/title text into indivisible word/phrase units:
    - Protects loanwords/compounds (`ยอดพรีออเดอร์`, `พรีออเดอร์`, `TGAT/TPAT`, `ครูสมชาย`, etc.)
    - Uses `pythainlp.word_tokenize(engine="newmm")` when available, else Thai syllable/clause fallback
    - **Critical cluster fix**: lone initial Thai consonants before `ร/ล/ว` clusters (e.g. `พ` + `รี` -> `พรี`)
      and leading vowels (`เ แ โ ใ ไ`) merge FORWARD, NEVER backward onto the preceding word!
    - Combining marks (`\u0E30-\u0E3A`, `\u0E47-\u0E4E`) merge BACKWARD onto the preceding syllable.
    """
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return []

    tok_fn = _pythainlp_word_tokenize if tokenize_fn is _UNSET else tokenize_fn

    raw_tokens: List[str] = []
    pos = 0
    for m in _PROTECTED_UNIT_RE.finditer(clean):
        if m.start() > pos:
            sub = clean[pos : m.start()]
            if tok_fn is not None:
                raw_tokens.extend(tok_fn(sub, engine="newmm", keep_whitespace=True))
            else:
                raw_tokens.extend(_split_thai_syllable_word_fallback(sub))
        raw_tokens.append(m.group(0))
        pos = m.end()
    if pos < len(clean):
        sub = clean[pos:]
        if tok_fn is not None:
            raw_tokens.extend(tok_fn(sub, engine="newmm", keep_whitespace=True))
        else:
            raw_tokens.extend(_split_thai_syllable_word_fallback(sub))

    # Forward-merge leading vowels & lone cluster-initial consonants (fixes `ยอด` + `พ` + `รี` -> `ยอด` + `พรี`!)
    raw_clean = [t for t in raw_tokens if t]
    fwd_merged: List[str] = []
    i = 0
    n_raw = len(raw_clean)
    while i < n_raw:
        tok = raw_clean[i]
        if tok.isspace():
            fwd_merged.append(" ")
            i += 1
            continue
        if i + 1 < n_raw and not raw_clean[i + 1].isspace():
            nxt = raw_clean[i + 1]
            is_leading_vowel = len(tok) == 1 and tok in _THAI_LEADING_VOWELS
            is_cluster_head = (
                len(tok) == 1
                and tok in _THAI_CLUSTER_FIRST
                and len(nxt) >= 1
                and (nxt[0] in _THAI_CLUSTER_SECOND or _THAI_COMBINING_RE.match(nxt[0]) is not None)
            )
            if is_leading_vowel or is_cluster_head:
                raw_clean[i + 1] = tok + nxt
                i += 1
                continue
        fwd_merged.append(tok)
        i += 1

    # Merge dangling combining marks or lone non-cluster Thai fragments cleanly
    merged_frags: List[str] = []
    for idx_f, tok in enumerate(fwd_merged):
        if not tok:
            continue
        if tok.isspace():
            merged_frags.append(" ")
            continue
        is_combining = _THAI_COMBINING_RE.match(tok) is not None
        is_tiny_thai = len(tok) == 1 and _THAI_CHAR_RE.match(tok) is not None and tok not in ("ณ", "ๆ", "ฯ")
        if is_combining and merged_frags and not merged_frags[-1].isspace():
            merged_frags[-1] += tok
        elif is_tiny_thai:
            # Prefer merging backward ONLY if not a cluster starter; if preceding is space, keep forward
            if merged_frags and not merged_frags[-1].isspace():
                merged_frags[-1] += tok
            elif idx_f + 1 < len(fwd_merged) and not fwd_merged[idx_f + 1].isspace():
                fwd_merged[idx_f + 1] = tok + fwd_merged[idx_f + 1]
            else:
                merged_frags.append(tok)
        else:
            merged_frags.append(tok)

    # Bind tight non-breaking prefixes (`ครู`, `โดน`, `สาม`, `ทั้งที่`, etc.) to their following word
    units: List[str] = []
    idx = 0
    n = len(merged_frags)
    while idx < n:
        cur = merged_frags[idx]
        if cur.isspace():
            if units and not units[-1].endswith(" "):
                units[-1] += " "
            idx += 1
            continue
        while cur in _THAI_NON_BREAK_PREFIXES and idx + 1 < n:
            if not merged_frags[idx + 1].isspace():
                cur = cur + merged_frags[idx + 1]
                idx += 1
            elif (
                idx + 2 < n
                and not merged_frags[idx + 2].isspace()
                and cur in ("ครู", "อาจารย์", "พี่", "น้อง", "แม่", "พ่อ", "โดน", "ถูก", "เจ๊", "เฮีย")
            ):
                cur = cur + " " + merged_frags[idx + 2]
                idx += 2
            else:
                break
        units.append(cur)
        idx += 1

    return [u for u in units if u.strip()]


# Explicit dangling Thai conjunctions/prepositions/modifiers that must never end a non-final line or cue.
DANGLING_CUE_ENDINGS: Tuple[str, ...] = tuple(
    sorted(
        {
            "กำลังจะ",
            "ที่จะ",
            "เพราะว่า",
            "แต่ว่า",
            "แต่วัด",
            "เดี๋ยว",
            "เกือบ",
            "เพราะ",
            "แต่",
            "และ",
            "ที่",
            "ว่า",
            "กับ",
            "ของ",
            "หรือ",
            "เพื่อ",
            "จาก",
            "เป็น",
            "ไม่",
            "ได้",
            "จะ",
            "ซึ่ง",
            "ถ้า",
            "เมื่อ",
            "จน",
            "โดย",
            "ตาม",
            "ใน",
        },
        key=len,
        reverse=True,
    )
)

_SAFE_COMPOUND_SUFFIXES: Tuple[str, ...] = (
    "หน้าที่",
    "พื้นที่",
    "สถานที่",
    "แผนที่",
    "เต็มที่",
    "เข้าที่",
    "ถูกที่",
    "ทุกที่",
    "บางที่",
    "ที่นี่",
    "ที่นั่น",
    "ที่ไหน",
    "รายได้",
    "ให้ได้",
    "ไม่ได้",
    "จำได้",
    "ทำได้",
    "อยู่ได้",
    "รอดได้",
    "ใจเย็น",
    "จำเป็น",
    "ไม่เป็น",
    "ทำเป็น",
    "ดูเป็น",
    "ข้าวของ",
    "เจ้าของ",
    "สิ่งของ",
    "ผู้ปกครอง",
    "เข้าใจ",
    "ภายใน",
)


def _load_orphan_guards() -> Tuple[Optional[Callable], Optional[Callable]]:
    try:
        from scripts.thai_tts_normalizer import (
            ends_with_thai_orphan_word,
            rebalance_thai_subtitle_orphans,
        )
        return ends_with_thai_orphan_word, rebalance_thai_subtitle_orphans
    except Exception:
        try:
            from thai_tts_normalizer import (
                ends_with_thai_orphan_word,
                rebalance_thai_subtitle_orphans,
            )
            return ends_with_thai_orphan_word, rebalance_thai_subtitle_orphans
        except Exception:
            return None, None


def ends_with_dangling_thai_word(chunk: str, *, tokenize_fn: Any = _UNSET) -> Optional[str]:
    """
    Return the dangling conjunction/preposition/modifier ending ``chunk`` (e.g.
    ``แต่วัด``, ``เดี๋ยว``, ``เกือบ``, ``แต่``, ``และ``, ``เพราะ``, ``ที่``, ``ว่า``, ``กับ``, ``ของ``),
    or ``None`` if the chunk ends cleanly.
    """
    s = str(chunk or "").rstrip()
    if not s:
        return None

    # 1. Exact whitespace-separated trailing dangling word (highest confidence).
    for w in DANGLING_CUE_ENDINGS:
        if s == w or s.endswith(" " + w):
            return w

    # 2. Explicit multi-character phrase endings that must never dangle (e.g. `แต่วัด`).
    for w in ("กำลังจะ", "ที่จะ", "เพราะว่า", "แต่ว่า", "แต่วัด", "เดี๋ยว", "เกือบ"):
        if s.endswith(w):
            return w

    # 3. Avoid slicing inside recognized compound nouns/verbs (e.g. `หน้าที่`, `เจ้าของ`, `ไม่ได้`).
    for safe_word in _SAFE_COMPOUND_SUFFIXES:
        if s.endswith(safe_word):
            return None

    # 4. Delegate to shared orphan guard if available (handles pythainlp boundary checks).
    ends_with_orphan, _ = _load_orphan_guards()
    if ends_with_orphan is not None:
        hit = ends_with_orphan(s)
        if hit:
            return hit

    # 5. Token-boundary check via pythainlp / fallback for extended dangling words (`เพราะ`, `หรือ`, etc.).
    tok_fn = _pythainlp_word_tokenize if tokenize_fn is _UNSET else tokenize_fn
    if tok_fn is not None:
        try:
            toks = [t for t in tok_fn(s, engine="newmm", keep_whitespace=True) if t and not t.isspace()]
            if toks:
                if len(toks) >= 2 and (toks[-2] + toks[-1]) in DANGLING_CUE_ENDINGS:
                    return toks[-2] + toks[-1]
                if toks[-1] in DANGLING_CUE_ENDINGS:
                    return toks[-1]
                return None
        except Exception:
            pass

    for w in DANGLING_CUE_ENDINGS:
        if s.endswith(w) and len(s) > len(w):
            prev_ch = s[-len(w) - 1]
            if prev_ch in _THAI_LEADING_VOWELS:
                continue
            return w
    return None


def _join_dangling_with_next(dangling: str, nxt: str) -> str:
    nxt_clean = str(nxt or "").lstrip()
    if not nxt_clean:
        return dangling
    if re.match(r"^[A-Za-z0-9]", nxt_clean):
        return f"{dangling} {nxt_clean}"
    return f"{dangling}{nxt_clean}"


def rebalance_dangling_thai_cues(
    chunks: Sequence[str],
    max_chars: int = 44,
    *,
    tokenize_fn: Any = _UNSET,
) -> List[str]:
    """
    Move any dangling trailing conjunction/preposition/modifier (``แต่วัด``, ``เดี๋ยว``,
    ``เกือบ``, ``แต่``, ``และ``, ``เพราะ``, ``ที่``, ``ว่า``, ``กับ``, ``ของ``) from the end
    of a non-final line/cue to the start of the next line/cue.
    """
    out = [str(c or "").strip() for c in (chunks or []) if str(c or "").strip()]
    if len(out) <= 1:
        return out

    limit = max(20, int(max_chars))
    i = 0
    while i < len(out) - 1:
        moved = False
        for _ in range(4):
            cur = out[i]
            # Handle multi-line cues by inspecting the last visual line of the cue.
            if "\n" in cur:
                parts = cur.split("\n")
                last_line = parts[-1].rstrip()
                bad = ends_with_dangling_thai_word(last_line, tokenize_fn=tokenize_fn)
                if not bad:
                    break
                prefix = last_line[: len(last_line) - len(bad)].rstrip()
                if prefix:
                    parts[-1] = prefix
                    out[i] = "\n".join(parts)
                else:
                    parts.pop()
                    if parts:
                        out[i] = "\n".join(parts)
                    else:
                        out.pop(i)
                        out[i] = _join_dangling_with_next(bad, out[i])
                        moved = True
                        break
                out[i + 1] = _join_dangling_with_next(bad, out[i + 1])
                moved = True
            else:
                bad = ends_with_dangling_thai_word(cur, tokenize_fn=tokenize_fn)
                if not bad:
                    break
                prefix = cur[: len(cur) - len(bad)].rstrip()
                if not prefix:
                    out[i + 1] = _join_dangling_with_next(cur, out[i + 1])
                    out.pop(i)
                    moved = True
                    break
                out[i] = prefix
                out[i + 1] = _join_dangling_with_next(bad, out[i + 1])
                moved = True
        if i >= len(out) - 1:
            break
        if (
            moved
            and "\n" not in out[i]
            and len(out[i]) <= 4
            and i > 0
            and "\n" not in out[i - 1]
            and len(out[i - 1]) + 1 + len(out[i]) <= limit + 10
        ):
            out[i - 1] = f"{out[i - 1]} {out[i]}".strip()
            out.pop(i)
            continue
        i += 1
    return [c for c in out if c]


def split_thai_subtitle_lines(
    text: str,
    max_chars: int = 44,
    *,
    tokenize_fn: Any = _UNSET,
    use_visual_width: bool = False,
) -> List[str]:
    """
    Split Thai narration into balanced 1-line subtitle chunks strictly on Thai word boundaries:
    - Never splits mid-word or Thai numbers/quantities (e.g. keeps `ร้อยสี่สิบชุด` together)
    - Never leaves dangling conjunctions/prepositions/modifiers at the end of a non-final line
    - Supports both raw character budget (backward-compatible) and measured Thai visual width
    """
    clean = re.sub(r"[?!]{2,}", "", str(text or "").strip()).replace("?", "").replace("!", "")
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return []

    def _measure(s: str) -> float:
        return measure_thai_visual_width(s) if use_visual_width else float(len(s))

    if _measure(clean) <= float(max_chars):
        return [clean]

    units = tokenize_thai_words_safe(clean, tokenize_fn=tokenize_fn)
    if len(units) <= 1:
        return [clean]

    n = len(units)
    hard_cap = float(max_chars) + 6.0

    def _join_range(a: int, b: int) -> str:
        return "".join(units[a:b]).strip()

    ends_with_orphan, rebalance_orphans = _load_orphan_guards()

    inf = 10**12
    dp_cost: List[float] = [inf] * (n + 1)
    dp_next: List[int] = [n] * (n + 1)
    dp_cost[n] = 0.0
    target_ideal = max(14.0, float(max_chars) * 0.78)

    for i in range(n - 1, -1, -1):
        for j in range(i + 1, n + 1):
            seg = _join_range(i, j)
            seg_len = _measure(seg)
            if j > i + 1 and seg_len > hard_cap:
                break
            word_count = j - i
            is_last = j == n

            cost = 0.0
            if seg_len > float(max_chars):
                cost += (seg_len - float(max_chars)) ** 2 * 40.0 + 120.0
            else:
                diff = target_ideal - seg_len
                if diff > 0:
                    cost += (diff**2) * (1.2 if not is_last else 0.75)

            if not (i == 0 and is_last):
                if word_count == 1 and seg_len < 12:
                    cost += 2200.0
                elif seg_len < 8:
                    cost += 1400.0

            if not is_last:
                if ends_with_dangling_thai_word(seg, tokenize_fn=tokenize_fn) is not None:
                    cost += 9000.0
                elif ends_with_orphan is not None and ends_with_orphan(seg):
                    cost += 6500.0

            if not is_last and units[j - 1].endswith((" ", ",", "…")):
                cost -= 25.0

            total = cost + dp_cost[j]
            if total < dp_cost[i]:
                dp_cost[i] = total
                dp_next[i] = j

    lines: List[str] = []
    cur = 0
    while cur < n:
        nxt = dp_next[cur]
        if nxt <= cur:
            nxt = cur + 1
        seg = _join_range(cur, nxt)
        if seg:
            lines.append(seg)
        cur = nxt

    if len(lines) >= 2 and _measure(lines[-1]) <= 10.0 and _measure(lines[-2]) + 1.0 + _measure(lines[-1]) <= hard_cap:
        sep = "" if (lines[-2][-1:] in _THAI_NON_BREAK_PREFIXES) else " "
        lines[-2] = f"{lines[-2]}{sep}{lines[-1]}".strip()
        lines.pop()

    if rebalance_orphans is not None and len(lines) >= 2:
        lines = rebalance_orphans(lines, max_chars=int(max_chars)) or lines
    if len(lines) >= 2:
        lines = rebalance_dangling_thai_cues(lines, max_chars=int(max_chars), tokenize_fn=tokenize_fn)

    return lines


def wrap_thai_subtitle_lines(
    text: str,
    max_line_width: float = 34.0,
    max_lines: int = 2,
    *,
    tokenize_fn: Any = _UNSET,
) -> List[str]:
    """
    Wrap Thai subtitle text on strict word boundaries using measured visual width,
    returning a list of subtitle cue strings each capped at `max_lines` (default 2) lines
    joined by `\\n`. Never splits mid-word or Thai numbers/quantities (`ร้อยสี่สิบชุด`),
    and never leaves dangling trailing words (`แต่วัด`, `เดี๋ยว`, `เกือบ`, `แต่`, ...).
    """
    clean = re.sub(r"[?!]{2,}", "", str(text or "").strip()).replace("?", "").replace("!", "")
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return []

    eff_max_lines = max(1, int(max_lines))
    eff_width = max(14.0, float(max_line_width))

    if measure_thai_visual_width(clean) <= eff_width:
        return [clean]

    raw_lines = split_thai_subtitle_lines(
        clean,
        max_chars=int(round(eff_width)),
        tokenize_fn=tokenize_fn,
        use_visual_width=True,
    )
    if not raw_lines:
        return []

    cues: List[str] = []
    for i in range(0, len(raw_lines), eff_max_lines):
        group = raw_lines[i : i + eff_max_lines]
        cues.append("\n".join(group))
    if len(cues) >= 2:
        cues = rebalance_dangling_thai_cues(
            cues,
            max_chars=int(round(eff_width)),
            tokenize_fn=tokenize_fn,
        )
    return cues


def sync_subtitles_to_audio_durations(
    cues: Sequence[Dict[str, Any]],
    audio_durations_sec: Sequence[float],
    *,
    start_sec: float = 0.0,
    gap_sec: float = 0.0,
) -> List[Dict[str, Any]]:
    """
    Lock subtitle cue ``start_sec`` / ``end_sec`` timestamps directly to actual measured
    audio segment durations so cues never drift from spoken audio.

    - When ``len(cues) == len(audio_durations_sec)``: each cue is locked 1-to-1 to its
      measured segment duration (``end_sec = start_sec + measured_dur``).
    - When ``len(audio_durations_sec) == 1`` and ``len(cues) > 1``: distributes strictly
      across ``[start_sec, start_sec + measured_total]`` weighted by cue text length with
      zero cumulative drift (``cues[0].start_sec == start_sec``, ``cues[-1].end_sec == end``).
    """
    cue_list = [dict(c) for c in (cues or [])]
    durs = [max(0.0, float(d)) for d in (audio_durations_sec or [])]
    if not cue_list:
        return []
    if not durs:
        return cue_list

    cursor = float(start_sec)
    gap = max(0.0, float(gap_sec))
    out: List[Dict[str, Any]] = []

    if len(cue_list) == len(durs):
        for cue, dur in zip(cue_list, durs):
            c_start = cursor
            c_end = c_start + dur
            cue["start_sec"] = round(c_start, 3)
            cue["end_sec"] = round(c_end, 3)
            cue["duration_sec"] = round(dur, 3)
            out.append(cue)
            cursor = c_end + gap
        return out

    total_dur = sum(durs)
    line_end = float(start_sec) + total_dur
    weights = [
        max(1, len(re.sub(r"\s+", "", str(c.get("display_text") or c.get("text") or ""))))
        for c in cue_list
    ]
    total_w = float(sum(weights))
    for idx, (cue, w) in enumerate(zip(cue_list, weights)):
        c_start = cursor
        seg_dur = total_dur * (w / total_w)
        c_end = line_end if idx == len(cue_list) - 1 else c_start + seg_dur
        cue["start_sec"] = round(c_start, 3)
        cue["end_sec"] = round(c_end, 3)
        cue["duration_sec"] = round(c_end - c_start, 3)
        out.append(cue)
        cursor = c_end
    return out


def build_synced_subtitle_timeline(
    segments: Sequence[Dict[str, Any]],
    *,
    start_sec: float = 0.0,
    gap_sec: float = 0.0,
    sr: int = 48000,
) -> List[Dict[str, Any]]:
    """
    Build a drift-free subtitle timeline directly from audio segments. Each segment dict
    provides ``text`` (or ``display_text``) plus either ``samples`` (numpy array) or
    ``duration_sec`` (measured float).
    """
    cues: List[Dict[str, Any]] = []
    durs: List[float] = []
    for seg in segments or []:
        cue = dict(seg)
        cue.pop("samples", None)
        if "samples" in seg and seg["samples"] is not None:
            seg_sr = int(seg.get("sr") or sr or 48000)
            dur = len(seg["samples"]) / float(seg_sr)
        else:
            dur = max(0.0, float(seg.get("duration_sec") or 0.0))
        cues.append(cue)
        durs.append(dur)
    return sync_subtitles_to_audio_durations(cues, durs, start_sec=start_sec, gap_sec=gap_sec)


def wrap_thai_card_title(
    text: str,
    max_line_width: float = 18.0,
    max_lines: int = 2,
    *,
    base_font_px: int = 46,
    min_font_px: int = 26,
    tokenize_fn: Any = _UNSET,
) -> Dict[str, Any]:
    """
    Wrap a Thai card title cleanly on word boundaries (NEVER clipping mid-word or cutting with `[:N]`)
    and compute an auto-scaled font size so long titles always fit cleanly inside card containers.
    """
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return {"text": "", "lines": [], "font_px": int(base_font_px)}

    eff_width = max(10.0, float(max_line_width))
    eff_max_lines = max(1, int(max_lines))
    vis_w = measure_thai_visual_width(clean)

    if vis_w <= eff_width:
        return {"text": clean, "lines": [clean], "font_px": int(base_font_px)}

    # Scale font gently when text exceeds single-line budget or wraps past max_lines
    target_line_w = max(eff_width, math.ceil(vis_w / float(eff_max_lines)) + 1.5)
    wrapped_lines = split_thai_subtitle_lines(
        clean,
        max_chars=int(round(target_line_w)),
        tokenize_fn=tokenize_fn,
        use_visual_width=True,
    )
    if len(wrapped_lines) > eff_max_lines:
        # Merge surplus lines at word boundaries rather than truncating mid-word
        merged = list(wrapped_lines[: eff_max_lines - 1])
        merged.append(" ".join(wrapped_lines[eff_max_lines - 1 :]).strip())
        wrapped_lines = merged

    longest_w = max((measure_thai_visual_width(ln) for ln in wrapped_lines), default=vis_w)
    ratio = eff_width / max(eff_width, longest_w)
    line_penalty = 0.88 if len(wrapped_lines) >= 2 else 1.0
    font_px = max(int(min_font_px), min(int(base_font_px), int(round(base_font_px * ratio * line_penalty))))

    return {
        "text": "\n".join(wrapped_lines),
        "lines": wrapped_lines,
        "font_px": font_px,
    }


def trim_thai_phrase_word_safe(
    text: str,
    max_visual_width: float = 48.0,
    *,
    ellipsis: str = "…",
    tokenize_fn: Any = _UNSET,
) -> str:
    """
    Trim a long Thai subline strictly on word boundaries (never mid-word or leaving dangling marks).
    """
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean or measure_thai_visual_width(clean) <= float(max_visual_width):
        return clean

    units = tokenize_thai_words_safe(clean, tokenize_fn=tokenize_fn)
    if not units:
        return clean
    acc: List[str] = []
    cur_w = 0.0
    limit = max(8.0, float(max_visual_width) - 1.0)
    for u in units:
        uw = measure_thai_visual_width(u)
        if acc and (cur_w + uw) > limit:
            break
        acc.append(u)
        cur_w += uw
    out = "".join(acc).strip()
    # Strip any trailing dangling combining/leading Thai vowels just in case
    out = re.sub(r"[\u0E31\u0E34-\u0E3A\u0E47-\u0E4Eเแโใไ]+$", "", out).strip()
    if not out:
        out = units[0].strip()
    return f"{out}{ellipsis}" if out != clean else out
