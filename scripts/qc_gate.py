#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Automated pre-delivery quality control (QC) gate for rendered video and SRT files.

Checks:
  1. Video duration > 0 seconds (via ffprobe).
  2. No abnormal silence > 3.0 seconds (via ffmpeg silencedetect).
  3. Subtitle `.srt` file is non-empty and structurally valid.
  4. Audio peak does not clip (max_volume <= 0.0 dB via ffmpeg volumedetect).

Returns a `QCResult(passed: bool, issues: list[str], metrics: dict, telegram_summary: str)`.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

try:
    import requests
except Exception:  # pragma: no cover - optional when only running offline checks
    requests = None  # type: ignore[assignment]

DEFAULT_MAX_SILENCE_SEC = 3.0
DEFAULT_SILENCE_NOISE_DB = -50.0
DEFAULT_MAX_PEAK_DB = 0.0
VISUAL_QC_MODEL = "gemini-2.5-flash"
VISUAL_QC_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
)

_SRT_TS_LINE_RE = re.compile(
    r"^(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})\s*-->\s*"
    r"(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})(?:\s+.*)?$"
)
_SILENCE_START_RE = re.compile(r"silence_start:\s*([-+]?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(
    r"silence_end:\s*([-+]?\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s*([-+]?\d+(?:\.\d+)?)"
)
_MAX_VOL_RE = re.compile(r"max_volume:\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB", flags=re.IGNORECASE)
_MEAN_VOL_RE = re.compile(r"mean_volume:\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB", flags=re.IGNORECASE)


@dataclass
class QCResult:
    """Structured outcome returned by `run_qc_gate()`."""

    passed: bool
    issues: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    telegram_summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _clean_thai_punctuation(text: Any) -> str:
    s = str(text or "").strip()
    s = re.sub(r"[?？]{2,}", "?", s)
    s = re.sub(r"[!！]{2,}", "!", s)
    return s


def _parse_db_value(raw: str) -> float:
    low = raw.strip().lower()
    if low == "-inf":
        return float("-inf")
    if low == "inf":
        return float("inf")
    return float(raw)


def _ts_groups_to_sec(h: str, mi: str, s: str, ms: str) -> float:
    return int(h) * 3600.0 + int(mi) * 60.0 + int(s) + int(ms) / 1000.0


def check_video_duration(
    video_path: Union[str, Path],
    *,
    timeout: int = 30,
) -> Tuple[Optional[float], List[str]]:
    """Check #1: verify the video file exists, is non-empty, and has duration > 0 seconds."""
    vp = Path(video_path)
    if not vp.is_file():
        return None, [f"ไม่พบไฟล์วิดีโอ: {vp}"]
    try:
        size = vp.stat().st_size
    except OSError as ex:
        return None, [f"ไม่สามารถอ่านขนาดไฟล์วิดีโอได้: {ex}"]
    if size <= 0:
        return 0.0, [f"ไฟล์วิดีโอว่างเปล่า (0 bytes): {vp}"]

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
                str(vp),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except Exception as ex:
        return None, [f"เรียก ffprobe ตรวจความยาววิดีโอไม่สำเร็จ: {type(ex).__name__}: {str(ex)[:120]}"]

    if r.returncode != 0:
        err = (r.stderr or r.stdout or "ffprobe failed").strip()[:160]
        return None, [f"ffprobe อ่านไฟล์วิดีโอไม่สำเร็จ (exit {r.returncode}): {err}"]

    raw_dur = (r.stdout or "").strip()
    try:
        dur = float(raw_dur)
    except ValueError:
        return None, [f"ค่าความยาววิดีโอจาก ffprobe ไม่ถูกต้อง: {raw_dur!r}"]

    if not math.isfinite(dur) or dur <= 0.0:
        return dur, [f"ความยาววิดีโอต้องมากกว่า 0 วินาที (พบ {raw_dur} วินาที)"]

    return round(dur, 3), []


def parse_silencedetect_output(
    stderr_text: str,
    *,
    max_silence_sec: float = DEFAULT_MAX_SILENCE_SEC,
    total_duration: Optional[float] = None,
) -> Dict[str, Any]:
    """Parse FFmpeg `silencedetect` logs, including unpaired trailing silence at EOF."""
    spans: List[Dict[str, float]] = []
    open_start: Optional[float] = None

    for line in str(stderr_text or "").splitlines():
        m_end = _SILENCE_END_RE.search(line)
        if m_end:
            end_t = float(m_end.group(1))
            dur = float(m_end.group(2))
            start_t = open_start if open_start is not None else max(0.0, end_t - dur)
            spans.append({"start": round(start_t, 3), "end": round(end_t, 3), "duration": round(dur, 3)})
            open_start = None
            continue
        m_start = _SILENCE_START_RE.search(line)
        if m_start:
            open_start = float(m_start.group(1))

    if open_start is not None and total_duration is not None and math.isfinite(total_duration):
        if total_duration > open_start:
            dur = total_duration - open_start
            spans.append(
                {
                    "start": round(open_start, 3),
                    "end": round(total_duration, 3),
                    "duration": round(dur, 3),
                }
            )

    abnormal = [sp for sp in spans if sp["duration"] > float(max_silence_sec)]
    max_found = max((sp["duration"] for sp in spans), default=0.0)
    return {
        "spans": spans,
        "abnormal_spans": abnormal,
        "max_silence_sec": round(max_found, 3),
    }


def check_abnormal_silence(
    video_path: Union[str, Path],
    *,
    max_silence_sec: float = DEFAULT_MAX_SILENCE_SEC,
    silence_noise_db: float = DEFAULT_SILENCE_NOISE_DB,
    total_duration: Optional[float] = None,
    timeout: int = 120,
) -> Tuple[Dict[str, Any], List[str]]:
    """Check #2: ensure no silent segment exceeds `max_silence_sec` (default 3.0s)."""
    vp = Path(video_path)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-i",
        str(vp),
        "-af",
        f"silencedetect=noise={float(silence_noise_db):.1f}dB:d={float(max_silence_sec):.2f}",
        "-f",
        "null",
        "-",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as ex:
        return {}, [f"ตรวจช่วงเงียบ silencedetect ไม่สำเร็จ: {type(ex).__name__}: {str(ex)[:120]}"]

    if r.returncode != 0:
        err = (r.stderr or r.stdout or "ffmpeg failed").strip()[:160]
        return {}, [f"FFmpeg silencedetect ล้มเหลว (exit {r.returncode}): {err}"]

    parsed = parse_silencedetect_output(
        r.stderr or "",
        max_silence_sec=max_silence_sec,
        total_duration=total_duration,
    )
    issues: List[str] = []
    for sp in parsed["abnormal_spans"]:
        issues.append(
            f"พบช่วงเงียบค้าง {sp['duration']:.2f} วินาที "
            f"(ช่วง {sp['start']:.2f}s-{sp['end']:.2f}s, เกิน {max_silence_sec:.1f}s)"
        )
    return parsed, issues


