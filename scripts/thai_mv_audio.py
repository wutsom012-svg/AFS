#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mode 11 — Thai 2D Aesthetic Lyric MV Shorts Audio Pipeline.

Features:
  - Priority audio ingestion: direct `audio_url` (MP3/M4A/WAV or Google Drive link) -> `youtube_url` via `yt-dlp`
    with optional `YT_COOKIES_B64` decoded to `/tmp/yt_cookies.txt` and `--extractor-args "youtube:player_client=android,web"`.
  - Fail-fast guard: aborts immediately with actionable guidance if download fails or YouTube triggers bot-check.
  - Auto-hook slicer (`auto_hook` | `manual`): RMS energy + onset density sliding window skipping first/last 10%,
    energy-dip boundary snapping, 30-55s duration clamp (default 45s), fade-in 0.8s / fade-out 1.5s.
  - Audio style (`original` | `subtle_sped_up` +3% via `asetrate=48000*1.03,aresample=48000`).
  - Music mastering: 48kHz stereo AAC 192k normalized to -16.0..-14.0 LUFS, TP <= -1.0 dBTP (zero voice ducking).
  - Vocal-focus temp copy (`highpass=f=180,lowpass=f=3800,afftdn`) strictly for Gemini lyric/timestamp extraction.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import wave
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

import numpy as np
import requests

MIN_CLIP_DURATION_SEC = 30.0
MAX_CLIP_DURATION_SEC = 55.0
DEFAULT_CLIP_DURATION_SEC = 45.0
FADE_IN_SEC = 0.8
FADE_OUT_SEC = 1.5
SUBTLE_SPED_UP_FACTOR = 1.03
MASTER_SAMPLE_RATE = 48000
MASTER_BITRATE = "192k"
MASTER_TARGET_LUFS = -15.0
MASTER_TRUE_PEAK_DB = -1.5
MASTER_LRA = 11.0
VOCAL_FOCUS_FILTER = "highpass=f=180,lowpass=f=3800,afftdn"
DEFAULT_COOKIES_TMP = Path("/tmp/yt_cookies.txt")

_BOT_CHECK_PATTERNS = (
    "sign in to confirm you're not a bot",
    "sign in to confirm you\u2019re not a bot",
    "confirm you are not a bot",
    "use --cookies-from-browser or --cookies",
    "http error 429",
    "too many requests",
    "login required",
    "age-restricted",
    "private video",
    "video unavailable",
)


class AudioExtractionError(RuntimeError):
    """Fail-fast error raised when source audio cannot be downloaded or decoded."""


def clamp_clip_duration(duration_sec: Union[float, int, str, None]) -> float:
    """Clamp clip duration into [30.0, 55.0] seconds (default 45.0s)."""
    try:
        val = float(str(duration_sec).strip()) if duration_sec is not None and str(duration_sec).strip() else DEFAULT_CLIP_DURATION_SEC
    except Exception:
        val = DEFAULT_CLIP_DURATION_SEC
    if not math.isfinite(val):
        val = DEFAULT_CLIP_DURATION_SEC
    return round(max(MIN_CLIP_DURATION_SEC, min(MAX_CLIP_DURATION_SEC, val)), 2)


def normalize_google_drive_url(url: str) -> str:
    """Convert Google Drive view/share URLs into direct download URLs."""
    u = str(url or "").strip()
    if not u:
        return ""
    if "drive.google.com" not in u and "docs.google.com" not in u:
        return u
    m = re.search(r"/file/d/([A-Za-z0-9_-]{10,})", u)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    parsed = urllib.parse.urlparse(u)
    qs = urllib.parse.parse_qs(parsed.query)
    fid = (qs.get("id") or [""])[0].strip()
    if fid:
        return f"https://drive.google.com/uc?export=download&id={fid}"
    return u


