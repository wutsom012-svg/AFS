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

import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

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

_PROTECTED_UNIT_RE = re.compile(
    "("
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


def split_thai_subtitle_lines(
    text: str,
    max_chars: int = 44,
    *,
    tokenize_fn: Any = _UNSET,
    use_visual_width: bool = False,
) -> List[str]:
    """
    Split Thai narration into balanced 1-line subtitle chunks strictly on Thai word boundaries:
    - Never splits mid-word (e.g. never `ยอดพ / รีออเดอร์`, `ทีแก / ท`, `ครู / สมชาย`)
    - Never leaves a 1-word orphan line when rebalancing is possible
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

            if not is_last and ends_with_orphan is not None and ends_with_orphan(seg):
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
    joined by `\\n`. Never splits mid-word (e.g. never `ยอดพ / รีออเดอร์`).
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
    return cues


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