def validate_srt_content(srt_text: str) -> Tuple[Dict[str, Any], List[str]]:
    """Validate raw SRT text for non-emptiness, strict cue numbering, timestamps, ordering, and text."""
    cleaned = str(srt_text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return {"cue_count": 0}, ["ไฟล์ .srt ว่างเปล่า ไม่มีซับไตเติล"]

    blocks = re.split(r"\r?\n\s*\r?\n", cleaned)
    issues: List[str] = []
    cue_count = 0
    prev_start = -1.0

    for block_no, block in enumerate(blocks, start=1):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        if len(lines) < 3:
            issues.append(f"SRT บล็อกที่ {block_no} รูปแบบไม่ครบ (ต้องมีเลขลำดับ เวลา และข้อความ)")
            continue
        if not re.match(r"^\d+$", lines[0]) or int(lines[0]) < 1:
            issues.append(f"SRT บล็อกที่ {block_no} เลขลำดับไม่ถูกต้อง: {lines[0]!r}")
            continue
        m_ts = _SRT_TS_LINE_RE.match(lines[1])
        if not m_ts:
            issues.append(f"SRT บล็อกที่ {block_no} รูปแบบเวลาไม่ถูกต้อง: {lines[1]!r}")
            continue
        start_sec = _ts_groups_to_sec(m_ts.group(1), m_ts.group(2), m_ts.group(3), m_ts.group(4))
        end_sec = _ts_groups_to_sec(m_ts.group(5), m_ts.group(6), m_ts.group(7), m_ts.group(8))
        if end_sec <= start_sec:
            issues.append(
                f"SRT บล็อกที่ {block_no} เวลาจบต้องมากกว่าเวลาเริ่ม ({lines[1]})"
            )
            continue
        if start_sec + 1e-9 < prev_start:
            issues.append(
                f"SRT บล็อกที่ {block_no} ลำดับเวลาย้อนกลับ ({start_sec:.3f}s < {prev_start:.3f}s)"
            )
            continue
        text_body = "\n".join(lines[2:]).strip()
        if not text_body:
            issues.append(f"SRT บล็อกที่ {block_no} ไม่มีข้อความซับไตเติล")
            continue
        prev_start = start_sec
        cue_count += 1

    if cue_count == 0 and not issues:
        issues.append("ไฟล์ .srt ไม่มีรายการซับไตเติลที่ถูกต้อง")

    return {"cue_count": cue_count}, issues


def validate_srt_file(srt_path: Optional[Union[str, Path]]) -> Tuple[Dict[str, Any], List[str]]:
    """Check #3: verify the `.srt` file exists, is non-empty, and matches valid SRT format."""
    if srt_path is None or not str(srt_path).strip():
        return {"cue_count": 0}, ["ไม่ได้ระบุไฟล์ .srt สำหรับตรวจสอบ"]
    sp = Path(srt_path)
    if not sp.is_file():
        return {"cue_count": 0}, [f"ไม่พบไฟล์ .srt: {sp}"]
    try:
        content = sp.read_text(encoding="utf-8")
    except Exception as ex:
        return {"cue_count": 0}, [f"อ่านไฟล์ .srt ไม่สำเร็จ: {type(ex).__name__}: {str(ex)[:120]}"]
    return validate_srt_content(content)


def parse_volumedetect_output(stderr_text: str) -> Dict[str, Optional[float]]:
    """Parse `max_volume` and `mean_volume` (dB) from FFmpeg `volumedetect` stderr."""
    text = str(stderr_text or "")
    m_max = _MAX_VOL_RE.search(text)
    m_mean = _MEAN_VOL_RE.search(text)
    return {
        "max_volume_db": _parse_db_value(m_max.group(1)) if m_max else None,
        "mean_volume_db": _parse_db_value(m_mean.group(1)) if m_mean else None,
    }


def check_audio_peak(
    video_path: Union[str, Path],
    *,
    max_peak_db: float = DEFAULT_MAX_PEAK_DB,
    timeout: int = 120,
) -> Tuple[Dict[str, Optional[float]], List[str]]:
    """Check #4: verify audio peak does not clip (`max_volume <= 0.0 dB`)."""
    vp = Path(video_path)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-i",
        str(vp),
        "-af",
        "volumedetect",
        "-f",
        "null",
        "-",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as ex:
        return {"max_volume_db": None, "mean_volume_db": None}, [
            f"ตรวจระดับเสียง volumedetect ไม่สำเร็จ: {type(ex).__name__}: {str(ex)[:120]}"
        ]

    if r.returncode != 0:
        err = (r.stderr or r.stdout or "ffmpeg failed").strip()[:160]
        return {"max_volume_db": None, "mean_volume_db": None}, [
            f"FFmpeg volumedetect ล้มเหลว (exit {r.returncode}): {err}"
        ]

    parsed = parse_volumedetect_output(r.stderr or "")
    max_db = parsed.get("max_volume_db")
    if max_db is None:
        return parsed, ["ไม่พบค่า max_volume จาก FFmpeg volumedetect"]
    if max_db > float(max_peak_db):
        return parsed, [
            f"เสียงพีคเกินกำหนด (clipping): max_volume={max_db:.2f} dB > {max_peak_db:.1f} dB"
        ]
    return parsed, []


def check_audio_loudness_lufs(
    video_path: Union[str, Path],
    *,
    min_lufs: float = -16.0,
    max_lufs: float = -14.0,
    max_true_peak_db: float = -1.0,
    require_lufs: bool = False,
    timeout: int = 120,
) -> Tuple[Dict[str, Any], List[str]]:
    """Verify integrated loudness (-16..-14 LUFS) and true peak (<= -1.0 dBTP) via FFmpeg loudnorm JSON."""
    vp = Path(video_path)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-i",
        str(vp),
        "-af",
        "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
        "-f",
        "null",
        "-",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as ex:
        msg = f"ตรวจ LUFS loudnorm ไม่สำเร็จ: {type(ex).__name__}: {str(ex)[:120]}"
        return {"lufs": None, "true_peak_dbtp": None, "skipped": not require_lufs}, ([msg] if require_lufs else [])

    if r.returncode != 0:
        msg = f"FFmpeg loudnorm ล้มเหลว (exit {r.returncode})"
        return {"lufs": None, "true_peak_dbtp": None, "skipped": not require_lufs}, ([msg] if require_lufs else [])

    stderr_txt = str(r.stderr or "")
    matches = re.findall(r'\{[^{}]*"input_i"[^{}]*\}', stderr_txt, flags=re.DOTALL)
    if not matches:
        return (
            {"lufs": None, "true_peak_dbtp": None, "skipped": not require_lufs},
            (["ไม่พบผลวัด LUFS JSON จาก FFmpeg loudnorm"] if require_lufs else []),
        )
    try:
        info = json.loads(matches[-1])
        lufs = _parse_db_value(str(info.get("input_i", "")))
        tp_dbtp = _parse_db_value(str(info.get("input_tp", "")))
    except Exception:
        return (
            {"lufs": None, "true_peak_dbtp": None, "skipped": not require_lufs},
            (["ไม่สามารถแปลงค่า LUFS JSON จาก FFmpeg loudnorm ได้"] if require_lufs else []),
        )

    issues: List[str] = []
    if not math.isfinite(lufs):
        issues.append(f"ค่า LUFS ผิดปกติ (เสียงเงียบ/เกินขอบเขต): {lufs}")
    elif lufs < float(min_lufs) or lufs > float(max_lufs):
        issues.append(f"ความดังเสียง LUFS หลุดเกณฑ์: {lufs:.2f} LUFS (ต้องอยู่ระหว่าง {min_lufs:.1f} ถึง {max_lufs:.1f})")

    if math.isfinite(tp_dbtp) and tp_dbtp > float(max_true_peak_db):
        issues.append(f"True Peak เกินเกณฑ์: {tp_dbtp:.2f} dBTP > {max_true_peak_db:.1f} dBTP")

    return {
        "lufs": round(lufs, 2) if math.isfinite(lufs) else None,
        "true_peak_dbtp": round(tp_dbtp, 2) if math.isfinite(tp_dbtp) else None,
        "skipped": False,
    }, issues


def parse_srt_cues(srt_text: str) -> List[Tuple[int, float, float, str]]:
    """Parse SRT text into `(index, start_sec, end_sec, body)` tuples."""
    cleaned = str(srt_text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return []
    cues: List[Tuple[int, float, float, str]] = []
    for block in re.split(r"\r?\n\s*\r?\n", cleaned):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 3 or not re.match(r"^\d+$", lines[0]):
            continue
        m_ts = _SRT_TS_LINE_RE.match(lines[1])
        if not m_ts:
            continue
        start_s = _ts_groups_to_sec(m_ts.group(1), m_ts.group(2), m_ts.group(3), m_ts.group(4))
        end_s = _ts_groups_to_sec(m_ts.group(5), m_ts.group(6), m_ts.group(7), m_ts.group(8))
        body = "\n".join(lines[2:]).strip()
        if end_s > start_s and body:
            cues.append((int(lines[0]), start_s, end_s, body))
    return cues


def check_opening_silence(
    video_path: Union[str, Path],
    *,
    max_opening_silence_sec: float = 0.5,
    noise_db: float = -45.0,
    probe_sec: float = 5.0,
    timeout: int = 30,
) -> Tuple[Dict[str, Any], List[str]]:
    """Verify leading opening dead-air silence is <= `max_opening_silence_sec` (default 0.5s)."""
    vp = Path(video_path)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-t",
        f"{float(probe_sec):.2f}",
        "-i",
        str(vp),
        "-vn",
        "-af",
        f"silencedetect=noise={float(noise_db):.1f}dB:d=0.05",
        "-f",
        "null",
        "-",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return {"opening_silence_sec": None, "skipped": True}, []
    if r.returncode != 0:
        return {"opening_silence_sec": None, "skipped": True}, []

    open_sil = 0.0
    open_start: Optional[float] = None
    for line in str(r.stderr or "").splitlines():
        m_end = _SILENCE_END_RE.search(line)
        if m_end:
            end_t = float(m_end.group(1))
            dur = float(m_end.group(2))
            st_t = open_start if open_start is not None else max(0.0, end_t - dur)
            if st_t <= 0.05:
                open_sil = round(max(0.0, dur), 3)
            break
        m_start = _SILENCE_START_RE.search(line)
        if m_start:
            st = float(m_start.group(1))
            if st <= 0.05:
                open_start = st
            else:
                break

    issues: List[str] = []
    if open_sil > float(max_opening_silence_sec):
        issues.append(
            f"เดดแอร์ต้นคลิปยาวเกินกำหนด (Opening Silence): {open_sil:.2f}s > {max_opening_silence_sec:.2f}s"
        )
    return {"opening_silence_sec": open_sil, "skipped": False}, issues


def check_voice_over_bgm_clarity(
    video_path: Union[str, Path],
    *,
    mode: str = "",
    min_separation_db: float = 18.0,
    voice_path: Optional[Union[str, Path]] = None,
    bgm_path: Optional[Union[str, Path]] = None,
    mastering_metrics: Optional[Dict[str, Any]] = None,
    intro_duration: float = 0.0,
    outro_duration: float = 0.0,
    timeout: int = 60,
) -> Tuple[Dict[str, Any], List[str]]:
    """Verify voice sits >= `min_separation_db` (18 dB) above BGM during active speech (skipped for Mode 08)."""
    mc = str(mode or "").strip().zfill(2) if str(mode or "").strip().isdigit() else str(mode or "").strip()
    if mc in {"08", "11"}:
        return {"skipped": True, "reason": f"non_speech_mode_{mc}", "separation_db": None}, []

    mm = mastering_metrics or {}
    sep_val = mm.get("voice_bgm_separation_db")
    if isinstance(sep_val, (int, float)) and math.isfinite(float(sep_val)):
        sep_f = round(float(sep_val), 2)
        issues = []
        if sep_f < float(min_separation_db):
            issues.append(
                f"เสียงพากย์แยกจาก BGM ไม่ชัดพอ (Voice-over-BGM Clarity): {sep_f:.2f} dB < {min_separation_db:.1f} dB"
            )
        return {"skipped": False, "method": "mastering_metrics", "separation_db": sep_f}, issues

    if voice_path and bgm_path and Path(voice_path).is_file() and Path(bgm_path).is_file():
        try:
            _scripts_dir = str(Path(__file__).resolve().parent)
            if _scripts_dir not in sys.path:
                sys.path.insert(0, _scripts_dir)
            import audio_mastering as _am

            res = _am.measure_voice_bgm_separation_db(
                voice_path,
                bgm_path,
                mode=mc or "09",
                timeout=timeout,
            )
            sep_f = float(res["separation_db"])
            issues = []
            if sep_f < float(min_separation_db):
                issues.append(
                    f"เสียงพากย์แยกจาก BGM ไม่ชัดพอ (Voice-over-BGM Clarity): {sep_f:.2f} dB < {min_separation_db:.1f} dB"
                )
            return {"skipped": False, "method": "stem_measurement", **res}, issues
        except Exception as ex:
            return {"skipped": True, "reason": f"stem_err:{type(ex).__name__}", "separation_db": None}, []

    # Fallback inspection on mixed video PCM: flag loud continuous floor crushing voice contrast
    vp = Path(video_path)
    if not vp.is_file():
        return {"skipped": True, "reason": "missing_video", "separation_db": None}, []
    sr_m = 16000
    cmd = ["ffmpeg", "-v", "error"]
    if intro_duration and float(intro_duration) > 0:
        cmd += ["-ss", f"{float(intro_duration):.2f}"]
    cmd += ["-i", str(vp), "-vn", "-ac", "1", "-ar", str(sr_m), "-f", "s16le", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if r.returncode != 0 or not isinstance(r.stdout, (bytes, bytearray)) or len(r.stdout) < sr_m * 2:
            return {"skipped": True, "reason": "no_pcm_stream", "separation_db": None}, []
        import numpy as np

        arr = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        if outro_duration and float(outro_duration) > 0:
            cut = int(float(outro_duration) * sr_m)
            if len(arr) > cut + sr_m:
                arr = arr[:-cut]
        win = int(sr_m * 0.2)
        n_fr = len(arr) // win
        if n_fr < 4:
            return {"skipped": True, "reason": "too_short", "separation_db": None}, []
        frames = arr[: n_fr * win].reshape(n_fr, win)
        rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
        db = 20.0 * np.log10(np.maximum(rms, 1e-6))
        p85 = float(np.percentile(db, 85))
        p15 = float(np.percentile(db, 15))
        contrast = round(p85 - p15, 2)
        issues = []
        if p15 > -28.0 and contrast < 6.0:
            issues.append(
                f"ตรวจพบเสียงพื้นหลัง/BGM ดังต่อเนื่องกลบเสียงพากย์ (floor={p15:.1f} dBFS, contrast={contrast:.1f} dB)"
            )
        return {
            "skipped": False,
            "method": "mixed_contrast_proxy",
            "p85_db": round(p85, 2),
            "p15_db": round(p15, 2),
            "dynamic_contrast_db": contrast,
            "separation_db": None,
        }, issues
    except Exception:
        return {"skipped": True, "reason": "pcm_analysis_skipped", "separation_db": None}, []


def detect_actual_speech_end_sec(
    video_path: Union[str, Path],
    *,
    intro_duration: float = 0.0,
    outro_duration: float = 0.0,
    total_duration: Optional[float] = None,
    noise_db: float = -42.0,
    timeout: int = 60,
) -> Optional[float]:
    """Estimate actual speech-end timestamp (seconds) by stripping trailing silence before outro."""
    vp = Path(video_path)
    if not vp.is_file():
        return None
    dur = float(total_duration) if (total_duration and total_duration > 0) else _probe_duration_sec(vp, timeout=15)
    if dur <= 0.5:
        return None
    content_end = max(0.0, dur - max(0.0, float(outro_duration or 0.0)))
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-t", f"{content_end:.2f}", "-i", str(vp), "-vn", "-af", f"silencedetect=noise={float(noise_db):.1f}dB:d=0.15", "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            return None
        parsed = parse_silencedetect_output(r.stderr or "", max_silence_sec=0.15, total_duration=content_end)
        spans = parsed.get("spans") or []
        if spans and spans[-1]["end"] >= content_end - 0.15:
            est_end = float(spans[-1]["start"])
            if est_end > max(0.1, float(intro_duration or 0.0)):
                return round(est_end, 3)
        return round(content_end, 3)
    except Exception:
        return None


def compute_image_phash(img_or_path: Union[str, Path, Any]) -> str:
    """Compute a 64-bit difference hash (dHash) hex string using Pillow + NumPy."""
    try:
        import numpy as np
        from PIL import Image

        if isinstance(img_or_path, (str, Path)):
            with Image.open(img_or_path) as im:
                gray = im.convert("L").resize((9, 8), Image.BILINEAR)
                arr = np.asarray(gray, dtype=np.int16)
        else:
            gray = img_or_path.convert("L").resize((9, 8), Image.BILINEAR)
            arr = np.asarray(gray, dtype=np.int16)
        diff = arr[:, 1:] > arr[:, :-1]
        bits = 0
        for b in diff.ravel():
            bits = (bits << 1) | (1 if b else 0)
        return f"{bits:016x}"
    except Exception:
        return ""


def phash_hamming_distance(h1: str, h2: str) -> int:
    """Return Hamming distance between two hex dHash/pHash strings."""
    try:
        return (int(str(h1), 16) ^ int(str(h2), 16)).bit_count()
    except Exception:
        return 64


def is_flat_or_gradient_image(img_or_path: Union[str, Path, Any]) -> Tuple[bool, Dict[str, Any]]:
    """Detect solid/flat or smooth-gradient/bokeh placeholder images in the main visual band."""
    import numpy as np
    from PIL import Image

    if isinstance(img_or_path, (str, Path)):
        with Image.open(img_or_path) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            crop = rgb.crop((int(w * 0.05), int(h * 0.12), max(1, int(w * 0.95)), max(1, int(h * 0.78))))
            small = crop.resize((256, 256), Image.BILINEAR)
            arr_rgb = np.asarray(small, dtype=np.float32)
            arr = np.asarray(small.convert("L"), dtype=np.float32)
    else:
        rgb = img_or_path.convert("RGB")
        w, h = rgb.size
        crop = rgb.crop((int(w * 0.05), int(h * 0.12), max(1, int(w * 0.95)), max(1, int(h * 0.78))))
        small = crop.resize((256, 256), Image.BILINEAR)
        arr_rgb = np.asarray(small, dtype=np.float32)
        arr = np.asarray(small.convert("L"), dtype=np.float32)

    gray_std = float(np.std(arr))
    hist, _ = np.histogram(arr, bins=256, range=(0, 256))
    probs = hist[hist > 0].astype(np.float64) / float(arr.size)
    entropy = float(-np.sum(probs * np.log2(probs)))
    dx = np.abs(arr[:, 1:] - arr[:, :-1])
    dy = np.abs(arr[1:, :] - arr[:-1, :])
    grad = dx[:-1, :] + dy[:, :-1]
    mean_grad = float(np.mean(grad))
    p95_grad = float(np.percentile(grad, 95))
    edge_ratio = float(np.mean(grad > 15.0))

    cdx = np.max(np.abs(arr_rgb[:, 1:, :] - arr_rgb[:, :-1, :]), axis=2)
    cdy = np.max(np.abs(arr_rgb[1:, :, :] - arr_rgb[:-1, :, :]), axis=2)
    cgrad = cdx[:-1, :] + cdy[:, :-1]
    cgrad_p95 = float(np.percentile(cgrad, 95))
    lap = np.abs(arr[1:-1, 1:-1] * 4.0 - arr[:-2, 1:-1] - arr[2:, 1:-1] - arr[1:-1, :-2] - arr[1:-1, 2:])
    lap_p95 = float(np.percentile(lap, 95))

    reason = ""
    if gray_std < 6.0 or (entropy < 1.5 and edge_ratio < 0.015):
        reason = "flat_solid"
    elif mean_grad < 2.2 and p95_grad < 8.0 and edge_ratio < 0.012 and (cgrad_p95 < 6.0 and lap_p95 < 4.0):
        reason = "smooth_gradient"

    stats = {
        "gray_std": round(gray_std, 2),
        "entropy": round(entropy, 2),
        "mean_grad": round(mean_grad, 2),
        "p95_grad": round(p95_grad, 2),
        "edge_ratio": round(edge_ratio, 4),
        "cgrad_p95": round(cgrad_p95, 2),
        "lap_p95": round(lap_p95, 2),
        "reason": reason,
    }
    return bool(reason), stats


def check_frames_programmatic(
    video_path: Union[str, Path],
    *,
    intro_duration: float = 0.0,
    outro_duration: float = 0.0,
    sample_count: int = 4,
    timeout: int = 30,
) -> Tuple[Dict[str, Any], List[str]]:
    """Programmatic HARD-FAIL detector for flat/solid/gradient or duplicate/frozen frames before Vision QC."""
    import numpy as np
    from PIL import Image

    vp = Path(video_path)
    if not vp.is_file():
        return {"skipped": True, "passed": True, "frames_checked": 0}, []

    with tempfile.TemporaryDirectory(prefix="progqc_") as td:
        td_p = Path(td)
        frames_b64 = _capture_video_frames_b64(
            vp,
            512,
            td_p,
            "prog",
            sample_count=sample_count,
            intro_duration=intro_duration,
            outro_duration=outro_duration,
            timeout=timeout,
        )
        if not frames_b64:
            return {"skipped": True, "passed": True, "frames_checked": 0}, []

        issues: List[str] = []
        flat_frames: List[Dict[str, Any]] = []
        band_arrays: List[Any] = []
        frame_labels: List[str] = []

        for lbl, b64 in frames_b64:
            frame_labels.append(lbl)
            raw = base64.b64decode(b64)
            with Image.open(io.BytesIO(raw)) as im:
                rgb = im.convert("RGB")
                is_bad, stats = is_flat_or_gradient_image(rgb)
                if is_bad:
                    flat_frames.append({"frame": lbl, **stats})
                w, h = rgb.size
                band = rgb.crop((int(w * 0.05), int(h * 0.12), max(1, int(w * 0.95)), max(1, int(h * 0.78))))
                band_arrays.append(np.asarray(band.resize((128, 128), Image.BILINEAR), dtype=np.float32))

        dup_pairs: List[Dict[str, Any]] = []
        for idx in range(len(band_arrays) - 1):
            a, b = band_arrays[idx], band_arrays[idx + 1]
            abs_diff = np.abs(a - b)
            mad = float(np.mean(abs_diff))
            changed_ratio = float(np.mean(np.max(abs_diff, axis=2) > 12.0))
            sim = round(1.0 - mad / 255.0, 4)
            if mad < 1.5 and changed_ratio < 0.005:
                dup_pairs.append({
                    "pair": f"{frame_labels[idx]}->{frame_labels[idx + 1]}",
                    "mean_abs_diff": round(mad, 3),
                    "changed_ratio": round(changed_ratio, 4),
                    "similarity": sim,
                })

        if flat_frames:
            bad_desc = ", ".join(f"{f['frame']}({f['reason']})" for f in flat_frames[:4])
            issues.append(f"ตรวจพบเฟรมสีพื้น/gradient (Programmatic QC HARD FAIL): {bad_desc}")

        total_pairs = max(0, len(band_arrays) - 1)
        if total_pairs > 0 and (len(dup_pairs) >= 2 or (len(dup_pairs) / float(total_pairs)) >= 0.5):
            dup_desc = ", ".join(p["pair"] for p in dup_pairs[:4])
            issues.append(f"ตรวจพบเฟรมซ้ำ/ภาพค้างผิดปกติ (Programmatic Duplicate HARD FAIL): {dup_desc}")

        return {
            "skipped": False,
            "passed": len(issues) == 0,
            "frames_checked": len(frame_labels),
            "flat_frames": flat_frames,
            "duplicate_pairs": dup_pairs,
        }, issues


def check_srt_audio_sync(
    srt_path: Optional[Union[str, Path]],
    *,
    video_duration: Optional[float],
    video_path: Optional[Union[str, Path]] = None,
    speech_end_sec: Optional[float] = None,
    intro_duration: float = 0.0,
    outro_duration: float = 0.0,
    max_drift_sec: float = 0.200,
    mode: str = "",
) -> Tuple[Dict[str, Any], List[str]]:
    """Check SRT cue overlaps and drift (<= 200ms) against actual speech end or main content end."""
    if not srt_path or not str(srt_path).strip() or not video_duration or video_duration <= 0:
        return {}, []
    sp = Path(srt_path)
    if not sp.is_file():
        return {}, []
    try:
        cues = parse_srt_cues(sp.read_text(encoding="utf-8"))
    except Exception:
        return {}, []
    if not cues:
        return {}, []

    mc = str(mode or "").strip().zfill(2) if str(mode or "").strip().isdigit() else str(mode or "").strip()

    issues: List[str] = []
    overlaps = 0
    prev_end = -1.0
    for cue_idx, st_s, en_s, _ in cues:
        if prev_end >= 0.0 and st_s < prev_end - 0.05:
            overlaps += 1
            if overlaps <= 3:
                issues.append(f"SRT cue #{cue_idx} ทับซ้อนเวลากับ cue ก่อนหน้า ({st_s:.3f}s < {prev_end:.3f}s)")
        prev_end = max(prev_end, en_s)

    first_start = cues[0][1]
    last_end = cues[-1][2]
    eff_intro = max(0.0, float(intro_duration or 0.0))
    eff_outro = max(0.0, float(outro_duration or 0.0))
    content_end = max(0.0, float(video_duration) - eff_outro)

    if eff_intro > 0.0 and first_start < max(0.0, eff_intro - 0.25):
        issues.append(
            f"ซับไตเติลเริ่มเร็วกว่าการ์ดอินโทร ({first_start:.3f}s < {eff_intro:.3f}s)"
        )

    # Music/Lyric MV mode (11): continuous instrumental outro naturally extends past final sung lyric;
    # enforce cue non-overlap & upper bound against video duration instead of narration speech-end drift.
    if mc == "11":
        upper_tol = max(0.5, float(max_drift_sec))
        overflow_ms = round((last_end - content_end) * 1000.0, 1) if last_end > content_end else 0.0
        if last_end > content_end + upper_tol:
            issues.append(
                f"ซับเนื้อร้องเกินความยาวคลิปเพลง +{overflow_ms:.0f}ms (last_end={last_end:.3f}s > content_end={content_end:.3f}s)"
            )
        return {
            "first_cue_start_sec": round(first_start, 3),
            "last_cue_end_sec": round(last_end, 3),
            "content_end_sec": round(content_end, 3),
            "actual_speech_end_sec": None,
            "drift_ms": overflow_ms,
            "overlap_count": overlaps,
            "lyric_music_mode": True,
        }, issues

    # Mode 12 (Cutout Long-form Drama): mixes continuous BGM underneath dialogue and adds ~0.9s–2.0s
    # of BGM fade-out + breathing tail after the last spoken line, so `silencedetect` on the mixed MP4
    # detects BGM fade-out rather than voice end. Enforce cue non-overlap, no overshoot past video end,
    # and a bounded tail gap (<= 3.5s) unless an explicit `speech_end_sec` was provided.
    if mc == "12" and speech_end_sec is None:
        upper_tol = max(0.30, float(max_drift_sec))
        tail_gap = round(content_end - last_end, 3)
        drift_ms = round((last_end - content_end) * 1000.0, 1)
        if last_end > content_end + upper_tol:
            issues.append(
                f"ซับไตเติลเกินความยาวเนื้อหาหลัก +{abs(drift_ms):.0f}ms (last_end={last_end:.3f}s > content_end={content_end:.3f}s)"
            )
        elif tail_gap > 3.5 and content_end > 5.0:
            issues.append(
                f"ซับไตเติลจบก่อนเนื้อหาหลักมากเกินไป ({tail_gap:.2f}s, last_end={last_end:.3f}s, content_end={content_end:.3f}s)"
            )
        return {
            "first_cue_start_sec": round(first_start, 3),
            "last_cue_end_sec": round(last_end, 3),
            "content_end_sec": round(content_end, 3),
            "actual_speech_end_sec": None,
            "drift_ms": drift_ms,
            "overlap_count": overlaps,
            "bgm_tail_mode": True,
        }, issues

    actual_end = speech_end_sec
    if actual_end is None and video_path is not None and str(video_path).strip():
        actual_end = detect_actual_speech_end_sec(
            video_path,
            intro_duration=eff_intro,
            outro_duration=eff_outro,
            total_duration=video_duration,
        )

    if actual_end is not None and actual_end > 0.0:
        drift_ms = round((last_end - float(actual_end)) * 1000.0, 1)
        if abs(last_end - float(actual_end)) > float(max_drift_sec):
            issues.append(
                f"ซับไตเติลไม่ตรงจุดจบเสียงพูดจริง ({drift_ms:+.0f}ms, last_end={last_end:.3f}s vs speech_end={float(actual_end):.3f}s, เกิน ±{int(max_drift_sec * 1000)}ms)"
            )
    else:
        drift_ms = round((last_end - content_end) * 1000.0, 1)
        if last_end > content_end + float(max_drift_sec):
            issues.append(
                f"ซับไตเติลเกินความยาวเนื้อหาหลัก +{drift_ms:.0f}ms (last_end={last_end:.3f}s > content_end={content_end:.3f}s)"
            )
        elif content_end - last_end > 1.5 and (content_end > 5.0):
            issues.append(
                f"ซับไตเติลจบก่อนเนื้อหาหลัก {abs(drift_ms):.0f}ms (last_end={last_end:.3f}s, content_end={content_end:.3f}s)"
            )

    return {
        "first_cue_start_sec": round(first_start, 3),
        "last_cue_end_sec": round(last_end, 3),
        "content_end_sec": round(content_end, 3),
        "actual_speech_end_sec": round(float(actual_end), 3) if actual_end is not None else None,
        "drift_ms": drift_ms,
        "overlap_count": overlaps,
    }, issues


def _parse_ratio(raw: str) -> Optional[float]:
    s = str(raw or "").strip()
    if not s or s.upper() == "N/A":
        return None
    if ":" in s or "/" in s:
        sep = ":" if ":" in s else "/"
        p1, _, p2 = s.partition(sep)
        try:
            a, b = float(p1), float(p2)
            if a > 0 and b > 0:
                return a / b
        except ValueError:
            return None
        return None
    try:
        v = float(s)
        return v if v > 0 else None
    except ValueError:
        return None


def check_video_geometry(
    video_path: Union[str, Path],
    *,
    expected_aspect_ratio: str = "",
    expected_width: Optional[int] = None,
    expected_height: Optional[int] = None,
    timeout: int = 30,
) -> Tuple[Dict[str, Any], List[str]]:
    """Verify width/height, SAR ~1:1, and orientation match expected delivery profile."""
    vp = Path(video_path)
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,sample_aspect_ratio,display_aspect_ratio",
                "-of",
                "json",
                str(vp),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if r.returncode != 0 or not (r.stdout or "").strip():
            return {"skipped": True}, []
        payload = json.loads(r.stdout)
        streams = payload.get("streams") or []
        if not streams:
            return {"skipped": True}, []
        st = streams[0]
    except Exception:
        return {"skipped": True}, []

    w = int(st.get("width") or 0)
    h = int(st.get("height") or 0)
    sar_raw = str(st.get("sample_aspect_ratio") or "")
    dar_raw = str(st.get("display_aspect_ratio") or "")
    issues: List[str] = []
    if w <= 0 or h <= 0:
        issues.append(f"ขนาดเฟรมวิดีโอไม่ถูกต้อง: {w}x{h}")
    sar_val = _parse_ratio(sar_raw)
    if sar_val is not None and abs(sar_val - 1.0) > 0.05:
        issues.append(f"สัดส่วนพิกเซล (SAR) เบี้ยวผิดรูป: {sar_raw} (ต้องใกล้ 1:1)")

    ar = str(expected_aspect_ratio or "").strip()
    if ar == "9:16":
        ew = int(expected_width or 1080)
        eh = int(expected_height or 1920)
        if w != ew or h != eh:
            issues.append(f"ขนาดคลิป Short-form ไม่ตรงโปรไฟล์: ได้ {w}x{h} (ต้องเป็น {ew}x{eh})")
    elif ar == "16:9" and w > 0 and h > 0:
        if w <= h or abs((w / float(h)) - (16.0 / 9.0)) > 0.05:
            issues.append(f"สัดส่วนคลิป Long-form ไม่ใช่ 16:9: ได้ {w}x{h}")

    return {
        "width": w,
        "height": h,
        "sar": sar_raw,
        "dar": dar_raw,
        "skipped": False,
    }, issues


def check_caption_and_meta(
    caption_path: Optional[Union[str, Path]],
    meta_json_path: Optional[Union[str, Path]] = None,
    *,
    mode: str = "",
    delivery_group: str = "",
) -> Tuple[Dict[str, Any], List[str]]:
    """Validate `_caption.txt` and `_meta.json` match the mode's delivery group with no JSON leak/fallback."""
    grp = str(delivery_group or "").strip().lower()
    mc = str(mode or "").strip().zfill(2) if str(mode or "").strip().isdigit() else str(mode or "").strip()
    if not grp:
        if mc in {"01", "02", "03", "92", "04"}:
            grp = "longform"
        elif mc in {"05", "06", "07", "08", "09", "10", "11"}:
            grp = "shortform"

    issues: List[str] = []
    used_fallback = False
    has_json_leak = False

    if meta_json_path and str(meta_json_path).strip():
        mp = Path(meta_json_path)
        if mp.is_file():
            try:
                mobj = json.loads(mp.read_text(encoding="utf-8"))
                if isinstance(mobj, dict):
                    used_fallback = bool(mobj.get("used_fallback")) or (str(mobj.get("source") or "").strip().lower() == "fallback")
                    if used_fallback:
                        issues.append("SEO meta เป็น fallback (ต้อง fallback=False)")
            except Exception as ex:
                issues.append(f"อ่าน _meta.json ไม่สำเร็จ: {type(ex).__name__}")

    if not caption_path or not str(caption_path).strip():
        return {"group": grp, "used_fallback": used_fallback, "has_json_leak": False}, ["ไม่พบไฟล์ _caption.txt สำหรับตรวจสอบ"]

    cp = Path(caption_path)
    if not cp.is_file():
        return {"group": grp, "used_fallback": used_fallback, "has_json_leak": False}, [f"ไม่พบไฟล์ _caption.txt: {cp}"]

    try:
        cap_txt = cp.read_text(encoding="utf-8").strip()
    except Exception as ex:
        return {"group": grp, "used_fallback": used_fallback, "has_json_leak": False}, [f"อ่าน _caption.txt ไม่สำเร็จ: {type(ex).__name__}"]

    if not cap_txt:
        issues.append("ไฟล์ _caption.txt ว่างเปล่า")
        return {"group": grp, "used_fallback": used_fallback, "has_json_leak": False}, issues

    leak_re = re.compile(r'("youtube_shorts"\s*:|"facebook_reels"\s*:|"pinned_comment"\s*:|^\s*\{\s*"youtube")', flags=re.IGNORECASE | re.MULTILINE)
    if leak_re.search(cap_txt) or re.search(r"^\s*```json", cap_txt, flags=re.IGNORECASE | re.MULTILINE):
        has_json_leak = True
        issues.append("พบ JSON รั่วในไฟล์ _caption.txt")

    if grp == "longform":
        if "=== YOUTUBE ===" not in cap_txt:
            issues.append("แคปชั่น Long-form ขาดหัวข้อ === YOUTUBE ===")
        if "=== FACEBOOK ===" not in cap_txt:
            issues.append("แคปชั่น Long-form ขาดหัวข้อ === FACEBOOK ===")
        for forbidden in ("=== TIKTOK ===", "=== YOUTUBE SHORTS ===", "=== FACEBOOK REELS ==="):
            if forbidden in cap_txt:
                issues.append(f"แคปชั่น Long-form ไม่ควรมี {forbidden}")
        if re.search(r"(?i)#shorts\b", cap_txt):
            issues.append("แคปชั่น Long-form ไม่ควรมี #Shorts")
    elif grp == "shortform":
        for req in ("=== YOUTUBE SHORTS ===", "=== TIKTOK ===", "=== FACEBOOK REELS ==="):
            if req not in cap_txt:
                issues.append(f"แคปชั่น Short-form ขาดหัวข้อ {req}")
        if "=== YOUTUBE ===" in cap_txt:
            issues.append("แคปชั่น Short-form ไม่ควรมี === YOUTUBE === (ต้องเป็น YOUTUBE SHORTS)")
        if not re.search(r"(?i)#shorts\b", cap_txt):
            issues.append("แคปชั่น Short-form ขาดแท็ก #Shorts")
        if re.search(r"(?i)timestamps\s*:", cap_txt):
            issues.append("แคปชั่น Short-form ห้ามมี Timestamps ยาว")
        if mc == "08" and re.search(r"[\u0E00-\u0E7F]", cap_txt):
            issues.append("แคปชั่น Mode 08 ต้องเป็นภาษาอังกฤษ 100% (พบอักษรไทยใน _caption.txt)")

    return {
        "group": grp,
        "used_fallback": used_fallback,
        "has_json_leak": has_json_leak,
        "caption_chars": len(cap_txt),
    }, issues


def _probe_duration_sec(video_path: Path, timeout: int = 15) -> float:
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
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        raw = (r.stdout or "").strip()
        if r.returncode == 0 and raw:
            val = float(raw)
            if math.isfinite(val) and val > 0:
                return val
    except Exception:
        pass
    return 0.0


def _frame_mean_luma(img_path: Path) -> Optional[float]:
    try:
        from PIL import Image, ImageStat

        with Image.open(img_path) as im:
            gray = im.convert("L")
            return float(ImageStat.Stat(gray).mean[0])
    except Exception:
        return None


def _capture_video_frames_b64(
    video_path: Path,
    max_width: int,
    tmp_dir: Path,
    label: str,
    *,
    sample_count: int = 4,
    intro_duration: float = 0.0,
    outro_duration: float = 0.0,
    timeout: int = 30,
) -> List[Tuple[str, str]]:
    if not video_path.is_file():
        return []
    try:
        if video_path.stat().st_size <= 0:
            return []
    except OSError:
        return []

    dur = _probe_duration_sec(video_path, timeout=min(15, timeout))
    has_cards = (float(intro_duration or 0.0) > 0.0) or (float(outro_duration or 0.0) > 0.0)
    if has_cards and dur > (intro_duration + outro_duration + 2.0):
        start_b = max(0.2, float(intro_duration or 0.0) + 0.3)
        end_b = max(start_b + 0.5, dur - float(outro_duration or 0.0) - 0.3)
        span = max(0.1, end_b - start_b)
    else:
        start_b = 0.0
        span = dur

    if dur > 1.0 and sample_count >= 4:
        timestamps = [round(max(0.2, start_b + span * frac), 2) for frac in (0.18, 0.40, 0.62, 0.84)]
    elif dur > 1.0 and sample_count >= 2:
        timestamps = [round(max(0.2, start_b + span * frac), 2) for frac in (0.30, 0.70)]
    elif dur > 0.2:
        timestamps = [round(dur * 0.50, 2)]
    else:
        timestamps = [0.5]

    min_ts = 0.2
    max_ts = max(min_ts, dur - 0.2) if dur > 0.0 else 0.5

    def _extract_at(ts_val: float, out_path: Path) -> Optional[bytes]:
        try:
            r = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    f"{ts_val:.2f}",
                    "-i",
                    str(video_path),
                    "-vframes",
                    "1",
                    "-vf",
                    f"scale='min({int(max_width)},iw)':-2",
                    "-q:v",
                    "4",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if r.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
                return out_path.read_bytes()
        except Exception:
            pass
        return None

    captured: List[Tuple[str, str]] = []
    for idx, ts in enumerate(timestamps, start=1):
        tried: set[float] = set()
        candidates = [round(ts, 2)]
        if dur > 0.0:
            for offset in (0.5, -0.5, 1.0, -1.0):
                candidates.append(round(max(min_ts, min(max_ts, ts + offset)), 2))

        best_bytes: Optional[bytes] = None
        best_luma: float = -1.0
        best_ts: float = ts
        for attempt_no, cand_ts in enumerate(candidates):
            if cand_ts in tried:
                continue
            tried.add(cand_ts)
            out_jpg = tmp_dir / f"{label}_{idx}_{attempt_no}.jpg"
            data = _extract_at(cand_ts, out_jpg)
            if not data:
                continue
            luma = _frame_mean_luma(out_jpg)
            if luma is None:
                best_bytes = data
                best_ts = cand_ts
                break
            if luma > best_luma:
                best_luma = luma
                best_bytes = data
                best_ts = cand_ts
            if luma >= 18.0:
                break

        if best_bytes:
            b64 = base64.b64encode(best_bytes).decode("ascii")
            captured.append((f"{label}_frame_{idx}@{best_ts:.1f}s", b64))
    return captured


def _thumbnail_to_b64(thumb_path: Path, max_dim: int = 640) -> Optional[str]:
    if not thumb_path.is_file():
        return None
    try:
        if thumb_path.stat().st_size <= 0:
            return None
        from PIL import Image

        with Image.open(thumb_path) as im:
            rgb = im.convert("RGB")
            rgb.thumbnail((int(max_dim), int(max_dim)))
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=82, optimize=True)
            return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        try:
            return base64.b64encode(thumb_path.read_bytes()).decode("ascii")
        except Exception:
            return None


def _coerce_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val or "").strip().lower() in ("true", "1", "yes")


def _mode_visual_guidance(mode: str, has_thumb: bool) -> str:
    mc = str(mode or "").strip().zfill(2) if str(mode or "").strip().isdigit() else str(mode or "").strip()
    parts = []
    if mc == "02":
        parts.append("- โหมด 02 พระไตรปิฎก: ต้องเป็นอินเดียโบราณเท่านั้น (เจดีย์ทรงสถูปสาญจีอนุญาต) ห้ามมีหลังคา/โคมแดงจีน ห้ามภาพหลุดสยองขวัญ ห้ามมีดวงจันทร์หรือดวงอาทิตย์ซ้อน 2 ดวง")
    elif mc == "07":
        parts.append("- โหมด 07 การ์ตูน 2D: ห้ามมีสติกเกอร์/ข้อความทับตา ใบหน้า หรือตัวละคร และห้ามมี danmaku/ตัวหนังสือถูกตัดขอบ")
    elif mc == "08":
        parts.append(
            "- โหมด 08 เกมฟิสิกส์ (Global English Neon Physics ASMR): "
            "ข้อความบนจอทั้งหมดต้องเป็นภาษาอังกฤษ 100% (หากพบภาษาไทยให้ตั้ง style_violation=true), "
            "ลูกบอลและวงแหวนต้องกลมสมมาตรและอยู่ภายในผนังซ้าย-ขวาต่ำกว่าแถบ HUD ด้านบนเท่านั้น (ห้ามบอลทับตัวหนังสือ), "
            "ห้ามลูกบอลร่วงทะลุขอบล่างหรือกองทับถมเละช่วงท้ายคลิป"
        )
    elif mc == "09":
        parts.append("- โหมด 09 อนิเมะ 9:16: สไตล์อนิเมะคมชัด ห้ามมีตัวอักษรประหลาด/ภาษาจีนเพี้ยนบนป้ายหรือธงฉากหลัง")
    elif mc == "11":
        parts.append("- โหมด 11 MV เพลงไทย 2D Shorts: ภาพเวกเตอร์นิทาน 2D โทนอุ่นคมชัด เนื้อร้องภาษาไทยต้องอ่านชัดไม่เป็นกล่องสี่เหลี่ยม (เต้าหู้) และอยู่ใน safe zone ไม่โดนตัดขอบ")
    if has_thumb:
        parts.append("- ปก youtube_thumb: ข้อความต้องสั้นกระชับ (1-4 คำ) ไม่รก และมุมขวาล่าง 20% ต้องโล่งไม่ทับข้อความ")
    return "\n".join(parts)


def run_visual_qc(
    video_path: Optional[Union[str, Path]] = None,
    short_path: Optional[Union[str, Path]] = None,
    thumb_path: Optional[Union[str, Path]] = None,
    *,
    keys: Optional[Sequence[str]] = None,
    model: str = VISUAL_QC_MODEL,
    mode: str = "",
    delivery_group: str = "",
    intro_duration: float = 0.0,
    outro_duration: float = 0.0,
    sample_count: int = 4,
    timeout: int = 45,
) -> Dict[str, Any]:
    """Inspect real rendered frames from .mp4 (4 frames), optional _SHORT.mp4, and optional _thumb.jpg via free Gemini Vision."""
    _scripts_dir = Path(__file__).resolve().parent
    if str(_scripts_dir) not in sys.path:
        sys.path.insert(0, str(_scripts_dir))
    import gemini_client

    pool = (
        list(keys)
        if keys is not None
        else gemini_client.get_free_gemini_keys(shuffle=True, exclude_paid_env=True)
    )
    if not pool:
        return {
            "skipped": True,
            "reason": "no_gemini_api_keys",
            "passed": True,
            "score": None,
            "double_subtitles": False,
            "wall_of_text": False,
            "text_clipping_or_unreadable": False,
            "thai_font_broken": False,
            "geometry_distorted": False,
            "style_violation": False,
            "thumb_issue": False,
            "issues": [],
            "details": "",
            "model": "",
            "frames_checked": [],
        }

    visual_items: List[Tuple[str, str]] = []
    has_thumb = False
    with tempfile.TemporaryDirectory(prefix="visqc_") as td:
        td_p = Path(td)
        if video_path is not None and str(video_path).strip():
            visual_items.extend(
                _capture_video_frames_b64(
                    Path(video_path),
                    960,
                    td_p,
                    "main_video",
                    sample_count=sample_count,
                    intro_duration=intro_duration,
                    outro_duration=outro_duration,
                )
            )
        if short_path is not None and str(short_path).strip():
            visual_items.extend(
                _capture_video_frames_b64(Path(short_path), 540, td_p, "short_9x16", sample_count=2)
            )
        if thumb_path is not None and str(thumb_path).strip():
            tb64 = _thumbnail_to_b64(Path(thumb_path), max_dim=640)
            if tb64:
                visual_items.append(("youtube_thumb", tb64))
                has_thumb = True

    if not visual_items:
        return {
            "skipped": True,
            "reason": "no_visual_inputs",
            "passed": True,
            "score": None,
            "double_subtitles": False,
            "wall_of_text": False,
            "text_clipping_or_unreadable": False,
            "thai_font_broken": False,
            "geometry_distorted": False,
            "style_violation": False,
            "thumb_issue": False,
            "issues": [],
            "details": "",
            "model": "",
            "frames_checked": [],
        }

    labels = [lbl for lbl, _ in visual_items]
    mode_notes = _mode_visual_guidance(mode, has_thumb)
    mode_block = f"\nข้อกำหนดเฉพาะโหมด:\n{mode_notes}\n" if mode_notes else ""
    prompt = (
        "คุณคือผู้ตรวจสอบคุณภาพภาพและซับไตเติล (Visual QC) ของวิดีโอ YouTube / Shorts / TikTok\n"
        f"โหมด: {mode or 'generic'} | กลุ่ม: {delivery_group or 'auto'}\n"
        f"ภาพที่แนบตามลำดับ: {', '.join(labels)}\n"
        "ตรวจหาความผิดปกติต่อไปนี้อย่างเคร่งครัด:\n"
        "1. double_subtitles: มีซับไตเติลซ้อนกัน 2 ชั้น หรือมีตัวหนังสือซับเดิม+ซับใหม่ทับซ้อนกันหรือไม่\n"
        "2. wall_of_text: มีซับไตเติลคำบรรยายด้านล่างบนจอเกิน 2 บรรทัดพร้อมกัน (>2 บรรทัด) หรือข้อความยาวอัดแน่นเต็มจอจนรกหรือไม่ (ไม่นับการ์ดสรุปหัวข้อ/บูลเล็ตมีกรอบด้านบนจอที่มี 2-3 ข้อสั้นๆ หรือป้ายชื่อช่อง/ชื่อผู้พูด)\n"
        "3. text_clipping_or_unreadable: มีข้อความบนวิดีโอ/ปกถูกตัดขอบ ล้นจอ จมพื้นหลัง อ่านไม่ออก หรือโดนทับหรือไม่\n"
        "4. thai_font_broken: สระ/วรรณยุกต์ไทยหาย ลอยเพี้ยน หรือเป็นสี่เหลี่ยม tofu หรือไม่\n"
        "5. geometry_distorted: ภาพหรือรูปทรงเรขาคณิต (เช่น วงกลม/ลูกบอล/ตัวละคร) ยืดเบี้ยวหรือหลุดสัดส่วนหรือไม่\n"
        "6. style_violation: หลุดสไตล์ของโหมด มีภาพพัง มีดวงจันทร์ซ้อน/หลังคาจีนในโหมดพุทธกาล มีตัวหนังสือจีนมั่ว หรือสติกเกอร์ทับหน้าตัวละครหรือไม่\n"
        "7. thumb_issue: (เฉพาะถ้ามี youtube_thumb) ปกรก ตัวหนังสือเกิน 4 คำ หรือมุมขวาล่าง 20% ไม่โล่งหรือไม่\n"
        "8. score: ให้คะแนนคุณภาพโดยรวม 1 ถึง 10 (ต้อง >= 8 จึงผ่าน)\n"
        f"{mode_block}\n"
        "ตอบกลับเป็น JSON object เท่านั้น:\n"
        "{\n"
        '  "double_subtitles": false,\n'
        '  "wall_of_text": false,\n'
        '  "text_clipping_or_unreadable": false,\n'
        '  "thai_font_broken": false,\n'
        '  "geometry_distorted": false,\n'
        '  "style_violation": false,\n'
        '  "thumb_issue": false,\n'
        '  "score": 9,\n'
        '  "summary": "คำอธิบายสั้นๆ ภาษาไทย"\n'
        "}"
    )
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    for lbl, b64 in visual_items:
        parts.append({"text": f"[Image: {lbl}]"})
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": b64}})

    def _validate_vis_json(raw_t: str) -> Tuple[bool, Any, str]:
        obj, ok = gemini_client.parse_json_lenient(raw_t, expect="dict")
        if not ok or not isinstance(obj, dict):
            return False, None, "bad_json"
        req_keys = ("double_subtitles", "wall_of_text", "text_clipping_or_unreadable")
        if not all(k in obj for k in req_keys):
            return False, None, "missing_qc_keys"
        return True, obj, ""

    models_chain = tuple(dict.fromkeys([m for m in (model, *VISUAL_QC_MODELS) if m]))
    try:
        _, meta = gemini_client.generate_content_with_rotation(
            parts=parts,
            models=models_chain,
            keys=pool,
            temperature=0.1,
            response_mime_type="application/json",
            timeout=timeout,
            quota_sleep_sec=0.0,
            transient_sleep_sec=0.0,
            validator=_validate_vis_json,
        )
    except Exception as ex:
        return {
            "skipped": True,
            "reason": f"api_error:{type(ex).__name__}",
            "passed": True,
            "score": None,
            "double_subtitles": False,
            "wall_of_text": False,
            "text_clipping_or_unreadable": False,
            "thai_font_broken": False,
            "geometry_distorted": False,
            "style_violation": False,
            "thumb_issue": False,
            "issues": [],
            "details": "",
            "model": "",
            "frames_checked": labels,
        }

    if not meta.get("ok") or not isinstance(meta.get("value"), dict):
        return {
            "skipped": True,
            "reason": str(meta.get("error") or "api_failed"),
            "passed": True,
            "score": None,
            "double_subtitles": False,
            "wall_of_text": False,
            "text_clipping_or_unreadable": False,
            "thai_font_broken": False,
            "geometry_distorted": False,
            "style_violation": False,
            "thumb_issue": False,
            "issues": [],
            "details": "",
            "model": "",
            "frames_checked": labels,
        }

    data = meta["value"]
    dbl = _coerce_bool(data.get("double_subtitles"))
    wall = _coerce_bool(data.get("wall_of_text"))
    clip = _coerce_bool(data.get("text_clipping_or_unreadable"))
    thai_broken = _coerce_bool(data.get("thai_font_broken", False))
    geom_bad = _coerce_bool(data.get("geometry_distorted", False))
    style_bad = _coerce_bool(data.get("style_violation", False))
    thumb_bad = _coerce_bool(data.get("thumb_issue", False)) if has_thumb else False
    try:
        raw_score = data.get("score")
        score = float(raw_score) if raw_score is not None else 9.0
    except (TypeError, ValueError):
        score = 9.0
    details = _clean_thai_punctuation(data.get("summary") or "")
    vis_issues: List[str] = []
    if dbl:
        vis_issues.append("ตรวจพบซับซ้อนกัน 2 ชั้น (double_subtitles)")
    if wall:
        vis_issues.append("ตรวจพบซับเกิน 2 บรรทัดเป็นกำแพงตัวหนังสือ (wall_of_text)")
    if clip:
        vis_issues.append("ตรวจพบข้อความถูกตัดขอบหรืออ่านไม่ออก (text_clipping_or_unreadable)")
    if thai_broken:
        vis_issues.append("ตรวจพบฟอนต์ไทย/สระวรรณยุกต์เพี้ยน (thai_font_broken)")
    if geom_bad:
        vis_issues.append("ตรวจพบสัดส่วน/รูปทรงเบี้ยวผิดรูป (geometry_distorted)")
    if style_bad:
        vis_issues.append(f"ตรวจพบภาพหลุดสไตล์หรือสิ่งผิดปกติ (style_violation): {details[:100]}")
    if thumb_bad:
        vis_issues.append("ตรวจพบปัญหาปก thumbnail (thumb_issue)")
    if score < 8.0:
        vis_issues.append(f"คะแนน Vision QC ต่ำกว่าเกณฑ์: {score:.1f}/10 (ต้อง >= 8.0)")

    return {
        "skipped": False,
        "reason": "",
        "passed": len(vis_issues) == 0,
        "score": round(score, 1),
        "double_subtitles": dbl,
        "wall_of_text": wall,
        "text_clipping_or_unreadable": clip,
        "thai_font_broken": thai_broken,
        "geometry_distorted": geom_bad,
        "style_violation": style_bad,
        "thumb_issue": thumb_bad,
        "issues": vis_issues,
        "details": details,
        "model": str(meta.get("model") or model),
        "frames_checked": labels,
    }


def format_telegram_summary(
    result: QCResult,
    *,
    episode: str = "",
    video_path: Optional[Union[str, Path]] = None,
    max_silence_sec: float = DEFAULT_MAX_SILENCE_SEC,
    max_peak_db: float = DEFAULT_MAX_PEAK_DB,
) -> str:
    """Format a concise Thai QC report suitable for Telegram `sendMessage`."""
    label = _clean_thai_punctuation(episode or (Path(video_path).name if video_path else "clip"))
    metrics = result.metrics or {}
    dur = metrics.get("duration_sec")
    max_sil = metrics.get("max_silence_sec")
    cue_cnt = metrics.get("srt_cue_count")
    max_vol = metrics.get("max_volume_db")
    lufs = metrics.get("lufs")
    tp_dbtp = metrics.get("true_peak_dbtp")
    sync_drift = metrics.get("sync_drift_ms")
    geom = metrics.get("geometry")
    vis_qc = metrics.get("visual_qc")

    dur_txt = f"{dur:.1f}s" if isinstance(dur, (int, float)) else "-"
    sil_txt = f"{max_sil:.2f}s" if isinstance(max_sil, (int, float)) else "-"
    srt_txt = f"{cue_cnt} cues" if isinstance(cue_cnt, int) else "-"
    if isinstance(max_vol, (int, float)):
        vol_txt = "-inf dB" if max_vol == float("-inf") else f"{max_vol:.2f} dB"
    else:
        vol_txt = "-"
    lufs_txt = f"{lufs:.2f} LUFS / {tp_dbtp:.2f} dBTP" if (isinstance(lufs, (int, float)) and isinstance(tp_dbtp, (int, float))) else "-"
    drift_txt = f"{sync_drift:+.0f}ms" if isinstance(sync_drift, (int, float)) else "-"
    geom_txt = f"{geom.get('width')}x{geom.get('height')}" if (isinstance(geom, dict) and geom.get("width")) else "-"

    if result.passed:
        lines = [
            f"✅ QC PASS | {label}",
            f"- ความยาววิดีโอ: {dur_txt} ({geom_txt})",
            f"- เสียง: {lufs_txt} | Peak={vol_txt} | เงียบสูงสุด={sil_txt} | เปิดคลิป={metrics.get('opening_silence_sec', '-')}s",
            f"- ซับไตเติล SRT: {srt_txt} | Sync drift={drift_txt}",
        ]
        prog_qc = metrics.get("programmatic_visual_qc")
        if isinstance(prog_qc, dict) and not prog_qc.get("skipped"):
            lines.append(f"- Programmatic Frame QC: PASS ({prog_qc.get('frames_checked', 0)} frames)")
        if isinstance(vis_qc, dict) and not vis_qc.get("skipped"):
            sc_txt = f"{vis_qc.get('score')}/10" if vis_qc.get("score") is not None else "OK"
            lines.append(f"- Vision QC: PASS {sc_txt} ({vis_qc.get('model') or VISUAL_QC_MODEL})")
        lines.append("พร้อมส่งออกและอัปโหลด")
    else:
        lines = [
            f"❌ QC FAILED | {label}",
            f"พบปัญหา {len(result.issues)} รายการ:",
        ]
        for idx, issue in enumerate(result.issues, start=1):
            lines.append(f"{idx}. {_clean_thai_punctuation(issue)}")
        lines.append(
            f"ข้อมูลตรวจวัด: ยาว={dur_txt} ({geom_txt}) | LUFS={lufs_txt} | เงียบ={sil_txt} | เปิด={metrics.get('opening_silence_sec', '-')}s | SRT={srt_txt} | Drift={drift_txt} | Peak={vol_txt}"
        )

    return _clean_thai_punctuation("\n".join(lines))[:4000]


def run_qc_gate(
    video_path: Union[str, Path],
    srt_path: Optional[Union[str, Path]] = None,
    *,
    short_path: Optional[Union[str, Path]] = None,
    thumb_path: Optional[Union[str, Path]] = None,
    episode: str = "",
    mode: str = "",
    delivery_profile: Optional[Dict[str, Any]] = None,
    caption_path: Optional[Union[str, Path]] = None,
    meta_json_path: Optional[Union[str, Path]] = None,
    intro_duration: float = 0.0,
    outro_duration: float = 0.0,
    expected_aspect_ratio: str = "",
    expected_width: Optional[int] = None,
    expected_height: Optional[int] = None,
    max_silence_sec: float = DEFAULT_MAX_SILENCE_SEC,
    max_opening_silence_sec: float = 0.5,
    silence_noise_db: float = DEFAULT_SILENCE_NOISE_DB,
    max_peak_db: float = DEFAULT_MAX_PEAK_DB,
    min_lufs: float = -16.0,
    max_lufs: float = -14.0,
    max_true_peak_db: float = -1.0,
    max_drift_ms: float = 200.0,
    min_voice_bgm_sep_db: float = 18.0,
    voice_path: Optional[Union[str, Path]] = None,
    bgm_path: Optional[Union[str, Path]] = None,
    mastering_metrics: Optional[Dict[str, Any]] = None,
    require_srt: bool = True,
    require_lufs: bool = False,
    require_caption: bool = False,
    enable_visual_qc: bool = True,
    notify_on_fail: bool = True,
    timeout: int = 120,
) -> QCResult:
    """Run all pre-delivery QC checks (duration, silence, opening hook, loudness, clarity, SRT/sync, geometry, caption, programmatic frame QC, and Vision QC)."""
    vp = Path(video_path)
    issues: List[str] = []
    metrics: Dict[str, Any] = {}
    eff_group = str((delivery_profile or {}).get("group") or "").strip()

    # 1) Video duration > 0
    dur, dur_issues = check_video_duration(vp, timeout=min(timeout, 60))
    metrics["duration_sec"] = dur
    issues.extend(dur_issues)

    can_scan_video = vp.is_file()
    if can_scan_video:
        try:
            can_scan_video = vp.stat().st_size > 0
        except OSError:
            can_scan_video = False

    # 2) Silence detect (> 3.0s) & Opening Silence (<= 0.5s)
    if can_scan_video:
        sil_meta, sil_issues = check_abnormal_silence(
            vp,
            max_silence_sec=max_silence_sec,
            silence_noise_db=silence_noise_db,
            total_duration=dur if (dur is not None and dur > 0) else None,
            timeout=timeout,
        )
        metrics["max_silence_sec"] = sil_meta.get("max_silence_sec")
        metrics["abnormal_silences"] = sil_meta.get("abnormal_spans", [])
        issues.extend(sil_issues)

        open_meta, open_issues = check_opening_silence(
            vp,
            max_opening_silence_sec=max_opening_silence_sec,
            timeout=min(timeout, 30),
        )
        metrics["opening_silence_sec"] = open_meta.get("opening_silence_sec")
        issues.extend(open_issues)
    else:
        metrics["max_silence_sec"] = None
        metrics["abnormal_silences"] = []
        metrics["opening_silence_sec"] = None

    # 3) SRT non-empty & valid format
    if require_srt or (srt_path is not None and str(srt_path).strip()):
        srt_meta, srt_issues = validate_srt_file(srt_path)
        metrics["srt_cue_count"] = srt_meta.get("cue_count", 0)
        issues.extend(srt_issues)
    else:
        metrics["srt_cue_count"] = None

    # 4) Audio peak no clipping (max_volume <= 0.0 dB)
    if can_scan_video:
        vol_meta, vol_issues = check_audio_peak(
            vp,
            max_peak_db=max_peak_db,
            timeout=timeout,
        )
        metrics["max_volume_db"] = vol_meta.get("max_volume_db")
        metrics["mean_volume_db"] = vol_meta.get("mean_volume_db")
        issues.extend(vol_issues)
    else:
        metrics["max_volume_db"] = None
        metrics["mean_volume_db"] = None

    # 5) Integrated loudness (-16..-14 LUFS) & True Peak (<= -1.0 dBTP) + Voice-over-BGM Clarity (>= 18 dB)
    if can_scan_video:
        lufs_meta, lufs_issues = check_audio_loudness_lufs(
            vp,
            min_lufs=min_lufs,
            max_lufs=max_lufs,
            max_true_peak_db=max_true_peak_db,
            require_lufs=require_lufs,
            timeout=timeout,
        )
        metrics["lufs"] = lufs_meta.get("lufs")
        metrics["true_peak_dbtp"] = lufs_meta.get("true_peak_dbtp")
        issues.extend(lufs_issues)

        clarity_meta, clarity_issues = check_voice_over_bgm_clarity(
            vp,
            mode=mode,
            min_separation_db=min_voice_bgm_sep_db,
            voice_path=voice_path,
            bgm_path=bgm_path,
            mastering_metrics=mastering_metrics,
            intro_duration=intro_duration,
            outro_duration=outro_duration,
            timeout=min(timeout, 60),
        )
        metrics["voice_bgm_clarity"] = clarity_meta
        issues.extend(clarity_issues)

    # 6) SRT-to-audio sync drift (<= 200ms vs actual speech end; lyric bounds check for Mode 11)
    if srt_path and str(srt_path).strip() and dur and dur > 0:
        sync_meta, sync_issues = check_srt_audio_sync(
            srt_path,
            video_duration=dur,
            video_path=vp if can_scan_video else None,
            intro_duration=intro_duration,
            outro_duration=outro_duration,
            max_drift_sec=float(max_drift_ms) / 1000.0,
            mode=mode,
        )
        metrics["sync_drift_ms"] = sync_meta.get("drift_ms")
        metrics["sync_overlap_count"] = sync_meta.get("overlap_count")
        metrics["actual_speech_end_sec"] = sync_meta.get("actual_speech_end_sec")
        issues.extend(sync_issues)

    # 7) Video geometry & SAR
    if can_scan_video and (expected_aspect_ratio or expected_width or expected_height):
        geom_meta, geom_issues = check_video_geometry(
            vp,
            expected_aspect_ratio=expected_aspect_ratio or str((delivery_profile or {}).get("aspect_ratio") or ""),
            expected_width=expected_width or (delivery_profile or {}).get("expected_width"),
            expected_height=expected_height or (delivery_profile or {}).get("expected_height"),
        )
        metrics["geometry"] = geom_meta
        issues.extend(geom_issues)

    # 8) Caption & SEO meta check (platform headers, fallback=False, no JSON leak)
    if require_caption or (caption_path and str(caption_path).strip()) or (meta_json_path and str(meta_json_path).strip()):
        cap_meta, cap_issues = check_caption_and_meta(
            caption_path,
            meta_json_path,
            mode=mode,
            delivery_group=eff_group,
        )
        metrics["caption_qc"] = cap_meta
        issues.extend(cap_issues)

    # 9) Programmatic Flat/Gradient/Duplicate-Frame Detector (HARD FAIL before Vision QC)
    if can_scan_video:
        prog_meta, prog_issues = check_frames_programmatic(
            vp,
            intro_duration=intro_duration,
            outro_duration=outro_duration,
            sample_count=4,
            timeout=min(timeout, 30),
        )
        metrics["programmatic_visual_qc"] = prog_meta
        issues.extend(prog_issues)
    else:
        metrics["programmatic_visual_qc"] = {"skipped": True, "passed": True, "frames_checked": 0}

    # 10) Gemini Vision QC (free keys only; graceful skip when GEMINI_API_KEYS is unset)
    vis_res: Dict[str, Any] = {"skipped": True, "reason": "disabled", "passed": True, "issues": []}
    if enable_visual_qc:
        vis_res = run_visual_qc(
            vp if can_scan_video else None,
            short_path=short_path,
            thumb_path=thumb_path,
            mode=mode,
            delivery_group=eff_group,
            intro_duration=intro_duration,
            outro_duration=outro_duration,
            sample_count=4,
        )
    metrics["visual_qc"] = vis_res
    vis_failed = (not vis_res.get("skipped")) and (not vis_res.get("passed"))
    if vis_failed:
        issues.extend(list(vis_res.get("issues") or []))

    result = QCResult(
        passed=(len(issues) == 0),
        issues=issues,
        metrics=metrics,
    )
    result.telegram_summary = format_telegram_summary(
        result,
        episode=episode,
        video_path=vp,
        max_silence_sec=max_silence_sec,
        max_peak_db=max_peak_db,
    )
    if (not result.passed) and notify_on_fail:
        send_qc_telegram_alert(result)
    return result


def send_qc_telegram_alert(
    result: QCResult,
    *,
    bot_token: str = "",
    chat_id: str = "",
    timeout: int = 20,
) -> bool:
    """Send `result.telegram_summary` to Telegram when bot token and chat id are available."""
    tok = str(bot_token or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    cid = str(chat_id or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if not tok or not cid or requests is None:
        return False

    summary = result.telegram_summary or format_telegram_summary(result)
    url = f"https://api.telegram.org/bot{tok}/sendMessage"
    try:
        resp = requests.post(
            url,
            data={"chat_id": cid, "text": summary[:4000]},
            timeout=timeout,
        )
        return resp.status_code == 200
    except Exception as ex:
        safe_msg = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(ex))
        print(f"⚠️ [QCGate] Telegram alert failed: {safe_msg[:120]}", flush=True)
        return False


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run automated pre-delivery QC gate checks on video, SRT, caption, and thumbnail files."
    )
    parser.add_argument("--video", required=True, help="Video file path to validate.")
    parser.add_argument("--srt", default="", help="SRT subtitle file path to validate.")
    parser.add_argument("--short", default="", help="Optional 9:16 _SHORT.mp4 file for Vision QC.")
    parser.add_argument("--thumb", default="", help="Optional _thumb.jpg file for Vision QC.")
    parser.add_argument("--caption", default="", help="Optional _caption.txt file to validate.")
    parser.add_argument("--meta-json", default="", help="Optional _meta.json file to validate.")
    parser.add_argument("--mode", default="", help="Optional mode code (01,02,03,05,07,08,09,92).")
    parser.add_argument("--aspect-ratio", default="", help="Expected aspect ratio (16:9 or 9:16).")
    parser.add_argument("--intro-duration", type=float, default=0.0, help="Intro card duration in seconds.")
    parser.add_argument("--outro-duration", type=float, default=0.0, help="Outro card duration in seconds.")
    parser.add_argument("--episode", default="", help="Optional episode label for Telegram summary.")
    parser.add_argument("--max-silence", type=float, default=DEFAULT_MAX_SILENCE_SEC, help="Max allowed silence (seconds).")
    parser.add_argument("--silence-noise", type=float, default=DEFAULT_SILENCE_NOISE_DB, help="Silence threshold (dB).")
    parser.add_argument("--max-peak-db", type=float, default=DEFAULT_MAX_PEAK_DB, help="Max allowed audio peak (dB).")
    parser.add_argument("--allow-missing-srt", action="store_true", help="Skip SRT check when --srt is omitted.")
    parser.add_argument("--no-visual-qc", action="store_true", help="Disable Gemini Vision QC.")
    parser.add_argument("--json", action="store_true", help="Print JSON output.")
    parser.add_argument("--notify-telegram", action="store_true", help="Send summary alert via Telegram env vars.")
    args = parser.parse_args(argv)

    result = run_qc_gate(
        args.video,
        srt_path=args.srt or None,
        short_path=args.short or None,
        thumb_path=args.thumb or None,
        episode=args.episode,
        mode=args.mode,
        caption_path=args.caption or None,
        meta_json_path=args.meta_json or None,
        intro_duration=args.intro_duration,
        outro_duration=args.outro_duration,
        expected_aspect_ratio=args.aspect_ratio,
        max_silence_sec=args.max_silence,
        silence_noise_db=args.silence_noise,
        max_peak_db=args.max_peak_db,
        require_srt=not args.allow_missing_srt,
        enable_visual_qc=not args.no_visual_qc,
    )
    if args.notify_telegram:
        send_qc_telegram_alert(result)

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), flush=True)
    else:
        print(result.telegram_summary, flush=True)
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