def decode_yt_cookies_b64(
    cookies_b64: Optional[str] = None,
    dest_path: Union[str, Path] = DEFAULT_COOKIES_TMP,
) -> Optional[Path]:
    """Decode `YT_COOKIES_B64` (if non-empty) to `/tmp/yt_cookies.txt`."""
    raw = str(cookies_b64 if cookies_b64 is not None else os.environ.get("YT_COOKIES_B64", "")).strip()
    if not raw:
        return None
    try:
        decoded = base64.b64decode(raw)
        if not decoded.strip():
            return None
        out = Path(dest_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(decoded)
        return out
    except Exception as ex:
        raise AudioExtractionError(
            f"❌ Decode secret YT_COOKIES_B64 ไม่สำเร็จ ({type(ex).__name__}) — "
            "กรุณาตรวจสอบค่า Base64 หรือใช้ audio_url โดยตรง"
        ) from ex


def probe_audio_duration(audio_path: Union[str, Path]) -> float:
    """Return audio duration in seconds via ffprobe, or 0.0 on failure."""
    try:
        r = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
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


def download_direct_audio(
    audio_url: str,
    dest_dir: Union[str, Path],
    *,
    timeout: int = 90,
) -> Path:
    """Download direct MP3/M4A/WAV or Google Drive audio file (or copy local path)."""
    raw = str(audio_url or "").strip()
    if not raw:
        raise AudioExtractionError("ไม่พบ audio_url")

    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Local path support (helpful for local runs and offline tests)
    local_p = Path(raw)
    if local_p.is_file() and local_p.stat().st_size > 0:
        ext = local_p.suffix.lower() if local_p.suffix else ".wav"
        dst = out_dir / f"source_audio{ext}"
        if local_p.resolve() != dst.resolve():
            shutil.copy2(local_p, dst)
        return dst

    eff_url = normalize_google_drive_url(raw)
    session = requests.Session()
    try:
        resp = session.get(eff_url, stream=True, timeout=timeout, allow_redirects=True)
    except Exception as ex:
        raise AudioExtractionError(
            f"❌ โหลดเสียงจาก audio_url ไม่สำเร็จ ({type(ex).__name__}: {str(ex)[:120]}) — "
            "กรุณาตรวจสอบลิงก์ audio_url ให้เป็นลิงก์ดาวน์โหลดไฟล์เสียงโดยตรง"
        ) from ex

    if resp.status_code != 200:
        raise AudioExtractionError(
            f"❌ โหลดเสียงจาก audio_url ไม่สำเร็จ (HTTP {resp.status_code}) — "
            "กรุณาตรวจสอบสิทธิ์แชร์ไฟล์ (Anyone with the link) หรือส่งลิงก์ MP3/M4A/WAV โดยตรง"
        )

    ctype = str(resp.headers.get("content-type") or "").lower()
    if "text/html" in ctype and "drive.google.com" in eff_url:
        html = resp.text
        m_conf = re.search(r"confirm=([0-9A-Za-z_-]+)", html)
        m_uuid = re.search(r'name="uuid"\s+value="([^"]+)"', html)
        parsed = urllib.parse.urlparse(eff_url)
        fid = (urllib.parse.parse_qs(parsed.query).get("id") or [""])[0]
        if fid:
            confirm_url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm={m_conf.group(1) if m_conf else 't'}"
            if m_uuid:
                confirm_url += f"&uuid={m_uuid.group(1)}"
            resp = session.get(confirm_url, stream=True, timeout=timeout, allow_redirects=True)
            ctype = str(resp.headers.get("content-type") or "").lower()

    if "text/html" in ctype:
        raise AudioExtractionError(
            "❌ ลิงก์ audio_url คืนหน้า HTML แทนไฟล์เสียง — "
            "กรุณาใช้ลิงก์ไฟล์ MP3/M4A/WAV โดยตรง หรือตั้งค่า Google Drive เป็น Anyone with the link"
        )

    ext = ".mp3"
    path_ext = Path(urllib.parse.urlparse(eff_url).path).suffix.lower()
    if path_ext in (".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus", ".webm"):
        ext = path_ext
    elif "wav" in ctype:
        ext = ".wav"
    elif "mp4" in ctype or "m4a" in ctype or "aac" in ctype:
        ext = ".m4a"
    elif "ogg" in ctype:
        ext = ".ogg"

    dst = out_dir / f"source_audio{ext}"
    total = 0
    with open(dst, "wb") as f:
        for chunk in resp.iter_content(chunk_size=65536):
            if chunk:
                f.write(chunk)
                total += len(chunk)

    if total < 2048:
        raise AudioExtractionError(
            f"❌ ไฟล์เสียงจาก audio_url เล็กผิดปกติ ({total} bytes) — กรุณาตรวจสอบลิงก์ audio_url"
        )
    return dst


def download_youtube_audio(
    youtube_url: str,
    dest_dir: Union[str, Path],
    *,
    cookies_b64: Optional[str] = None,
    cookies_path: Union[str, Path] = DEFAULT_COOKIES_TMP,
    timeout: int = 180,
) -> Tuple[Path, Dict[str, Any]]:
    """Download audio from YouTube via `yt-dlp` with Fail-Fast bot-check detection."""
    url = str(youtube_url or "").strip()
    if not url:
        raise AudioExtractionError("ไม่พบ youtube_url")

    yt_dlp_bin = shutil.which("yt-dlp")
    if not yt_dlp_bin:
        raise AudioExtractionError(
            "❌ ไม่พบโปรแกรม yt-dlp ในระบบ — กรุณาติดตั้ง yt-dlp หรือระบุ audio_url แทน"
        )

    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_tpl = str(out_dir / "yt_source.%(ext)s")

    cookie_file = decode_yt_cookies_b64(cookies_b64=cookies_b64, dest_path=cookies_path)

    cmd = [
        yt_dlp_bin,
        "--no-playlist",
        "--no-warnings",
        "--extractor-args", "youtube:player_client=android,web",
        "-f", "bestaudio/best",
        "-x", "--audio-format", "wav",
        "--write-info-json",
        "-o", out_tpl,
    ]
    if cookie_file is not None and cookie_file.is_file():
        cmd.extend(["--cookies", str(cookie_file)])
    cmd.append(url)

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as ex:
        raise AudioExtractionError(
            "❌ ดาวน์โหลดเสียงจาก YouTube หมดเวลา (timeout) — กรุณาใส่ audio_url หรือตั้ง secret YT_COOKIES_B64"
        ) from ex

    combined_err = f"{proc.stderr or ''}\n{proc.stdout or ''}".strip()
    low_err = combined_err.lower()
    if proc.returncode != 0:
        is_bot = any(pat in low_err for pat in _BOT_CHECK_PATTERNS)
        if is_bot:
            raise AudioExtractionError(
                "❌ โดน YouTube bot-check / ต้องยืนยันตัวตน — หยุดงานทันที (Fail-Fast) ไม่รัน Playwright ต่อ! "
                "วิธีแก้: ใส่ลิงก์ไฟล์เสียงตรงใน `audio_url` (MP3/M4A/WAV หรือ Google Drive) หรือตั้ง secret `YT_COOKIES_B64`"
            )
        raise AudioExtractionError(
            f"❌ โหลดเสียงจาก YouTube ไม่สำเร็จ (exit {proc.returncode}): {combined_err[:240]} — "
            "กรุณาใส่ `audio_url` หรือตั้ง secret `YT_COOKIES_B64`"
        )

    audio_files = [
        p for p in sorted(out_dir.glob("yt_source.*"))
        if p.suffix.lower() in (".wav", ".mp3", ".m4a", ".opus", ".webm", ".ogg", ".flac", ".aac")
        and p.stat().st_size > 2048
    ]
    if not audio_files:
        raise AudioExtractionError(
            "❌ yt-dlp จบงานแต่ไม่พบไฟล์เสียงที่ใช้งานได้ — กรุณาใส่ `audio_url` หรือตั้ง secret `YT_COOKIES_B64`"
        )

    meta: Dict[str, Any] = {}
    info_json = out_dir / "yt_source.info.json"
    if info_json.is_file():
        try:
            raw_meta = json.loads(info_json.read_text(encoding="utf-8"))
            meta = {
                "title": str(raw_meta.get("track") or raw_meta.get("title") or "").strip(),
                "artist": str(raw_meta.get("artist") or raw_meta.get("uploader") or raw_meta.get("channel") or "").strip(),
                "duration": float(raw_meta.get("duration") or 0.0),
            }
        except Exception:
            meta = {}
    return audio_files[0], meta


def acquire_source_audio(
    *,
    audio_url: str = "",
    youtube_url: str = "",
    dest_dir: Union[str, Path],
    cookies_b64: Optional[str] = None,
) -> Tuple[Path, Dict[str, Any]]:
    """Acquire source audio prioritizing `audio_url` first, then `youtube_url` with Fail-Fast."""
    a_url = str(audio_url or "").strip()
    y_url = str(youtube_url or "").strip()
    if not a_url and not y_url:
        raise AudioExtractionError(
            "❌ กรุณาระบุ `audio_url` (แนะนำ — MP3/M4A/WAV หรือลิงก์ Google Drive) หรือ `youtube_url`"
        )
    if a_url:
        p = download_direct_audio(a_url, dest_dir)
        dur = probe_audio_duration(p)
        if dur <= 1.0:
            raise AudioExtractionError(
                f"❌ ไฟล์เสียงจาก audio_url เสียหายหรือสั้นเกินไป ({dur:.2f}s) — กรุณาตรวจสอบไฟล์ต้นทาง"
            )
        return p, {"source": "audio_url", "duration": dur, "title": "", "artist": ""}

    p, meta = download_youtube_audio(y_url, dest_dir, cookies_b64=cookies_b64)
    dur = probe_audio_duration(p)
    if dur <= 1.0:
        raise AudioExtractionError(
            f"❌ ไฟล์เสียงจาก youtube_url เสียหายหรือสั้นเกินไป ({dur:.2f}s) — กรุณาใส่ `audio_url` หรือตั้ง `YT_COOKIES_B64`"
        )
    meta["source"] = "youtube_url"
    meta["duration"] = dur
    return p, meta


def _decode_mono_pcm(audio_path: Union[str, Path], sample_rate: int = 16000) -> Tuple[np.ndarray, int]:
    """Decode any audio file to normalized float32 mono PCM array via FFmpeg."""
    with tempfile.TemporaryDirectory(prefix="mv_pcm_") as td:
        wav_p = Path(td) / "mono.wav"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(audio_path),
                "-vn", "-ac", "1", "-ar", str(int(sample_rate)),
                "-c:a", "pcm_s16le",
                str(wav_p),
            ],
            check=True,
        )
        with wave.open(str(wav_p), "rb") as wf:
            n_frames = wf.getnframes()
            sr = wf.getframerate()
            raw = wf.readframes(n_frames)
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return arr, sr


