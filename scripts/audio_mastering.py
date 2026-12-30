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

DEFAULT_BGM_VOLUME = 0.14
MODE_DEFAULT_BGM_VOLUMES: Dict[str, float] = {
    "01": 0.10,
    "02": 0.08,
    "03": 0.10,
    "09": 0.18,
    "92": 0.10,
}
DEFAULT_DUCK_THRESHOLD = 0.025
DEFAULT_DUCK_RATIO = 4.0
DEFAULT_DUCK_ATTACK_MS = 35.0
DEFAULT_DUCK_RELEASE_MS = 600.0
DEFAULT_FADE_IN_SEC = 2.0
DEFAULT_FADE_OUT_SEC = 2.5

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BGM_ROOT = REPO_ROOT / "assets" / "bgm"

ALLOWED_AUDIO_EXTS = frozenset({".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"})
VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".webm"})

_DHARMA_CATEGORY_HINTS: Tuple[str, ...] = (
    "dharma",
    "calm",
    "soft",
    "piano",
    "walk",
    "01",
    "02",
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

    root = Path(bgm_root) if bgm_root is not None else DEFAULT_BGM_ROOT
    cat_low = str(category or "").strip().lower()
    sub = "dharma" if any(hint in cat_low for hint in _DHARMA_CATEGORY_HINTS) else "anime"

    pool: List[Path] = []
    for search_dir in (root / sub, root):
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
    timeout: int = 120,
) -> Optional[Dict[str, float]]:
    """Run FFmpeg loudnorm pass 1 to measure program loudness stats for non-pumping linear gain."""
    base_af = (
        pre_filter
        if pre_filter
        else "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo"
    )
    probe_af = (
        f"{base_af},"
        f"{build_loudnorm_filter(target_lufs=target_lufs, true_peak_db=true_peak_db, lra=lra)}:print_format=json"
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
    duck_threshold: float = DEFAULT_DUCK_THRESHOLD,
    duck_ratio: float = DEFAULT_DUCK_RATIO,
    duck_attack_ms: float = DEFAULT_DUCK_ATTACK_MS,
    duck_release_ms: float = DEFAULT_DUCK_RELEASE_MS,
    fade_in_sec: float = DEFAULT_FADE_IN_SEC,
    fade_out_sec: float = DEFAULT_FADE_OUT_SEC,
    sample_rate: int = 44100,
) -> str:
    """Build FFmpeg filter_complex normalizing voice BEFORE mixing BGM so silent pauses never pump BGM up."""
    sr = int(sample_rate)
    dur = float(duration_sec) if (duration_sec and math.isfinite(duration_sec) and duration_sec > 0) else 0.0
    trim_part = f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS," if dur > 0 else ""
    fade_in_d = min(float(fade_in_sec), dur * 0.4) if dur > 0 else max(0.0, float(fade_in_sec))
    fade_in_part = f"afade=t=in:st=0:d={max(0.0, fade_in_d):.2f}"
    fade_out_part = ""
    if dur > 0 and fade_out_sec > 0:
        fade_out_d = min(float(fade_out_sec), dur * 0.5)
        fade_out_st = max(0.0, dur - fade_out_d)
        fade_out_part = f",afade=t=out:st={fade_out_st:.3f}:d={fade_out_d:.2f}"

    loudnorm = build_loudnorm_filter(
        target_lufs=target_lufs,
        true_peak_db=true_peak_db,
        lra=lra,
    )
    return (
        f"[0:a]aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts=stereo,{loudnorm},asplit=2[v_main][v_sc];"
        f"[1:a]aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts=stereo,"
        f"{trim_part}{fade_in_part}{fade_out_part},volume={float(bgm_volume):.3f}[bgm_pre];"
        f"[bgm_pre][v_sc]sidechaincompress="
        f"threshold={float(duck_threshold):.3f}"
        f":ratio={float(duck_ratio):.2f}"
        f":attack={float(duck_attack_ms):.1f}"
        f":release={float(duck_release_ms):.1f}"
        f":makeup=1[bgm_duck];"
        f"[v_main][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.841:level=disabled[aout]"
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
    timeout: int = 300,
) -> Dict[str, Any]:
    """Master audio/video to -14 LUFS (TP=-1.5) with optional sidechaincompress BGM auto-ducking.

    Follows the Zero-Drone BGM policy: if no real BGM file is provided or found,
    normalizes voice-only (or premixed) audio to -14 LUFS without synthesizing any drone/sine bed.
    When `two_pass_linear=True` and `bgm_path`/auto-pick is disabled, applies 2-pass linear loudnorm
    so premixed BGM is never dynamically pumped during silent pauses.
    When `compress_transients=True` (e.g., high-crest Mode 08 SFX), gently compresses sharp peaks
    before dynamic loudnorm so integrated loudness reaches target without hitting true-peak ceiling.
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

    if resolved_bgm is not None:
        dur = _probe_duration(in_p)
        fc = build_ducking_and_master_filter(
            duration_sec=dur,
            target_lufs=target_lufs,
            true_peak_db=true_peak_db,
            lra=lra,
            bgm_volume=bgm_volume,
            duck_threshold=duck_threshold,
            duck_ratio=duck_ratio,
            duck_attack_ms=duck_attack_ms,
            duck_release_ms=duck_release_ms,
            fade_in_sec=fade_in_sec,
            fade_out_sec=fade_out_sec,
            sample_rate=sample_rate,
        )
        cmd: List[str] = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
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
                timeout=min(timeout, 120),
            )
            lim_lin = min(0.841, 10 ** (float(true_peak_db) / 20.0))
            if measured_stats is not None:
                delta_db = max(-18.0, min(24.0, float(target_lufs) - float(measured_stats["input_i"])))
                af = (
                    f"{pre_af},"
                    f"volume={delta_db:+.2f}dB,"
                    f"alimiter=limit={lim_lin:.3f}:level=disabled:attack=3:release=50"
                )
            else:
                af = (
                    f"{pre_af},"
                    f"loudnorm=I={_fmt_num(target_lufs)}:TP={_fmt_num(true_peak_db)}:LRA={_fmt_num(lra)}:linear=false,"
                    f"alimiter=limit={lim_lin:.3f}:level=disabled:attack=3:release=50"
                )
        else:
            if two_pass_linear:
                measured_stats = _measure_loudnorm_stats(
                    in_p,
                    target_lufs=target_lufs,
                    true_peak_db=true_peak_db,
                    lra=lra,
                    timeout=min(timeout, 120),
                )
            af = (
                f"aformat=sample_fmts=fltp:sample_rates={int(sample_rate)}:channel_layouts=stereo,"
                f"{build_loudnorm_filter(target_lufs=target_lufs, true_peak_db=true_peak_db, lra=lra, measured=measured_stats, linear=True)}"
                ",alimiter=limit=0.841:level=disabled:attack=5:release=50"
            )
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(in_p),
            "-af",
            af,
        ]
        if is_video:
            cmd += ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy"]
        cmd += codec_args
        if out_p.suffix.lower() == ".mp4":
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(target_p))
        bgm_used = False
        zero_drone_fallback = bool(auto_pick_bgm or (bgm_path is not None and str(bgm_path).strip()))
        ducking_enabled = False

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            if in_place and target_p.exists():
                target_p.unlink(missing_ok=True)
            err = (res.stderr or res.stdout or "ffmpeg failed").strip()[:300]
            raise RuntimeError(f"FFmpeg audio mastering failed (exit {res.returncode}): {err}")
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
    )
    mode_lbl = f"BGM={res['bgm_path'].name}" if res["bgm_used"] else "voice-only (Zero-Drone)"
    print(f"✅ Audio mastered ({res['target_lufs']} LUFS, TP={res['true_peak_db']}, {mode_lbl}): {res['output_path']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
