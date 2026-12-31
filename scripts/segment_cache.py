#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Episode segment cache manager for surgical line patching (modes 01, 02, 03, 09).

Stores per-episode:
  - ``episode_manifest.json`` (mode, episode_id, bgm_path, segments[])
  - ``audio/seg_001.wav`` ... ``audio/seg_NNN.wav``
  - ``images/scene_001.<ext>`` ... (deduplicated by resolved source path)
  - ``subtitles.srt`` (valid SRT generated from ``text_display``)

Supports packing/unpacking as zip archives or folders for GitHub Actions Artifacts
with ``retention-days: 14``.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import wave
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_FILENAME = "episode_manifest.json"
DEFAULT_CACHE_ROOT = REPO_ROOT / "_segment_cache"
ARTIFACT_RETENTION_DAYS = 14
SCHEMA_VERSION = 1

_MODE_ALIASES: Dict[str, str] = {
    "01": "01",
    "1": "01",
    "AUDIOBOOK": "01",
    "BOOK_FILE": "01",
    "DUAL_MOM_SON": "01",
    "SINGLE_MOM": "01",
    "SINGLE_MALE": "01",
    "02": "02",
    "2": "02",
    "TRIPITAKA": "02",
    "TRIPITAKA_SERIES": "02",
    "SUTTACENTRAL": "02",
    "SUTTACENTRAL_VERBATIM": "02",
    "GROUNDED_STORYTELLING": "02",
    "03": "03",
    "3": "03",
    "HISTORY": "03",
    "HISTORY_LONGFORM": "03",
    "PROMPT_HISTORY": "03",
    "05": "05",
    "5": "05",
    "PSYCH_COMEDY": "05",
    "PSYCH_COMEDY_2D": "05",
    "TON_FREESTYLE_TALK": "05",
    "07": "07",
    "7": "07",
    "SHADIAN": "07",
    "SHADIAN_2D": "07",
    "SHADIAN_ASSET_DIRECTOR": "07",
    "08": "08",
    "8": "08",
    "ARCADE": "08",
    "ARCADE_ASMR": "08",
    "PHYSICS_ASMR": "08",
    "MATH_BATTLE": "08",
    "PHYSICS_GAME": "08",
    "COOKING_ASMR": "08",
    "09": "09",
    "9": "09",
    "ANIME": "09",
    "AUTO_ANIME": "09",
    "ANIME_MYSTERY_LEGEND": "09",
    "92": "92",
    "AUTO_COMPILATION": "92",
    "COMPILATION": "92",
}

_REQUIRED_TOP_KEYS = ("mode", "episode_id", "bgm_path", "segments")
_REQUIRED_SEG_KEYS = (
    "line_id",
    "text_display",
    "text_tts",
    "audio_path",
    "scene_image_path",
    "start_sec",
    "end_sec",
)


def normalize_mode_code(mode: str) -> str:
    """Normalize a mode number or engine alias into a canonical 2-digit code."""
    raw = str(mode or "").strip()
    if not raw:
        return ""
    up = raw.upper()
    if up in _MODE_ALIASES:
        return _MODE_ALIASES[up]
    if raw.isdigit():
        return raw.zfill(2)
    m = re.match(r"^(\d{1,2})\b", raw)
    if m:
        return m.group(1).zfill(2)
    return up