def find_best_hook_window(
    samples: np.ndarray,
    sample_rate: int,
    target_duration_sec: float = DEFAULT_CLIP_DURATION_SEC,
    *,
    edge_skip_ratio: float = 0.10,
    hop_sec: float = 0.25,
) -> Tuple[float, float, Dict[str, Any]]:
    """Locate the highest-energy chorus/hook window skipping first/last 10%, snapped to local energy dips."""
    sr = max(1000, int(sample_rate))
    total_dur = len(samples) / float(sr)
    if total_dur <= 0.1:
        return 0.0, 0.0, {"reason": "empty"}

    win_dur = min(clamp_clip_duration(target_duration_sec), total_dur)
    if total_dur <= win_dur + 1.0:
        return 0.0, round(total_dur, 3), {"total_duration": round(total_dur, 3), "snapped": False}

    hop = max(256, int(round(sr * hop_sec)))
    frame_len = max(hop * 2, int(round(sr * 0.50)))
    n_frames = max(1, (len(samples) - frame_len) // hop + 1)

    rms = np.zeros(n_frames, dtype=np.float32)
    for i in range(n_frames):
        seg = samples[i * hop : i * hop + frame_len]
        rms[i] = float(np.sqrt(np.mean(seg * seg) + 1e-12))

    # Onset density proxy: positive first-order energy flux normalized by median
    diff = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    rms_norm = rms / (float(np.max(rms)) + 1e-9)
    onset_norm = diff / (float(np.max(diff)) + 1e-9)
    score_curve = 0.68 * rms_norm + 0.32 * onset_norm

    win_frames = max(1, int(round(win_dur / hop_sec)))
    min_start_sec = total_dur * float(edge_skip_ratio)
    max_end_sec = total_dur * (1.0 - float(edge_skip_ratio))
    if max_end_sec - min_start_sec < win_dur:
        # Song is too short to skip 10% on both sides while keeping full target window
        margin = max(0.0, (total_dur - win_dur) * 0.5)
        min_start_sec = min(min_start_sec, margin)
        max_end_sec = total_dur - min_start_sec

    min_idx = max(0, int(round(min_start_sec / hop_sec)))
    max_start_idx = max(min_idx, min(n_frames - win_frames, int(round((max_end_sec - win_dur) / hop_sec))))

    csum = np.concatenate(([0.0], np.cumsum(score_curve, dtype=np.float64)))
    best_idx = min_idx
    best_score = -1.0
    for idx in range(min_idx, max_start_idx + 1):
        end_i = min(n_frames, idx + win_frames)
        val = float(csum[end_i] - csum[idx]) / max(1, end_i - idx)
        if val > best_score:
            best_score = val
            best_idx = idx

    # Snap start boundary to nearby local RMS energy dip within +/- 1.5s
    snap_radius = max(1, int(round(1.5 / hop_sec)))
    s_lo = max(min_idx, best_idx - snap_radius)
    s_hi = min(max_start_idx, best_idx + snap_radius)
    if s_hi >= s_lo:
        dip_offset = int(np.argmin(rms[s_lo : s_hi + 1]))
        snapped_idx = s_lo + dip_offset
    else:
        snapped_idx = best_idx

    start_sec = round(max(0.0, snapped_idx * hop_sec), 3)
    end_sec = round(min(total_dur, start_sec + win_dur), 3)
    eff_dur = round(max(1.0, end_sec - start_sec), 3)
    return start_sec, eff_dur, {
        "total_duration": round(total_dur, 3),
        "raw_best_start_sec": round(best_idx * hop_sec, 3),
        "snapped_start_sec": start_sec,
        "peak_score": round(best_score, 4),
        "snapped": snapped_idx != best_idx,
    }


def _parse_loudnorm_json(stderr_text: str) -> Dict[str, float]:
    matches = re.findall(r"\{[\s\S]*?\}", str(stderr_text or ""))
    for raw in reversed(matches):
        try:
            obj = json.loads(raw)
            if "input_i" in obj and "input_tp" in obj:
                return {
                    "input_i": float(obj["input_i"]),
                    "input_tp": float(obj["input_tp"]),
                    "input_lra": float(obj.get("input_lra", 7.0)),
                    "input_thresh": float(obj.get("input_thresh", -26.0)),
                    "target_offset": float(obj.get("target_offset", 0.0)),
                }
        except Exception:
            continue
    return {}


def measure_audio_loudness(audio_path: Union[str, Path], *, timeout: int = 90) -> Dict[str, float]:
    """Measure integrated LUFS and true peak (dBTP) using FFmpeg EBU R128 loudnorm analysis."""
    cmd = [
        "ffmpeg", "-hide_banner", "-nostats",
        "-i", str(audio_path),
        "-vn",
        "-af", f"loudnorm=I={MASTER_TARGET_LUFS}:TP={MASTER_TRUE_PEAK_DB}:LRA={MASTER_LRA}:print_format=json",
        "-f", "null", "-",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    parsed = _parse_loudnorm_json(r.stderr or "")
    return {
        "integrated_lufs": round(parsed.get("input_i", -99.0), 2),
        "true_peak_dbtp": round(parsed.get("input_tp", -99.0), 2),
        "lra": round(parsed.get("input_lra", 0.0), 2),
    }


def create_vocal_focus_copy(
    src_audio: Union[str, Path],
    out_audio: Union[str, Path],
) -> Path:
    """Create a vocal-focused temporary audio copy (`highpass=f=180,lowpass=f=3800,afftdn`) for Gemini lyric sync."""
    out_p = Path(out_audio)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    ext = out_p.suffix.lower()
    codec_args = ["-c:a", "pcm_s16le"] if ext == ".wav" else ["-c:a", "libmp3lame", "-b:a", "64k"]
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(src_audio),
        "-vn",
        "-af", VOCAL_FOCUS_FILTER,
        "-ac", "1",
        "-ar", "16000",
        *codec_args,
        str(out_p),
    ]
    subprocess.run(cmd, check=True)
    return out_p


def slice_and_master_music(
    source_audio: Union[str, Path],
    out_master_m4a: Union[str, Path],
    *,
    clip_mode: str = "auto_hook",
    start_sec: float = 0.0,
    duration_sec: float = DEFAULT_CLIP_DURATION_SEC,
    audio_style: str = "original",
    vocal_focus_out: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Slice hook/manual clip, apply optional subtle_sped_up (+3%), master to 48kHz stereo AAC -15 LUFS, and build vocal copy."""
    src = Path(source_audio)
    if not src.is_file():
        raise AudioExtractionError(f"ไม่พบไฟล์เสียงต้นทาง: {src}")

    eff_mode = str(clip_mode or "auto_hook").strip().lower()
    if eff_mode not in ("auto_hook", "manual"):
        eff_mode = "auto_hook"

    eff_style = str(audio_style or "original").strip().lower()
    if eff_style not in ("original", "subtle_sped_up"):
        eff_style = "original"

    target_dur = clamp_clip_duration(duration_sec)
    total_dur = probe_audio_duration(src)
    if total_dur <= 1.0:
        raise AudioExtractionError(f"อ่านความยาวไฟล์เสียงไม่สำเร็จ: {src}")

    # Account for +3% speed-up when slicing raw segment so final mastered duration matches target_dur
    speed_factor = SUBTLE_SPED_UP_FACTOR if eff_style == "subtle_sped_up" else 1.0
    raw_slice_dur = min(total_dur, target_dur * speed_factor)

    hook_diag: Dict[str, Any] = {}
    if eff_mode == "auto_hook":
        samples, sr = _decode_mono_pcm(src, sample_rate=16000)
        sel_start, sel_raw_dur, hook_diag = find_best_hook_window(samples, sr, target_duration_sec=raw_slice_dur)
    else:
        sel_start = max(0.0, float(start_sec or 0.0))
        if sel_start >= max(0.0, total_dur - 5.0):
            sel_start = max(0.0, total_dur - raw_slice_dur)
        sel_raw_dur = min(raw_slice_dur, max(1.0, total_dur - sel_start))

    out_m4a = Path(out_master_m4a)
    out_m4a.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mv_master_") as td:
        td_p = Path(td)
        pre_wav = td_p / "pre_master.wav"

        # Step 1: Slice, optional subtle_sped_up (+3% pitch+tempo via asetrate/aresample), and smooth fades
        # Note: convert to 48kHz stereo BEFORE asetrate=48000*1.03,aresample=48000 for exact +3% shift
        est_out_dur = sel_raw_dur / speed_factor
        fade_in = min(FADE_IN_SEC, est_out_dur * 0.15)
        fade_out = min(FADE_OUT_SEC, est_out_dur * 0.25)
        fade_out_st = max(0.0, est_out_dur - fade_out)

        af_parts = [
            f"aformat=sample_fmts=fltp:sample_rates={MASTER_SAMPLE_RATE}:channel_layouts=stereo",
        ]
        if eff_style == "subtle_sped_up":
            af_parts.append(f"asetrate={MASTER_SAMPLE_RATE}*{SUBTLE_SPED_UP_FACTOR:.2f}")
            af_parts.append(f"aresample={MASTER_SAMPLE_RATE}")
        af_parts.append(f"afade=t=in:st=0:d={fade_in:.2f}")
        af_parts.append(f"afade=t=out:st={fade_out_st:.3f}:d={fade_out:.2f}")

        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-ss", f"{sel_start:.3f}",
                "-t", f"{sel_raw_dur:.3f}",
                "-i", str(src),
                "-vn",
                "-af", ",".join(af_parts),
                "-ar", str(MASTER_SAMPLE_RATE),
                "-ac", "2",
                "-c:a", "pcm_s16le",
                str(pre_wav),
            ],
            check=True,
        )

        # Step 2: Two-pass EBU R128 music mastering (-15.0 LUFS, TP=-1.5 dBTP, zero ducking)
        pass1 = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-nostats",
                "-i", str(pre_wav),
                "-af", f"loudnorm=I={MASTER_TARGET_LUFS}:TP={MASTER_TRUE_PEAK_DB}:LRA={MASTER_LRA}:print_format=json",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        stats = _parse_loudnorm_json(pass1.stderr or "")
        if stats and math.isfinite(stats.get("input_i", -99.0)) and stats["input_i"] > -65.0:
            ln_filter = (
                f"loudnorm=I={MASTER_TARGET_LUFS}:TP={MASTER_TRUE_PEAK_DB}:LRA={MASTER_LRA}:"
                f"measured_I={stats['input_i']:.2f}:measured_TP={stats['input_tp']:.2f}:"
                f"measured_LRA={stats['input_lra']:.2f}:measured_thresh={stats['input_thresh']:.2f}:"
                f"offset={stats['target_offset']:.2f}:linear=true"
            )
        else:
            ln_filter = f"loudnorm=I={MASTER_TARGET_LUFS}:TP={MASTER_TRUE_PEAK_DB}:LRA={MASTER_LRA}"

        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(pre_wav),
                "-vn",
                "-af", f"{ln_filter},alimiter=limit=0.89:level=disabled:attack=5:release=50",
                "-ar", str(MASTER_SAMPLE_RATE),
                "-ac", "2",
                "-c:a", "aac",
                "-b:a", MASTER_BITRATE,
                "-movflags", "+faststart",
                str(out_m4a),
            ],
            check=True,
        )

    final_dur = probe_audio_duration(out_m4a)
    loudness = measure_audio_loudness(out_m4a)

    vocal_path_str = ""
    if vocal_focus_out is not None:
        vp = create_vocal_focus_copy(out_m4a, vocal_focus_out)
        vocal_path_str = str(vp)

    return {
        "master_audio_path": str(out_m4a),
        "vocal_focus_path": vocal_path_str,
        "clip_mode": eff_mode,
        "audio_style": eff_style,
        "speed_factor": speed_factor,
        "source_duration_sec": round(total_dur, 3),
        "slice_start_sec": round(sel_start, 3),
        "slice_raw_duration_sec": round(sel_raw_dur, 3),
        "duration_sec": round(final_dur, 3),
        "sample_rate": MASTER_SAMPLE_RATE,
        "channels": 2,
        "bitrate": MASTER_BITRATE,
        "fade_in_sec": FADE_IN_SEC,
        "fade_out_sec": FADE_OUT_SEC,
        "integrated_lufs": loudness["integrated_lufs"],
        "true_peak_dbtp": loudness["true_peak_dbtp"],
        "hook_diag": hook_diag,
    }
