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
    sample_count: int = 2,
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
    if dur > 1.0 and sample_count >= 2:
        timestamps = [round(dur * 0.30, 2), round(dur * 0.70, 2)]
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


def run_visual_qc(
    video_path: Optional[Union[str, Path]] = None,
    short_path: Optional[Union[str, Path]] = None,
    thumb_path: Optional[Union[str, Path]] = None,
    *,
    keys: Optional[Sequence[str]] = None,
    model: str = VISUAL_QC_MODEL,
    timeout: int = 45,
) -> Dict[str, Any]:
    """Inspect real rendered frames from .mp4, _SHORT.mp4, and _thumb.jpg via Gemini Vision (free keys only)."""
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
            "double_subtitles": False,
            "wall_of_text": False,
            "text_clipping_or_unreadable": False,
            "issues": [],
            "details": "",
            "model": "",
            "frames_checked": [],
        }

    visual_items: List[Tuple[str, str]] = []
    with tempfile.TemporaryDirectory(prefix="visqc_") as td:
        td_p = Path(td)
        if video_path is not None and str(video_path).strip():
            visual_items.extend(
                _capture_video_frames_b64(Path(video_path), 960, td_p, "main_video", sample_count=2)
            )
        if short_path is not None and str(short_path).strip():
            visual_items.extend(
                _capture_video_frames_b64(Path(short_path), 540, td_p, "short_9x16", sample_count=2)
            )
        if thumb_path is not None and str(thumb_path).strip():
            tb64 = _thumbnail_to_b64(Path(thumb_path), max_dim=640)
            if tb64:
                visual_items.append(("youtube_thumb", tb64))

    if not visual_items:
        return {
            "skipped": True,
            "reason": "no_visual_inputs",
            "passed": True,
            "double_subtitles": False,
            "wall_of_text": False,
            "text_clipping_or_unreadable": False,
            "issues": [],
            "details": "",
            "model": "",
            "frames_checked": [],
        }

    labels = [lbl for lbl, _ in visual_items]
    prompt = (
        "คุณคือผู้ตรวจสอบคุณภาพภาพและซับไตเติล (Visual QC) ของวิดีโอ YouTube / Shorts\n"
        f"ภาพที่แนบตามลำดับ: {', '.join(labels)}\n"
        "ตรวจหาความผิดปกติ 3 ข้อต่อไปนี้อย่างเคร่งครัด:\n"
        "1. double_subtitles: มีซับไตเติลซ้อนกัน 2 ชั้น หรือมีตัวหนังสือซับเดิม+ซับใหม่ทับซ้อนกันหรือไม่\n"
        "2. wall_of_text: มีซับไตเติลคำบรรยายด้านล่างบนจอเกิน 2 บรรทัดพร้อมกัน (>2 บรรทัด) หรือข้อความยาวอัดแน่นเต็มจอจนรกหรือไม่ (ไม่นับการ์ดสรุปหัวข้อ/บูลเล็ตมีกรอบด้านบนจอที่มี 2-3 ข้อสั้นๆ หรือป้ายชื่อช่อง/ชื่อผู้พูด)\n"
        "3. text_clipping_or_unreadable: มีข้อความบนวิดีโอ/Shorts/ปก ถูกตัดขอบ ล้นจอ จมพื้นหลัง อ่านไม่ออก หรือโดนมุมขวาล่าง timestamp ทับหรือไม่\n\n"
        "ตอบกลับเป็น JSON object เท่านั้น:\n"
        "{\n"
        '  "double_subtitles": false,\n'
        '  "wall_of_text": false,\n'
        '  "text_clipping_or_unreadable": false,\n'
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
            "double_subtitles": False,
            "wall_of_text": False,
            "text_clipping_or_unreadable": False,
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
            "double_subtitles": False,
            "wall_of_text": False,
            "text_clipping_or_unreadable": False,
            "issues": [],
            "details": "",
            "model": "",
            "frames_checked": labels,
        }

    data = meta["value"]
    dbl = _coerce_bool(data.get("double_subtitles"))
    wall = _coerce_bool(data.get("wall_of_text"))
    clip = _coerce_bool(data.get("text_clipping_or_unreadable"))
    details = _clean_thai_punctuation(data.get("summary") or "")
    vis_issues: List[str] = []
    if dbl:
        vis_issues.append("ตรวจพบซับซ้อนกัน 2 ชั้น (double_subtitles)")
    if wall:
        vis_issues.append("ตรวจพบซับเกิน 2 บรรทัดเป็นกำแพงตัวหนังสือ (wall_of_text)")
    if clip:
        vis_issues.append("ตรวจพบข้อความถูกตัดขอบหรืออ่านไม่ออก (text_clipping_or_unreadable)")

    return {
        "skipped": False,
        "reason": "",
        "passed": len(vis_issues) == 0,
        "double_subtitles": dbl,
        "wall_of_text": wall,
        "text_clipping_or_unreadable": clip,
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
    vis_qc = metrics.get("visual_qc")

    dur_txt = f"{dur:.1f}s" if isinstance(dur, (int, float)) else "-"
    sil_txt = f"{max_sil:.2f}s" if isinstance(max_sil, (int, float)) else "-"
    srt_txt = f"{cue_cnt} cues" if isinstance(cue_cnt, int) else "-"
    if isinstance(max_vol, (int, float)):
        vol_txt = "-inf dB" if max_vol == float("-inf") else f"{max_vol:.2f} dB"
    else:
        vol_txt = "-"

    if result.passed:
        lines = [
            f"✅ QC PASS | {label}",
            f"- ความยาววิดีโอ: {dur_txt}",
            f"- ช่วงเงียบสูงสุด: {sil_txt} (เกณฑ์ <= {max_silence_sec:.1f}s)",
            f"- ซับไตเติล SRT: {srt_txt}",
            f"- Audio peak: {vol_txt} (เกณฑ์ <= {max_peak_db:.1f} dB)",
        ]
        if isinstance(vis_qc, dict) and not vis_qc.get("skipped"):
            lines.append(f"- Vision QC: PASS ({vis_qc.get('model') or VISUAL_QC_MODEL})")
        lines.append("พร้อมส่งออกและอัปโหลด")
    else:
        lines = [
            f"❌ QC FAILED | {label}",
            f"พบปัญหา {len(result.issues)} รายการ:",
        ]
        for idx, issue in enumerate(result.issues, start=1):
            lines.append(f"{idx}. {_clean_thai_punctuation(issue)}")
        lines.append(
            f"ข้อมูลตรวจวัด: ความยาว={dur_txt} | เงียบสูงสุด={sil_txt} | SRT={srt_txt} | Peak={vol_txt}"
        )

    return _clean_thai_punctuation("\n".join(lines))[:4000]


def run_qc_gate(
    video_path: Union[str, Path],
    srt_path: Optional[Union[str, Path]] = None,
    *,
    short_path: Optional[Union[str, Path]] = None,
    thumb_path: Optional[Union[str, Path]] = None,
    episode: str = "",
    max_silence_sec: float = DEFAULT_MAX_SILENCE_SEC,
    silence_noise_db: float = DEFAULT_SILENCE_NOISE_DB,
    max_peak_db: float = DEFAULT_MAX_PEAK_DB,
    require_srt: bool = True,
    enable_visual_qc: bool = True,
    notify_on_fail: bool = True,
    timeout: int = 120,
) -> QCResult:
    """Run all pre-delivery QC checks (duration, silence, SRT, peak, and Gemini Vision QC)."""
    vp = Path(video_path)
    issues: List[str] = []
    metrics: Dict[str, Any] = {}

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

    # 2) Silence detect (> 3.0s)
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
    else:
        metrics["max_silence_sec"] = None
        metrics["abnormal_silences"] = []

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

    # 5) Gemini Vision QC (free keys only; graceful skip when GEMINI_API_KEYS is unset)
    vis_res: Dict[str, Any] = {"skipped": True, "reason": "disabled", "passed": True, "issues": []}
    if enable_visual_qc:
        vis_res = run_visual_qc(
            vp if can_scan_video else None,
            short_path=short_path,
            thumb_path=thumb_path,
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
    if vis_failed and notify_on_fail:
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
        description="Run automated pre-delivery QC gate checks on video, SRT, Short, and thumbnail files."
    )
    parser.add_argument("--video", required=True, help="Video file path to validate.")
    parser.add_argument("--srt", default="", help="SRT subtitle file path to validate.")
    parser.add_argument("--short", default="", help="Optional 9:16 _SHORT.mp4 file for Vision QC.")
    parser.add_argument("--thumb", default="", help="Optional _thumb.jpg file for Vision QC.")
    parser.add_argument("--episode", default="", help="Optional episode label for Telegram summary.")
    parser.add_argument("--max-silence", type=float, default=DEFAULT_MAX_SILENCE_SEC, help="Max allowed silence (seconds).")
    parser.add_argument("--silence-noise", type=float, default=DEFAULT_SILENCE_NOISE_DB, help="Silence threshold (dB).")
    parser.add_argument("--max-peak-db", type=float, default=DEFAULT_MAX_PEAK_DB, help="Max allowed audio peak (dB).")
    parser.add_argument("--allow-missing-srt", action="store_true", help="Skip SRT check when --srt is omitted.")
    parser.add_argument("--json", action="store_true", help="Print JSON output.")
    parser.add_argument("--notify-telegram", action="store_true", help="Send summary alert via Telegram env vars.")
    args = parser.parse_args(argv)

    result = run_qc_gate(
        args.video,
        srt_path=args.srt or None,
        short_path=args.short or None,
        thumb_path=args.thumb or None,
        episode=args.episode,
        max_silence_sec=args.max_silence,
        silence_noise_db=args.silence_noise,
        max_peak_db=args.max_peak_db,
        require_srt=not args.allow_missing_srt,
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