def safe_episode_slug(episode_id: str) -> str:
    """Return a filesystem- and artifact-safe identifier for ``episode_id``."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(episode_id or "episode")).strip("_.")
    return slug or "episode"


def artifact_name_for_episode(mode: str, episode_id: str) -> str:
    """Build the canonical GitHub Actions artifact name for a segment cache."""
    mode_code = normalize_mode_code(mode) or "00"
    return f"segment-cache-{mode_code}-{safe_episode_slug(episode_id)}"


def probe_wav_duration(path: Union[str, Path]) -> float:
    """Measure WAV duration via stdlib ``wave`` first, falling back to ``ffprobe``."""
    p = Path(path)
    if not p.is_file():
        return 0.0
    if p.suffix.lower() == ".wav":
        try:
            with wave.open(str(p), "rb") as wf:
                rate = wf.getframerate()
                frames = wf.getnframes()
                if rate > 0 and frames >= 0:
                    return round(frames / float(rate), 3)
        except Exception:
            pass
    try:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from shared_media_core import probe_media_duration

        return round(float(probe_media_duration(p, default=0.0, min_dur=0.0)), 3)
    except Exception:
        return 0.0


def _to_finite_float(value: Any, field_name: str) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError) as ex:
        raise ValueError(f"Invalid float for {field_name}: {value!r}") from ex
    if not math.isfinite(num):
        raise ValueError(f"Non-finite float for {field_name}: {value!r}")
    return num


def validate_manifest(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Validate ``episode_manifest.json`` structure and required fields."""
    if not isinstance(manifest, dict):
        raise ValueError("Manifest must be a JSON object")
    for key in _REQUIRED_TOP_KEYS:
        if key not in manifest:
            raise ValueError(f"Manifest missing required key: {key!r}")

    mode = normalize_mode_code(str(manifest.get("mode") or ""))
    if not mode:
        raise ValueError("Manifest 'mode' must be a non-empty string")
    episode_id = str(manifest.get("episode_id") or "").strip()
    if not episode_id:
        raise ValueError("Manifest 'episode_id' must be a non-empty string")
    if not isinstance(manifest.get("bgm_path"), str):
        raise ValueError("Manifest 'bgm_path' must be a string")

    raw_segs = manifest.get("segments")
    if not isinstance(raw_segs, list) or not raw_segs:
        raise ValueError("Manifest 'segments' must be a non-empty list")

    seen_ids = set()
    for idx, seg in enumerate(raw_segs, start=1):
        if not isinstance(seg, dict):
            raise ValueError(f"Segment #{idx} must be a dict")
        for key in _REQUIRED_SEG_KEYS:
            if key not in seg:
                raise ValueError(f"Segment #{idx} missing required key: {key!r}")
        raw_lid = seg.get("line_id")
        if isinstance(raw_lid, bool) or not isinstance(raw_lid, int) or raw_lid < 1:
            raise ValueError(f"Segment #{idx} has invalid line_id: {raw_lid!r}")
        if raw_lid in seen_ids:
            raise ValueError(f"Duplicate line_id in manifest: {raw_lid}")
        seen_ids.add(raw_lid)

        for str_key in ("text_display", "text_tts", "audio_path", "scene_image_path"):
            if not isinstance(seg.get(str_key), str):
                raise ValueError(f"Segment line_id={raw_lid} field {str_key!r} must be a string")

        st = _to_finite_float(seg.get("start_sec"), f"line_id={raw_lid}.start_sec")
        en = _to_finite_float(seg.get("end_sec"), f"line_id={raw_lid}.end_sec")
        if st < 0.0:
            raise ValueError(f"Segment line_id={raw_lid} start_sec must be >= 0 (got {st})")
        if en <= st:
            raise ValueError(f"Segment line_id={raw_lid} end_sec ({en}) must be > start_sec ({st})")

    return manifest


def recalculate_timeline(
    segments: Sequence[Dict[str, Any]],
    *,
    preserve_gaps: bool = True,
) -> List[Dict[str, Any]]:
    """Recalculate contiguous segment timestamps while preserving durations and optional gaps."""
    ordered = sorted((dict(s) for s in segments), key=lambda s: int(s["line_id"]))
    if not ordered:
        return []

    cursor = max(0.0, float(ordered[0].get("start_sec", 0.0)))
    prev_orig_end = max(0.0, float(ordered[0].get("end_sec", cursor)))

    result: List[Dict[str, Any]] = []
    for idx, seg in enumerate(ordered):
        orig_st = max(0.0, float(seg.get("start_sec", cursor)))
        orig_en = float(seg.get("end_sec", orig_st))
        dur = max(0.05, orig_en - orig_st)

        if idx > 0 and preserve_gaps:
            raw_gap = orig_st - prev_orig_end
            gap = max(0.0, min(2.0, raw_gap))
            cursor += gap

        seg["start_sec"] = round(cursor, 3)
        seg["end_sec"] = round(cursor + dur, 3)
        if seg["end_sec"] <= seg["start_sec"]:
            seg["end_sec"] = round(seg["start_sec"] + 0.05, 3)

        cursor = seg["end_sec"]
        prev_orig_end = orig_en
        result.append(seg)
    return result


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as SRT timestamp ``HH:MM:SS,mmm``."""
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def render_srt_from_segments(segments: Sequence[Dict[str, Any]]) -> str:
    """Render valid SRT content from segment display text and timestamps."""
    blocks: List[str] = []
    prev_start = 0.0
    ordered = sorted(segments, key=lambda s: int(s.get("line_id", 0)))
    cue_no = 0
    for seg in ordered:
        txt = str(seg.get("text_display") or seg.get("text") or "").strip()
        if not txt:
            continue
        st = max(prev_start, float(seg.get("start_sec", prev_start)))
        en = float(seg.get("end_sec", st + 0.5))
        if en <= st:
            en = st + 0.1
        st_ms = int(round(st * 1000.0))
        en_ms = int(round(en * 1000.0))
        if en_ms <= st_ms:
            en_ms = st_ms + 100
        cue_no += 1
        blocks.append(
            f"{cue_no}\n"
            f"{format_srt_timestamp(st_ms / 1000.0)} --> {format_srt_timestamp(en_ms / 1000.0)}\n"
            f"{txt}"
        )
        prev_start = st_ms / 1000.0
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def write_srt_from_manifest(manifest: Dict[str, Any], srt_path: Union[str, Path]) -> Path:
    """Write ``subtitles.srt`` (UTF-8) directly from a manifest dictionary."""
    out_p = Path(srt_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(render_srt_from_segments(manifest.get("segments") or []), encoding="utf-8")
    return out_p


def resolve_asset_path(cache_dir: Union[str, Path], asset_path: str) -> Optional[Path]:
    """Resolve a manifest asset path against ``cache_dir``, ``REPO_ROOT``, or absolute path."""
    raw = str(asset_path or "").strip()
    if not raw:
        return None
    p = Path(raw)
    if p.is_absolute():
        return p if p.is_file() else None
    c_cand = Path(cache_dir) / p
    if c_cand.is_file():
        return c_cand
    r_cand = REPO_ROOT / p
    if r_cand.is_file():
        return r_cand
    return None


def _convert_audio_to_wav(src: Path, dst_wav: Path, *, strict: bool = False) -> Path:
    """Copy a WAV directly or transcode non-WAV audio into 44.1kHz stereo PCM WAV."""
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() == ".wav":
        if src.resolve() != dst_wav.resolve():
            shutil.copy2(src, dst_wav)
        return dst_wav

    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-i",
        str(src),
        "-ar",
        "44100",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(dst_wav),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and dst_wav.is_file() and dst_wav.stat().st_size > 0:
            return dst_wav
        err = (r.stderr or r.stdout or f"exit {r.returncode}").strip()[:160]
        if strict:
            raise RuntimeError(f"FFmpeg WAV conversion failed for {src}: {err}")
        print(f"⚠️ [SegmentCache] FFmpeg WAV conversion failed ({err}) -> copying raw {src.name}", flush=True)
    except Exception as ex:
        if strict:
            raise
        print(f"⚠️ [SegmentCache] FFmpeg unavailable for {src.name} ({ex}) -> copying raw file", flush=True)

    fallback_dst = dst_wav.with_suffix(src.suffix.lower() or ".audio")
    if src.resolve() != fallback_dst.resolve():
        shutil.copy2(src, fallback_dst)
    return fallback_dst


def save_manifest(cache_dir: Union[str, Path], manifest: Dict[str, Any]) -> Path:
    """Validate and write ``episode_manifest.json`` atomically inside ``cache_dir``."""
    validate_manifest(manifest)
    c_dir = Path(cache_dir)
    c_dir.mkdir(parents=True, exist_ok=True)
    out_p = c_dir / MANIFEST_FILENAME
    tmp_p = c_dir / f".{MANIFEST_FILENAME}.tmp"
    tmp_p.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_p.replace(out_p)
    return out_p


def save_segment_cache(
    cache_dir: Union[str, Path],
    *,
    mode: str,
    episode_id: str,
    segments: Sequence[Dict[str, Any]],
    bgm_path: Union[str, Path] = "",
    title: str = "",
    aspect_ratio: str = "16:9",
    width: int = 1280,
    height: int = 720,
    fps: int = 24,
    voice_name: str = "",
    voice_speed: float = 1.0,
    voice_gender: str = "MALE",
    bgm_volume: float = 0.25,
    copy_assets: bool = True,
    copy_bgm: bool = False,
    write_srt: bool = True,
    strict_audio_convert: bool = False,
) -> Dict[str, Any]:
    """Persist segment WAVs, deduplicated scene images, manifest JSON, and SRT into ``cache_dir``."""
    mode_code = normalize_mode_code(mode)
    ep_id = str(episode_id or "").strip()
    if not mode_code or not ep_id:
        raise ValueError("Both 'mode' and 'episode_id' are required for save_segment_cache")
    if not segments:
        raise ValueError("At least one segment is required for save_segment_cache")

    c_dir = Path(cache_dir)
    audio_dir = c_dir / "audio"
    images_dir = c_dir / "images"
    c_dir.mkdir(parents=True, exist_ok=True)

    # Resolve/copy BGM path while keeping assets/bgm/* tracks repo-relative by default.
    stored_bgm = ""
    raw_bgm = str(bgm_path or "").strip()
    if raw_bgm:
        bgm_src = resolve_asset_path(c_dir, raw_bgm)
        if bgm_src is None and Path(raw_bgm).is_file():
            bgm_src = Path(raw_bgm)
        if bgm_src is not None and bgm_src.is_file():
            bgm_root = (REPO_ROOT / "assets" / "bgm").resolve()
            in_repo_bgm = False
            try:
                bgm_src.resolve().relative_to(bgm_root)
                in_repo_bgm = True
            except ValueError:
                in_repo_bgm = False

            if in_repo_bgm and not copy_bgm:
                stored_bgm = bgm_src.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
            else:
                bgm_dir = c_dir / "bgm"
                bgm_dir.mkdir(parents=True, exist_ok=True)
                bgm_dst = bgm_dir / bgm_src.name
                if bgm_src.resolve() != bgm_dst.resolve():
                    shutil.copy2(bgm_src, bgm_dst)
                stored_bgm = f"bgm/{bgm_src.name}"
        else:
            stored_bgm = raw_bgm

    copied_images: Dict[str, str] = {}
    built_segments: List[Dict[str, Any]] = []
    cursor = 0.0

    for idx, raw_seg in enumerate(segments, start=1):
        lid = int(raw_seg.get("line_id") or idx)
        text_display = str(raw_seg.get("text_display") if "text_display" in raw_seg else raw_seg.get("text") or "").strip()
        text_tts = str(raw_seg.get("text_tts") if "text_tts" in raw_seg else text_display).strip()

        raw_audio = str(raw_seg.get("audio_path") or "").strip()
        stored_audio = raw_audio
        audio_file_for_probe: Optional[Path] = None
        if raw_audio:
            src_audio = resolve_asset_path(c_dir, raw_audio)
            if src_audio is None and Path(raw_audio).is_file():
                src_audio = Path(raw_audio)
            if src_audio is not None and copy_assets:
                audio_dir.mkdir(parents=True, exist_ok=True)
                dst_wav = audio_dir / f"seg_{lid:03d}.wav"
                saved_audio = _convert_audio_to_wav(src_audio, dst_wav, strict=strict_audio_convert)
                stored_audio = saved_audio.relative_to(c_dir).as_posix()
                audio_file_for_probe = saved_audio
            elif src_audio is not None:
                audio_file_for_probe = src_audio

        raw_img = str(raw_seg.get("scene_image_path") or "").strip()
        stored_img = ""
        if raw_img:
            src_img = resolve_asset_path(c_dir, raw_img)
            if src_img is None and Path(raw_img).is_file():
                src_img = Path(raw_img)
            if src_img is not None and copy_assets:
                key = str(src_img.resolve())
                if key not in copied_images:
                    images_dir.mkdir(parents=True, exist_ok=True)
                    ext = src_img.suffix.lower() or ".jpg"
                    dst_name = f"scene_{len(copied_images) + 1:03d}{ext}"
                    dst_img = images_dir / dst_name
                    if src_img.resolve() != dst_img.resolve():
                        shutil.copy2(src_img, dst_img)
                    copied_images[key] = f"images/{dst_name}"
                stored_img = copied_images[key]
            else:
                stored_img = raw_img

        has_st = raw_seg.get("start_sec") is not None
        has_en = raw_seg.get("end_sec") is not None
        if has_st and has_en:
            st_sec = max(0.0, float(raw_seg["start_sec"]))
            en_sec = float(raw_seg["end_sec"])
            if en_sec <= st_sec:
                dur_fb = probe_wav_duration(audio_file_for_probe) if audio_file_for_probe else 0.0
                en_sec = st_sec + max(0.1, dur_fb)
        else:
            st_sec = cursor
            dur_val = float(raw_seg.get("duration") or 0.0)
            if dur_val <= 0.0 and audio_file_for_probe is not None:
                dur_val = probe_wav_duration(audio_file_for_probe)
            en_sec = st_sec + max(0.1, dur_val or 1.0)
        cursor = en_sec

        seg_entry: Dict[str, Any] = {
            "line_id": lid,
            "text_display": text_display,
            "text_tts": text_tts,
            "audio_path": stored_audio,
            "scene_image_path": stored_img,
            "start_sec": round(st_sec, 3),
            "end_sec": round(en_sec, 3),
        }
        for opt_k in ("speaker", "voice_name", "image_prompt", "prompt", "mood"):
            if raw_seg.get(opt_k):
                seg_entry[opt_k] = str(raw_seg[opt_k]).strip()
        built_segments.append(seg_entry)

    srt_rel = "subtitles.srt" if write_srt else ""
    manifest: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "mode": mode_code,
        "episode_id": ep_id,
        "bgm_path": stored_bgm,
        "title": str(title or ep_id).strip(),
        "aspect_ratio": str(aspect_ratio or "16:9").strip(),
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "voice_name": str(voice_name or "").strip(),
        "voice_speed": float(voice_speed),
        "voice_gender": str(voice_gender or "MALE").strip().upper(),
        "bgm_volume": float(bgm_volume),
        "srt_path": srt_rel,
        "retention_days": ARTIFACT_RETENTION_DAYS,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "segments": built_segments,
    }
    save_manifest(c_dir, manifest)
    if write_srt:
        write_srt_from_manifest(manifest, c_dir / srt_rel)
    try:
        save_checkpoint_pack(c_dir, manifest)
    except Exception:
        pass
    return manifest


def generate_numbered_contact_sheet(
    manifest: Dict[str, Any],
    cache_dir: Union[str, Path],
    out_path: Union[str, Path],
    *,
    cols: int = 4,
    thumb_w: int = 360,
) -> Path:
    """
    Render a numbered visual Contact Sheet PNG clearly labeling each scene index (`1`, `2`, `3`, ...)
    in a dedicated header bar above each thumbnail so nothing obscures the scene artwork.
    """
    from PIL import Image, ImageDraw, ImageFont

    c_dir = Path(cache_dir)
    out_p = Path(out_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    segments = sorted(manifest.get("segments") or [], key=lambda s: int(s.get("line_id", 0)))
    n = max(1, len(segments))
    eff_cols = max(1, min(int(cols), n))
    rows = int(math.ceil(n / float(eff_cols)))

    mw = int(manifest.get("width") or 1280)
    mh = int(manifest.get("height") or 720)
    aspect = float(mh) / float(max(1, mw))
    thumb_w = max(180, int(thumb_w))
    thumb_h = max(120, min(420, int(round(thumb_w * aspect))))

    header_bar_h = 38
    cell_pad = 14
    top_banner_h = 56
    cell_w = thumb_w + cell_pad * 2
    cell_h = header_bar_h + thumb_h + cell_pad * 2
    canvas_w = eff_cols * cell_w + cell_pad * 2
    canvas_h = top_banner_h + rows * cell_h + cell_pad * 2

    canvas = Image.new("RGB", (canvas_w, canvas_h), (15, 19, 28))
    draw = ImageDraw.Draw(canvas)

    def _load_font(size: int):
        for cand in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ):
            if Path(cand).is_file():
                try:
                    return ImageFont.truetype(cand, size)
                except Exception:
                    pass
        return ImageFont.load_default()

    font_title = _load_font(22)
    font_badge = _load_font(20)
    font_sub = _load_font(13)

    ep_id = str(manifest.get("episode_id") or "EP").strip()
    mode_code = normalize_mode_code(str(manifest.get("mode") or ""))
    banner_txt = f"CONTACT SHEET | Mode {mode_code} | {ep_id} | {len(segments)} scenes (use fix_scenes=1,2...)"
    draw.rectangle([(0, 0), (canvas_w, top_banner_h)], fill=(22, 30, 46))
    draw.text((18, 15), banner_txt, fill=(248, 224, 142), font=font_title)

    for idx, seg in enumerate(segments):
        scene_num = int(seg.get("line_id") or (idx + 1))
        r_idx, c_idx = divmod(idx, eff_cols)
        x0 = cell_pad + c_idx * cell_w + cell_pad
        y0 = top_banner_h + cell_pad + r_idx * cell_h + cell_pad

        # Dedicated header strip above thumbnail (never obscures artwork)
        draw.rectangle([(x0, y0), (x0 + thumb_w, y0 + header_bar_h)], fill=(31, 41, 61))
        # High-contrast gold badge box with explicit scene index number
        draw.rectangle([(x0 + 4, y0 + 4), (x0 + 68, y0 + header_bar_h - 4)], fill=(245, 197, 66))
        draw.text((x0 + 14, y0 + 8), f"#{scene_num}", fill=(16, 20, 28), font=font_badge)

        dur_s = max(0.0, float(seg.get("end_sec", 0.0)) - float(seg.get("start_sec", 0.0)))
        meta_lbl = f"Scene {scene_num} ({dur_s:.1f}s)"
        draw.text((x0 + 78, y0 + 12), meta_lbl, fill=(230, 236, 245), font=font_sub)

        img_y0 = y0 + header_bar_h
        draw.rectangle([(x0, img_y0), (x0 + thumb_w, img_y0 + thumb_h)], fill=(24, 30, 44), outline=(66, 82, 110), width=2)

        img_p = resolve_asset_path(c_dir, str(seg.get("scene_image_path") or ""))
        loaded = False
        if img_p is not None and img_p.is_file():
            try:
                with Image.open(img_p) as im:
                    rgb = im.convert("RGB")
                    rgb.thumbnail((thumb_w - 4, thumb_h - 4), Image.Resampling.LANCZOS)
                    px = x0 + (thumb_w - rgb.width) // 2
                    py = img_y0 + (thumb_h - rgb.height) // 2
                    canvas.paste(rgb, (px, py))
                    loaded = True
            except Exception:
                loaded = False
        if not loaded:
            draw.text((x0 + 20, img_y0 + thumb_h // 2 - 10), f"Scene {scene_num} (image pending)", fill=(160, 174, 196), font=font_sub)

    canvas.save(out_p, format="PNG", optimize=True)
    return out_p


def save_checkpoint_pack(
    cache_dir: Union[str, Path],
    manifest: Dict[str, Any],
    *,
    out_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Save a per-run Checkpoint Pack (`checkpoint_manifest.json` + numbered `contact_sheet.png`)
    capturing scene-level metadata and asset references for fast `fix_scenes` regeneration.
    """
    c_dir = Path(cache_dir)
    pack_dir = Path(out_dir) if out_dir is not None else (c_dir / "checkpoint_pack")
    pack_dir.mkdir(parents=True, exist_ok=True)

    contact_sheet_path = pack_dir / "contact_sheet.png"
    generate_numbered_contact_sheet(manifest, c_dir, contact_sheet_path)

    segments = sorted(manifest.get("segments") or [], key=lambda s: int(s.get("line_id", 0)))
    scenes_meta: List[Dict[str, Any]] = []
    for idx, seg in enumerate(segments, start=1):
        lid = int(seg.get("line_id") or idx)
        scenes_meta.append(
            {
                "scene_index": lid,
                "line_id": lid,
                "text_display": str(seg.get("text_display") or ""),
                "text_tts": str(seg.get("text_tts") or ""),
                "audio_path": str(seg.get("audio_path") or ""),
                "scene_image_path": str(seg.get("scene_image_path") or ""),
                "image_prompt": str(seg.get("image_prompt") or seg.get("prompt") or ""),
                "start_sec": float(seg.get("start_sec", 0.0)),
                "end_sec": float(seg.get("end_sec", 0.0)),
            }
        )

    pack_manifest: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "mode": normalize_mode_code(str(manifest.get("mode") or "")),
        "episode_id": str(manifest.get("episode_id") or ""),
        "title": str(manifest.get("title") or ""),
        "aspect_ratio": str(manifest.get("aspect_ratio") or "16:9"),
        "width": int(manifest.get("width") or 1280),
        "height": int(manifest.get("height") or 720),
        "fps": int(manifest.get("fps") or 24),
        "total_scenes": len(scenes_meta),
        "contact_sheet": contact_sheet_path.name,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scenes": scenes_meta,
    }
    manifest_path = pack_dir / "checkpoint_manifest.json"
    manifest_path.write_text(json.dumps(pack_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "checkpoint_dir": pack_dir,
        "checkpoint_manifest": manifest_path,
        "contact_sheet_png": contact_sheet_path,
        "scene_count": len(scenes_meta),
    }


def unpack_segment_cache(zip_path: Union[str, Path], extract_dir: Union[str, Path]) -> Path:
    """Safely extract a segment cache zip archive while blocking path traversal (zip-slip)."""
    zp = Path(zip_path)
    if not zp.is_file():
        raise FileNotFoundError(f"Segment cache zip not found: {zp}")
    dest = Path(extract_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zp, "r") as zf:
        for info in zf.infolist():
            member_name = info.filename
            if member_name.startswith(("/", "\\")) or ".." in Path(member_name).parts:
                raise ValueError(f"Unsafe path in segment cache archive: {member_name!r}")
            target = (dest / member_name).resolve()
            try:
                target.relative_to(dest)
            except ValueError as ex:
                raise ValueError(f"Archive member escapes target directory: {member_name!r}") from ex
        zf.extractall(dest)
    return dest


def pack_segment_cache(
    cache_dir: Union[str, Path],
    output_path: Optional[Union[str, Path]] = None,
    *,
    fmt: str = "zip",
) -> Path:
    """Pack a validated segment cache directory as a zip archive or clean folder copy."""
    src = Path(cache_dir).resolve()
    manifest_p = src / MANIFEST_FILENAME
    if not manifest_p.is_file():
        raise FileNotFoundError(f"Missing {MANIFEST_FILENAME} in {src}")
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    validate_manifest(manifest)

    fmt_l = str(fmt or "zip").strip().lower()
    slug = safe_episode_slug(manifest["episode_id"])
    mode_code = normalize_mode_code(manifest["mode"])

    if fmt_l == "folder":
        dest = Path(output_path) if output_path is not None else src.with_name(f"segment-cache-{mode_code}-{slug}")
        dest = dest.resolve()
        if dest == src:
            return dest
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(src, dest)
        return dest

    if fmt_l != "zip":
        raise ValueError(f"Unsupported pack format: {fmt!r} (expected 'zip' or 'folder')")

    out_zip = Path(output_path) if output_path is not None else src.with_name(f"segment-cache-{mode_code}-{slug}.zip")
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(src.rglob("*")):
            if item.is_file() and item.resolve() != out_zip.resolve():
                zf.write(item, arcname=item.relative_to(src).as_posix())
    return out_zip


def _pick_manifest_candidate(candidates: Sequence[Path], episode_id: str = "") -> Path:
    if not candidates:
        raise FileNotFoundError(f"No {MANIFEST_FILENAME} found")
    if len(candidates) == 1 or not episode_id:
        return candidates[0]
    ep_norm = episode_id.strip().lower()
    for cand in candidates:
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
            if str(data.get("episode_id") or "").strip().lower() == ep_norm:
                return cand
        except Exception:
            continue
    return candidates[0]


def load_segment_cache(
    cache_path: Union[str, Path],
    *,
    extract_dir: Optional[Union[str, Path]] = None,
    episode_id: str = "",
) -> Tuple[Dict[str, Any], Path]:
    """Load and validate a segment cache from a folder, manifest JSON, zip, or artifact parent dir."""
    p = Path(cache_path)
    if not p.exists():
        raise FileNotFoundError(f"Segment cache path not found: {p}")

    if p.is_file():
        if p.suffix.lower() == ".zip":
            target_dir = Path(extract_dir) if extract_dir is not None else Path(tempfile.mkdtemp(prefix="segcache_"))
            unpack_segment_cache(p, target_dir)
            manifests = sorted(target_dir.rglob(MANIFEST_FILENAME))
            mp = _pick_manifest_candidate(manifests, episode_id=episode_id)
            manifest = json.loads(mp.read_text(encoding="utf-8"))
            return validate_manifest(manifest), mp.parent
        if p.name == MANIFEST_FILENAME or p.suffix.lower() == ".json":
            manifest = json.loads(p.read_text(encoding="utf-8"))
            return validate_manifest(manifest), p.parent
        raise ValueError(f"Unsupported segment cache file: {p}")

    direct = p / MANIFEST_FILENAME
    if direct.is_file():
        manifest = json.loads(direct.read_text(encoding="utf-8"))
        return validate_manifest(manifest), p

    nested_manifests = sorted(p.rglob(MANIFEST_FILENAME))
    if nested_manifests:
        mp = _pick_manifest_candidate(nested_manifests, episode_id=episode_id)
        manifest = json.loads(mp.read_text(encoding="utf-8"))
        return validate_manifest(manifest), mp.parent

    nested_zips = sorted(p.rglob("*.zip"))
    if nested_zips:
        ep_slug = safe_episode_slug(episode_id).lower() if episode_id else ""
        chosen_zip = next(
            (z for z in nested_zips if ep_slug and ep_slug in z.name.lower()),
            nested_zips[0],
        )
        target_dir = Path(extract_dir) if extract_dir is not None else (p / "_unpacked")
        unpack_segment_cache(chosen_zip, target_dir)
        manifests = sorted(target_dir.rglob(MANIFEST_FILENAME))
        mp = _pick_manifest_candidate(manifests, episode_id=episode_id)
        manifest = json.loads(mp.read_text(encoding="utf-8"))
        return validate_manifest(manifest), mp.parent

    raise FileNotFoundError(f"No {MANIFEST_FILENAME} or .zip archive found inside {p}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect, pack, or unpack episode segment cache.")
    parser.add_argument("--inspect", default="", help="Path to cache dir, manifest JSON, or zip to inspect.")
    parser.add_argument("--pack", default="", help="Cache directory to pack.")
    parser.add_argument("--unpack", default="", help="Zip archive to unpack.")
    parser.add_argument("--output", default="", help="Output path for --pack or --unpack.")
    parser.add_argument("--format", default="zip", choices=("zip", "folder"), help="Format for --pack.")
    parser.add_argument("--episode-id", default="", help="Optional episode_id filter when inspecting parent dirs.")
    args = parser.parse_args(argv)

    if args.pack:
        packed = pack_segment_cache(args.pack, args.output or None, fmt=args.format)
        print(f"✅ Packed segment cache ({args.format}): {packed}", flush=True)
        return 0
    if args.unpack:
        if not args.output:
            parser.error("--output is required with --unpack")
        dest = unpack_segment_cache(args.unpack, args.output)
        print(f"✅ Unpacked segment cache: {dest}", flush=True)
        return 0
    if args.inspect:
        manifest, root = load_segment_cache(args.inspect, episode_id=args.episode_id)
        segs = manifest["segments"]
        total = segs[-1]["end_sec"] if segs else 0.0
        print(
            json.dumps(
                {
                    "cache_dir": str(root),
                    "mode": manifest["mode"],
                    "episode_id": manifest["episode_id"],
                    "bgm_path": manifest["bgm_path"],
                    "segment_count": len(segs),
                    "total_duration_sec": total,
                },
                ensure_ascii=False,
                indent=2,
            ),
            flush=True,
        )
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
