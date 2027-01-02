#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Opt-in, graceful-fallback post-production & companion delivery orchestrator.

Wires together (without breaking existing pipelines if keys or cover assets are missing):
  1. Branding: Intro/Outro cards (16:9 longform) or translucent corner Watermark (9:16 shortform)
  2. Audio mastering: ``audio_mastering.normalize_and_duck_audio`` (-14 LUFS, Zero-Drone compliant)
  3. QC Gate: ``qc_gate.run_qc_gate``
  4. Thumbnail: ``auto_thumbnail_engine.create_episode_thumbnail`` -> ``<ep>_thumb.jpg``
  5. 3-Platform SEO Pack: ``auto_seo_pack.generate_seo_pack`` -> ``<ep>_caption.txt`` + ``<ep>_meta.json``
  6. 9:16 Highlight Short (longform modes 01, 02, 03, 09): ``auto_highlight_cutter.cut_highlight_short`` -> ``<ep>_SHORT.mp4``
  7. Companion delivery helpers for Google Drive & Telegram.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import audio_mastering  # noqa: E402
import auto_highlight_cutter  # noqa: E402
import auto_seo_pack  # noqa: E402
import auto_thumbnail_engine  # noqa: E402
import dharma_drive_sync  # noqa: E402
import qc_gate  # noqa: E402
import segment_cache  # noqa: E402
import shared_media_core  # noqa: E402

DEFAULT_DELIVERY_DIR = REPO_ROOT / "_delivery_out"
BUNDLE_FILENAME = "_delivery_bundle.json"
DEFAULT_ENABLED_MODES = frozenset({"01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "92"})
HIGHLIGHT_LONGFORM_MODES = frozenset({"01", "02", "03", "04", "09"})
SHORTFORM_WATERMARK_MODES = frozenset({"05", "06", "07", "08", "09", "10", "11"})
LONGFORM_DELIVERY_MODES = frozenset({"01", "02", "03", "04", "92"})
SHORTFORM_DELIVERY_MODES = frozenset({"05", "06", "07", "08", "09", "10", "11"})
ENGINE_NATIVE_WATERMARK_MODES = shared_media_core.ENGINE_NATIVE_WATERMARK_MODES

MODE_DELIVERY_PROFILES: Dict[str, Dict[str, Any]] = {
    "01": {
        "group": "longform",
        "aspect_ratio": "16:9",
        "expected_width": 1280,
        "expected_height": 720,
        "branding": "intro_outro",
        "generate_short": False,
        "generate_thumbnail": True,
        "caption_platforms": ("youtube_long", "facebook"),
    },
    "02": {
        "group": "longform",
        "aspect_ratio": "16:9",
        "expected_width": 1280,
        "expected_height": 720,
        "branding": "intro_outro",
        "generate_short": False,
        "generate_thumbnail": True,
        "caption_platforms": ("youtube_long", "facebook"),
    },
    "03": {
        "group": "longform",
        "aspect_ratio": "16:9",
        "expected_width": 1280,
        "expected_height": 720,
        "branding": "intro_outro",
        "generate_short": False,
        "generate_thumbnail": True,
        "caption_platforms": ("youtube_long", "facebook"),
    },
    "04": {
        "group": "longform",
        "aspect_ratio": "16:9",
        "expected_width": 1280,
        "expected_height": 720,
        "branding": "intro_outro",
        "generate_short": False,
        "generate_thumbnail": True,
        "caption_platforms": ("youtube_long", "facebook"),
    },
    "92": {
        "group": "longform",
        "aspect_ratio": "16:9",
        "expected_width": 1280,
        "expected_height": 720,
        "branding": "intro_outro",
        "generate_short": False,
        "generate_thumbnail": True,
        "caption_platforms": ("youtube_long", "facebook"),
    },
    "05": {
        "group": "shortform",
        "aspect_ratio": "9:16",
        "expected_width": 1080,
        "expected_height": 1920,
        "branding": "watermark",
        "generate_short": False,
        "generate_thumbnail": False,
        "caption_platforms": ("youtube_shorts", "tiktok", "facebook_reels"),
    },
    "06": {
        "group": "shortform",
        "aspect_ratio": "9:16",
        "expected_width": 1080,
        "expected_height": 1920,
        "branding": "watermark",
        "generate_short": False,
        "generate_thumbnail": False,
        "caption_platforms": ("youtube_shorts", "tiktok", "facebook_reels"),
    },
    "07": {
        "group": "shortform",
        "aspect_ratio": "9:16",
        "expected_width": 1080,
        "expected_height": 1920,
        "branding": "watermark",
        "generate_short": False,
        "generate_thumbnail": False,
        "caption_platforms": ("youtube_shorts", "tiktok", "facebook_reels"),
    },
    "08": {
        "group": "shortform",
        "aspect_ratio": "9:16",
        "expected_width": 1080,
        "expected_height": 1920,
        "branding": "watermark",
        "generate_short": False,
        "generate_thumbnail": False,
        "caption_platforms": ("youtube_shorts", "tiktok", "facebook_reels"),
    },
    "09": {
        "group": "shortform",
        "aspect_ratio": "9:16",
        "expected_width": 1080,
        "expected_height": 1920,
        "branding": "watermark",
        "generate_short": False,
        "generate_thumbnail": False,
        "caption_platforms": ("youtube_shorts", "tiktok", "facebook_reels"),
    },
    "10": {
        "group": "shortform",
        "aspect_ratio": "9:16",
        "expected_width": 1080,
        "expected_height": 1920,
        "branding": "watermark",
        "generate_short": False,
        "generate_thumbnail": False,
        "caption_platforms": ("youtube_shorts", "tiktok", "facebook_reels"),
    },
    "11": {
        "group": "shortform",
        "aspect_ratio": "9:16",
        "expected_width": 1080,
        "expected_height": 1920,
        "branding": "watermark",
        "generate_short": False,
        "generate_thumbnail": False,
        "caption_platforms": ("youtube_shorts", "tiktok", "facebook_reels"),
    },
}

USE_PAID_IMAGE_ENV_VAR = "USE_PAID_IMAGE"
PAID_IMAGE_ENV_VAR = "GEMINI_IMAGE_PAID_KEY"
PAID_IMAGE_FALLBACK_ENV_VAR = "PAID_IMAGE_API_KEY"

_FALSE_TOKENS = frozenset({"0", "false", "no", "off"})
_TRUE_TOKENS = frozenset({"1", "true", "yes", "on"})


class QCGateBlockedError(RuntimeError):
    """Raised when STRICT_QC_GATE=true blocks delivery after QC failure."""


def get_mode_delivery_profile(mode_code: str, aspect_ratio: str = "") -> Dict[str, Any]:
    """Return a fresh copy of the delivery profile for ``mode_code``."""
    mc = segment_cache.normalize_mode_code(mode_code)
    if mc in MODE_DELIVERY_PROFILES:
        return dict(MODE_DELIVERY_PROFILES[mc])
    if str(aspect_ratio or "").strip() == "16:9" or mc == "04":
        return {
            "group": "longform",
            "aspect_ratio": "16:9",
            "expected_width": 1280,
            "expected_height": 720,
            "branding": "intro_outro",
            "generate_short": False,
            "generate_thumbnail": True,
            "caption_platforms": ("youtube_long", "facebook"),
        }
    return {
        "group": "shortform",
        "aspect_ratio": "9:16",
        "expected_width": 1080,
        "expected_height": 1920,
        "branding": "watermark",
        "generate_short": False,
        "generate_thumbnail": False,
        "caption_platforms": ("youtube_shorts", "tiktok", "facebook_reels"),
    }

_SRT_LINE_RE = re.compile(
    r"^(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})\s*-->\s*"
    r"(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})(.*)$"
)


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if raw in _TRUE_TOKENS:
        return True
    if raw in _FALSE_TOKENS:
        return False
    return default


def is_paid_image_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return True ONLY when USE_PAID_IMAGE is explicitly set to 'true'."""
    source = os.environ if env is None else env
    return str(source.get(USE_PAID_IMAGE_ENV_VAR) or "").strip().lower() == "true"


def _split_paid_image_keys(raw: str) -> List[str]:
    """Split comma/semicolon/newline-separated paid API keys into a deduplicated list."""
    out: List[str] = []
    for part in re.split(r"[,;\n]+", str(raw or "")):
        tok = part.strip()
        if tok and tok not in out:
            out.append(tok)
    return out


def resolve_paid_image_api_keys(
    explicit_key: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> List[str]:
    """Resolve one or more paid image keys (comma-separated supported) ONLY when USE_PAID_IMAGE='true'."""
    if not is_paid_image_enabled(env):
        return []
    if explicit_key is not None:
        return _split_paid_image_keys(explicit_key)
    source = os.environ if env is None else env
    raw = (
        str(source.get(PAID_IMAGE_ENV_VAR) or "").strip()
        or str(source.get(PAID_IMAGE_FALLBACK_ENV_VAR) or "").strip()
    )
    return _split_paid_image_keys(raw)


def resolve_paid_image_api_key(
    explicit_key: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """Resolve primary paid image key ONLY when USE_PAID_IMAGE='true': explicit -> GEMINI_IMAGE_PAID_KEY -> PAID_IMAGE_API_KEY."""
    keys = resolve_paid_image_api_keys(explicit_key=explicit_key, env=env)
    return keys[0] if keys else ""


def is_production_suite_enabled(mode_code: str) -> bool:
    """Return whether the Round-4 delivery production suite should run for ``mode_code``."""
    raw = os.environ.get("ENABLE_PRODUCTION_SUITE", "").strip().lower()
    if raw in _FALSE_TOKENS:
        return False
    if raw in _TRUE_TOKENS:
        return True
    return segment_cache.normalize_mode_code(mode_code) in DEFAULT_ENABLED_MODES


def _bgm_category_for_mode(mode_code: str) -> str:
    return "anime" if segment_cache.normalize_mode_code(mode_code) == "09" else "dharma"


def _ts_to_sec(h: str, mi: str, s: str, ms: str) -> float:
    return int(h) * 3600.0 + int(mi) * 60.0 + int(s) + int(ms) / 1000.0


def shift_srt_timestamps(
    srt_path: Union[str, Path],
    shift_sec: float,
    output_path: Optional[Union[str, Path]] = None,
) -> Path:
    """Shift all cue timestamps in an SRT file forward by ``shift_sec`` seconds."""
    sp = Path(srt_path)
    out_p = Path(output_path) if output_path is not None else sp
    if shift_sec == 0.0 or not sp.is_file():
        if out_p != sp and sp.is_file():
            shutil.copy2(sp, out_p)
        return out_p

    raw = sp.read_text(encoding="utf-8")
    out_lines: List[str] = []
    for line in raw.splitlines():
        m = _SRT_LINE_RE.match(line.strip())
        if m:
            st = max(0.0, _ts_to_sec(m.group(1), m.group(2), m.group(3), m.group(4)) + shift_sec)
            en = max(st + 0.05, _ts_to_sec(m.group(5), m.group(6), m.group(7), m.group(8)) + shift_sec)
            tail = m.group(9) or ""
            out_lines.append(
                f"{segment_cache.format_srt_timestamp(st)} --> {segment_cache.format_srt_timestamp(en)}{tail}"
            )
        else:
            out_lines.append(line)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text("\n".join(out_lines) + ("\n" if raw.endswith("\n") else ""), encoding="utf-8")
    return out_p


def _mix_bgm_onto_card(
    card_mp4: Path,
    bgm_file: Path,
    duration_sec: float,
    out_mp4: Path,
    *,
    bgm_volume: float = 0.10,
    sample_rate: int = 44100,
) -> Path:
    """Lay a gentle real BGM bed onto an intro/outro card (Zero-Drone compliant)."""
    dur = max(0.5, float(duration_sec))
    fade_d = min(0.6, dur * 0.3)
    fade_out_st = max(0.0, dur - fade_d)
    start_s = 0.0
    try:
        pr = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(bgm_file),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if pr.returncode == 0 and pr.stdout.strip():
            bgm_dur = float(pr.stdout.strip())
            if bgm_dur >= dur + 18.0:
                start_s = 15.0
    except Exception:
        start_s = 0.0
    _ = bgm_volume  # Kept for signature compatibility; -26 LUFS keeps card soft yet above -40 dB.
    af = (
        f"aformat=sample_fmts=fltp:sample_rates={int(sample_rate)}:channel_layouts=stereo,"
        f"atrim=start={start_s:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS,"
        f"loudnorm=I=-26:TP=-4:LRA=11,"
        f"afade=t=in:st=0:d={fade_d:.2f},afade=t=out:st={fade_out_st:.3f}:d={fade_d:.2f}"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(card_mp4),
            "-stream_loop",
            "-1",
            "-i",
            str(bgm_file),
            "-af",
            af,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        check=True,
    )
    return out_mp4


def _discover_clean_raw_scene_images(
    raw_scene_images: Optional[Sequence[Union[str, Path]]],
    video_path: Optional[Path] = None,
    srt_path: Optional[Path] = None,
    ep_dir_name: str = "",
) -> List[Path]:
    """Collect valid clean raw scene image paths without subtitle/overlay/thumbnail artifacts."""
    found: List[Path] = []
    seen = set()

    def _try_add(cand_p: Path) -> None:
        try:
            key = str(cand_p.resolve())
        except Exception:
            key = str(cand_p)
        if key in seen:
            return
        if auto_thumbnail_engine._is_clean_raw_image_path(cand_p):
            seen.add(key)
            found.append(cand_p)

    for raw_p in raw_scene_images or ():
        if raw_p is None or not str(raw_p).strip():
            continue
        _try_add(Path(raw_p))

    if found:
        return found

    search_dirs: List[Path] = []
    if srt_path is not None:
        srt_parent = Path(srt_path).parent
        for sub in ("shots", "images", "scenes"):
            search_dirs.append(srt_parent / sub)
    if video_path is not None:
        v_parent = Path(video_path).parent
        for sub in ("shots", "images", "scenes"):
            search_dirs.append(v_parent / sub)
    if ep_dir_name:
        search_dirs.append(REPO_ROOT / "episodes" / ep_dir_name / "images")
    if video_path is not None:
        try:
            if REPO_ROOT.resolve() in Path(video_path).resolve().parents:
                search_dirs.append(REPO_ROOT / "_segment_cache" / "images")
        except Exception:
            pass

    for d in search_dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            _try_add(p)
        if found:
            break
    return found


def apply_branding_to_video(
    video_path: Union[str, Path],
    *,
    mode_code: str,
    episode_id: str,
    title: str = "",
    aspect_ratio: str = "16:9",
    srt_path: Optional[Union[str, Path]] = None,
    work_dir: Optional[Union[str, Path]] = None,
    covers_dir: Optional[Union[str, Path]] = None,
    bgm_path: Optional[Union[str, Path]] = None,
    paid_api_key: Optional[str] = None,
    raw_scene_images: Optional[Sequence[Union[str, Path]]] = None,
    has_burned_subtitles: bool = True,
    cover_cache_path: Optional[Union[str, Path]] = None,
    watermarks_dir: Optional[Union[str, Path]] = None,
    watermark_already_applied: Optional[bool] = None,
) -> Dict[str, Any]:
    """Attach Intro/Outro cards (16:9) and apply central channel watermark (skipping engine-native 08/11)."""
    v_path = Path(video_path)
    mc = segment_cache.normalize_mode_code(mode_code)
    default_w, default_h = (720, 1280) if str(aspect_ratio).strip() == "9:16" else (1280, 720)
    vw, vh, _ = shared_media_core.ffprobe_video_meta(v_path, {"width": default_w, "height": default_h})
    is_landscape = (mc not in SHORTFORM_WATERMARK_MODES) and (str(aspect_ratio).strip() == "16:9") and (vw > vh)
    skip_wm = (
        bool(watermark_already_applied)
        if watermark_already_applied is not None
        else (mc in ENGINE_NATIVE_WATERMARK_MODES)
    )

    tmp_ctx = None
    if work_dir is not None:
        w_dir = Path(work_dir)
        w_dir.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="brand_")
        w_dir = Path(tmp_ctx.name)

    try:
        if not is_landscape:
            if skip_wm:
                return {
                    "branding_type": "watermark",
                    "applied": False,
                    "skipped_reason": "engine_native_watermark",
                    "intro_duration": 0.0,
                    "outro_duration": 0.0,
                }
            wm_tmp = w_dir / f"{v_path.stem}_wm.mp4"
            wm_info = shared_media_core.apply_mode_watermark(
                v_path,
                wm_tmp,
                mc,
                watermarks_dir=watermarks_dir,
                skip_if_engine_native=False,
                aspect_override="9:16",
                video_width=vw,
                video_height=vh,
            )
            applied = bool(wm_info.get("applied"))
            if applied and wm_tmp.is_file() and wm_tmp.stat().st_size > 0 and wm_tmp.resolve() != v_path.resolve():
                shutil.move(str(wm_tmp), str(v_path))
                return {
                    "branding_type": "watermark",
                    "applied": True,
                    "watermark": wm_info,
                    "intro_duration": 0.0,
                    "outro_duration": 0.0,
                }
            if covers_dir is not None:
                res_p = auto_thumbnail_engine.overlay_watermark(
                    v_path,
                    wm_tmp,
                    mode=mc,
                    covers_dir=covers_dir,
                    video_width=vw,
                )
                if res_p.is_file() and res_p.stat().st_size > 0 and res_p.resolve() != v_path.resolve():
                    shutil.move(str(res_p), str(v_path))
                    applied = True
            return {
                "branding_type": "watermark",
                "applied": applied,
                "watermark": wm_info,
                "intro_duration": 0.0,
                "outro_duration": 0.0,
            }

        paid_enabled = is_paid_image_enabled()
        eff_paid_key = resolve_paid_image_api_key(paid_api_key) if paid_enabled else ""
        cover_kwargs: Dict[str, Any] = {
            "video_path": None if has_burned_subtitles else v_path,
            "raw_scene_images": raw_scene_images,
            "has_burned_subtitles": has_burned_subtitles,
            "title": title or episode_id,
            "covers_dir": covers_dir,
            "work_dir": w_dir,
            "size": (vw, vh),
        }
        if paid_enabled and eff_paid_key:
            cover_kwargs["paid_api_key"] = eff_paid_key
        cover_path, cover_source = auto_thumbnail_engine.resolve_cover_image(
            mc,
            episode_id,
            **cover_kwargs,
        )
        cached_cover_str = ""
        if cover_path is not None and Path(cover_path).is_file() and cover_cache_path is not None and cover_source == "paid_api":
            cc_p = Path(cover_cache_path)
            cc_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cover_path, cc_p)
            cached_cover_str = str(cc_p)
        logo_path = auto_thumbnail_engine.find_channel_logo(mc, covers_dir=covers_dir)

        # QC silence safeguard: real BGM allows full 4.0s outro; silence-only outro is capped at 2.5s (<= 3.0s).
        bgm_file = audio_mastering.resolve_local_bgm(
            bgm_path=bgm_path,
            category=_bgm_category_for_mode(mc),
            auto_pick_bgm=True,
        )
        intro_dur = float(auto_thumbnail_engine.DEFAULT_INTRO_DURATION)
        outro_dur = float(auto_thumbnail_engine.DEFAULT_OUTRO_DURATION) if bgm_file is not None else 2.5
        card_bgm_vol = 0.08 if mc == "02" else (0.12 if _bgm_category_for_mode(mc) == "dharma" else 0.18)

        intro_raw = auto_thumbnail_engine.build_intro_card(
            cover_path,
            w_dir / "intro_raw.mp4",
            episode=episode_id,
            title=title,
            logo_path=logo_path,
            duration=intro_dur,
            width=vw,
            height=vh,
            fps=24,
            aspect_ratio="16:9",
        )
        outro_raw = auto_thumbnail_engine.build_outro_card(
            w_dir / "outro_raw.mp4",
            logo_path=logo_path,
            cover_path=cover_path,
            duration=outro_dur,
            width=vw,
            height=vh,
            fps=24,
            aspect_ratio="16:9",
        )

        intro_mp4 = intro_raw
        outro_mp4 = outro_raw
        if bgm_file is not None:
            intro_mp4 = _mix_bgm_onto_card(intro_raw, bgm_file, intro_dur, w_dir / "intro_bgm.mp4", bgm_volume=card_bgm_vol)
            outro_mp4 = _mix_bgm_onto_card(outro_raw, bgm_file, outro_dur, w_dir / "outro_bgm.mp4", bgm_volume=card_bgm_vol)

        branded_tmp = w_dir / f"{v_path.stem}_branded.mp4"
        fc = (
            f"[0:v]scale={vw}:{vh}:force_original_aspect_ratio=decrease,pad={vw}:{vh}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p[v0];"
            f"[1:v]scale={vw}:{vh}:force_original_aspect_ratio=decrease,pad={vw}:{vh}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p[v1];"
            f"[2:v]scale={vw}:{vh}:force_original_aspect_ratio=decrease,pad={vw}:{vh}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p[v2];"
            "[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[a0];"
            "[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[a1];"
            "[2:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[a2];"
            "[v0][a0][v1][a1][v2][a2]concat=n=3:v=1:a=1[vout][aout]"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(intro_mp4),
                "-i",
                str(v_path),
                "-i",
                str(outro_mp4),
                "-filter_complex",
                fc,
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "21",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(branded_tmp),
            ],
            check=True,
        )
        actual_intro_dur = float(
            shared_media_core.probe_media_duration(intro_mp4, default=intro_dur, min_dur=0.1) or intro_dur
        )
        actual_outro_dur = float(
            shared_media_core.probe_media_duration(outro_mp4, default=outro_dur, min_dur=0.1) or outro_dur
        )

        if branded_tmp.is_file() and branded_tmp.stat().st_size > 0:
            shutil.move(str(branded_tmp), str(v_path))
            if srt_path is not None and Path(srt_path).is_file():
                shift_srt_timestamps(srt_path, actual_intro_dur)
            wm_16x9_info: Dict[str, Any] = {"applied": False, "skipped_reason": "engine_native_watermark" if skip_wm else "skipped"}
            if not skip_wm:
                try:
                    wm_16x9_tmp = w_dir / f"{v_path.stem}_wm16x9.mp4"
                    wm_16x9_info = shared_media_core.apply_mode_watermark(
                        v_path,
                        wm_16x9_tmp,
                        mc,
                        watermarks_dir=watermarks_dir,
                        skip_if_engine_native=False,
                        aspect_override="16:9",
                        video_width=vw,
                        video_height=vh,
                    )
                    if wm_16x9_info.get("applied") and wm_16x9_tmp.is_file() and wm_16x9_tmp.stat().st_size > 0:
                        shutil.move(str(wm_16x9_tmp), str(v_path))
                except Exception as wm_ex:
                    wm_16x9_info = {"applied": False, "error": f"{type(wm_ex).__name__}: {str(wm_ex)[:100]}"}
            return {
                "branding_type": "intro_outro",
                "applied": True,
                "cover_source": cover_source,
                "cover_path": cached_cover_str,
                "bgm_used": bgm_file is not None,
                "intro_duration": round(actual_intro_dur, 3),
                "outro_duration": round(actual_outro_dur, 3),
                "watermark": wm_16x9_info,
            }
        return {"branding_type": "intro_outro", "applied": False, "intro_duration": 0.0, "outro_duration": 0.0}
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _write_bundle_json(out_dir: Path, payload: Dict[str, Any]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    bp = out_dir / BUNDLE_FILENAME
    bp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return bp


def load_delivery_bundle(bundle_path: Union[str, Path] = DEFAULT_DELIVERY_DIR / BUNDLE_FILENAME) -> Dict[str, Any]:
    """Load persisted delivery bundle JSON if present, returning ``{}`` otherwise."""
    bp = Path(bundle_path)
    if not bp.is_file():
        return {}
    try:
        data = json.loads(bp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def run_delivery_production_suite(
    video_path: Union[str, Path],
    *,
    mode: str,
    episode_id: str,
    title: str = "",
    aspect_ratio: str = "16:9",
    srt_path: Optional[Union[str, Path]] = None,
    script_path: Optional[Union[str, Path]] = None,
    reference: str = "",
    output_dir: Optional[Union[str, Path]] = None,
    already_has_bgm: bool = True,
    bgm_path: Optional[Union[str, Path]] = None,
    covers_dir: Optional[Union[str, Path]] = None,
    skip_branding: bool = False,
    paid_api_key: Optional[str] = None,
    raw_scene_images: Optional[Sequence[Union[str, Path]]] = None,
    has_burned_subtitles: Optional[bool] = None,
    clean_video_path: Optional[Union[str, Path]] = None,
    watermarks_dir: Optional[Union[str, Path]] = None,
    watermark_already_applied: Optional[bool] = None,
) -> Dict[str, Any]:
    """Run branding, -14 LUFS mastering, SEO pack, clean thumbnail, 9:16 highlight Short, and QC Gate (with Vision QC)."""
    v_path = Path(video_path)
    mc = segment_cache.normalize_mode_code(mode)
    if not is_production_suite_enabled(mc):
        return {
            "enabled": False,
            "mode": mc,
            "episode_id": episode_id,
            "video_path": str(v_path),
            "thumb_path": "",
            "caption_path": "",
            "meta_json_path": "",
            "short_mp4_path": "",
            "qc_passed": None,
            "qc_summary": "",
            "errors": [],
        }

    out_dir = Path(output_dir) if output_dir is not None else DEFAULT_DELIVERY_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = get_mode_delivery_profile(mc, aspect_ratio)
    eff_aspect = str(aspect_ratio or profile["aspect_ratio"]).strip()
    eff_title = str(title or episode_id).strip()
    eff_srt = Path(srt_path) if (srt_path is not None and str(srt_path).strip()) else None
    orig_srt_text = ""
    if eff_srt is not None and eff_srt.is_file():
        try:
            orig_srt_text = eff_srt.read_text(encoding="utf-8")
        except Exception:
            orig_srt_text = ""

    eff_script = Path(script_path) if (script_path is not None and str(script_path).strip()) else None
    paid_enabled = is_paid_image_enabled()
    eff_paid_key = resolve_paid_image_api_key(paid_api_key) if paid_enabled else ""
    eff_clean_video = (
        Path(clean_video_path)
        if (clean_video_path is not None and str(clean_video_path).strip() and Path(clean_video_path).is_file())
        else None
    )
    eff_burned_subs = (
        bool(has_burned_subtitles)
        if has_burned_subtitles is not None
        else bool((eff_srt is not None and eff_srt.is_file()) or mc in {"01", "02", "03", "05", "07", "09", "11"})
    )
    clean_scene_imgs = _discover_clean_raw_scene_images(raw_scene_images, v_path, eff_srt)
    safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", str(episode_id or "episode")).strip("_") or "episode"
    cover_cache_p = out_dir / f"{safe_ep}_cover_bg.jpg"
    errors: List[str] = []
    branding_info: Dict[str, Any] = {"branding_type": "skipped", "applied": False, "intro_duration": 0.0, "outro_duration": 0.0}

    # 1) Intro/Outro (16:9) or Watermark (9:16)
    if not skip_branding and _env_flag("ENABLE_BRANDING", True):
        try:
            brand_kwargs: Dict[str, Any] = {
                "mode_code": mc,
                "episode_id": episode_id,
                "title": eff_title,
                "aspect_ratio": eff_aspect,
                "srt_path": eff_srt,
                "covers_dir": covers_dir,
                "bgm_path": bgm_path,
                "raw_scene_images": clean_scene_imgs,
                "has_burned_subtitles": eff_burned_subs,
                "cover_cache_path": cover_cache_p,
            }
            if watermarks_dir is not None:
                brand_kwargs["watermarks_dir"] = watermarks_dir
            if watermark_already_applied is not None:
                brand_kwargs["watermark_already_applied"] = watermark_already_applied
            if paid_enabled and eff_paid_key:
                brand_kwargs["paid_api_key"] = eff_paid_key
            branding_info = apply_branding_to_video(v_path, **brand_kwargs)
            print(
                f"🎨 [ProdSuite Branding] mode={mc} type={branding_info.get('branding_type')} applied={branding_info.get('applied')}",
                flush=True,
            )
        except Exception as ex:
            msg = f"branding: {type(ex).__name__}: {str(ex)[:140]}"
            errors.append(msg)
            print(f"⚠️ [ProdSuite] {msg}", flush=True)

    # 2) Audio Mastering (-14.5 LUFS, TP=-1.5 dBTP; avoid double-mixing BGM when already_has_bgm=True)
    master_info: Dict[str, Any] = {}
    if _env_flag("ENABLE_AUDIO_MASTERING", True):
        try:
            eff_has_bgm = bool(already_has_bgm or mc == "11")
            master_res = audio_mastering.normalize_and_duck_audio(
                v_path,
                v_path,
                bgm_path=None if eff_has_bgm else bgm_path,
                bgm_category=_bgm_category_for_mode(mc),
                auto_pick_bgm=(not eff_has_bgm),
                bgm_volume=audio_mastering.get_default_bgm_volume(mc),
                target_lufs=-14.5,
                true_peak_db=-1.5,
                two_pass_linear=bool(eff_has_bgm),
                compress_transients=(mc == "08"),
                trim_opening_silence=(mc != "11"),
                sample_rate=48000 if mc in ("08", "11") else 44100,
            )
            master_info = {
                "target_lufs": master_res.get("target_lufs"),
                "true_peak_db": master_res.get("true_peak_db"),
                "bgm_used": master_res.get("bgm_used"),
                "linear_loudnorm": master_res.get("linear_loudnorm"),
                "opening_cut_sec": master_res.get("opening_cut_sec"),
                "post_trim_iterations": master_res.get("post_trim_iterations"),
                "voice_bgm_separation_db": master_res.get("voice_bgm_separation_db"),
            }
            opening_cut = float(master_res.get("opening_cut_sec") or 0.0)
            if opening_cut > 0.0 and eff_srt is not None and eff_srt.is_file():
                shift_srt_timestamps(eff_srt, -opening_cut)
            print(
                f"🔊 [ProdSuite Master] {master_res.get('target_lufs')} LUFS / TP={master_res.get('true_peak_db')} done "
                f"(bgm_used={master_res.get('bgm_used')}, linear={master_res.get('linear_loudnorm')})",
                flush=True,
            )
        except Exception as ex:
            msg = f"audio_mastering: {type(ex).__name__}: {str(ex)[:140]}"
            errors.append(msg)
            print(f"⚠️ [ProdSuite] {msg}", flush=True)

    # 3) Auto SEO Pack (<episode>_caption.txt + <episode>_meta.json) — runs before thumbnail so Thai SEO titles can feed English-titled episodes
    caption_path = ""
    meta_json_path = ""
    seo_headline_hint = ""
    try:
        seo_res = auto_seo_pack.generate_seo_pack(
            episode_id,
            eff_title,
            out_dir,
            script_path=eff_script if (eff_script and eff_script.is_file()) else None,
            srt_path=eff_srt if (eff_srt and eff_srt.is_file()) else None,
            mode=mc,
            reference=reference,
        )
        cp = Path(seo_res["caption_path"])
        mp = Path(seo_res["meta_path"])
        if cp.is_file():
            caption_path = str(cp)
        if mp.is_file():
            meta_json_path = str(mp)
        if not seo_res.get("used_fallback"):
            seo_meta = seo_res.get("meta") or {}
            thumb_hook = str(seo_meta.get("thumbnail_hook") or "").strip()
            yt_titles = (seo_meta.get("youtube") or {}).get("titles") or []
            if thumb_hook:
                seo_headline_hint = thumb_hook
            elif yt_titles:
                seo_headline_hint = str(yt_titles[0] or "").strip()
        print(f"📝 [ProdSuite SEO] {cp.name} (group={profile['group']}, fallback={seo_res.get('used_fallback')})", flush=True)
    except Exception as ex:
        msg = f"seo_pack: {type(ex).__name__}: {str(ex)[:140]}"
        errors.append(msg)
        print(f"⚠️ [ProdSuite] {msg}", flush=True)

    # 4) Auto Thumbnail (<episode>_thumb.jpg) — enabled by default for Long-form only; Short-form skips by default
    thumb_path = ""
    if _env_flag("ENABLE_THUMBNAIL", bool(profile["generate_thumbnail"])):
        try:
            thumb_kwargs: Dict[str, Any] = {
                "video_path": None if eff_burned_subs else (v_path if v_path.is_file() else None),
                "raw_scene_images": clean_scene_imgs,
                "has_burned_subtitles": eff_burned_subs,
                "fallback_headline": seo_headline_hint,
                "covers_dir": covers_dir,
                "aspect_ratio": eff_aspect,
            }
            cached_cov_raw = str(branding_info.get("cover_path") or "").strip()
            if cached_cov_raw and Path(cached_cov_raw).is_file():
                thumb_kwargs["pre_resolved_cover"] = (
                    Path(cached_cov_raw),
                    str(branding_info.get("cover_source") or "paid_api"),
                )
            if paid_enabled and eff_paid_key:
                thumb_kwargs["paid_api_key"] = eff_paid_key
            th_res = auto_thumbnail_engine.create_episode_thumbnail(
                mc or "02",
                episode_id,
                eff_title,
                out_dir,
                **thumb_kwargs,
            )
            tp = Path(th_res["thumb_path"])
            if tp.is_file():
                thumb_path = str(tp)
                print(f"🖼️ [ProdSuite Thumb] {tp.name} (source={th_res.get('cover_source')})", flush=True)
        except Exception as ex:
            msg = f"thumbnail: {type(ex).__name__}: {str(ex)[:140]}"
            errors.append(msg)
            print(f"⚠️ [ProdSuite] {msg}", flush=True)
    else:
        print(f"ℹ️ [ProdSuite Thumb] skipped by delivery profile (mode={mc}, group={profile['group']})", flush=True)

    # 5) 9:16 Highlight Short — disabled by default in MODE_DELIVERY_PROFILES (opt-in via ENABLE_HIGHLIGHT_CUTTER=true)
    short_mp4_path = ""
    _, _, probed_dur = shared_media_core.ffprobe_video_meta(v_path, {"width": 1280, "height": 720, "total_duration": 0})
    is_longform_clip = (eff_aspect == "16:9") or (probed_dur >= 90.0)
    if mc in HIGHLIGHT_LONGFORM_MODES and is_longform_clip and _env_flag("ENABLE_HIGHLIGHT_CUTTER", bool(profile["generate_short"])):
        try:
            with tempfile.TemporaryDirectory(prefix="hl_srt_") as hl_td:
                if eff_clean_video is not None:
                    hl_video_src = eff_clean_video
                    hl_burned = False
                    if orig_srt_text and float(branding_info.get("intro_duration") or 0.0) > 0.0:
                        unshifted_srt = Path(hl_td) / f"{safe_ep}_clean_src.srt"
                        unshifted_srt.write_text(orig_srt_text, encoding="utf-8")
                        hl_srt_src: Optional[Path] = unshifted_srt
                    else:
                        hl_srt_src = eff_srt if (eff_srt and eff_srt.is_file()) else None
                else:
                    hl_video_src = v_path
                    hl_burned = eff_burned_subs
                    hl_srt_src = eff_srt if (eff_srt and eff_srt.is_file()) else None

                hl_res = auto_highlight_cutter.cut_highlight_short(
                    hl_video_src,
                    hl_srt_src,
                    out_dir,
                    episode=episode_id,
                    mode=mc,
                    title=eff_title,
                    has_burned_subtitles=hl_burned,
                )
            out_sh = hl_res.get("output_path")
            if not hl_res.get("skipped") and out_sh is not None and Path(out_sh).is_file():
                short_mp4_path = str(out_sh)
                print(f"✂️ [ProdSuite Highlight] {Path(out_sh).name} (clean_src={eff_clean_video is not None})", flush=True)
        except Exception as ex:
            msg = f"highlight_cutter: {type(ex).__name__}: {str(ex)[:140]}"
            errors.append(msg)
            print(f"⚠️ [ProdSuite] {msg}", flush=True)

    # 6) QC Gate (technical checks + loudness + sync + geometry + caption + 4-frame Gemini Vision QC)
    qc_passed: Optional[bool] = None
    qc_summary = ""
    qc_issues: List[str] = []
    qc_metrics: Dict[str, Any] = {}
    if _env_flag("ENABLE_QC_GATE", True):
        try:
            has_srt = bool(eff_srt is not None and eff_srt.is_file())
            eff_exp_w = int(profile["expected_width"])
            eff_exp_h = int(profile["expected_height"])
            if eff_aspect != str(profile["aspect_ratio"]):
                if eff_aspect == "9:16":
                    eff_exp_w, eff_exp_h = 1080, 1920
                elif eff_aspect == "16:9":
                    eff_exp_w, eff_exp_h = 1280, 720
            qc_res = qc_gate.run_qc_gate(
                v_path,
                srt_path=eff_srt if has_srt else None,
                short_path=short_mp4_path or None,
                thumb_path=thumb_path or None,
                episode=episode_id,
                require_srt=has_srt,
                mode=mc,
                delivery_profile=profile,
                caption_path=caption_path or None,
                meta_json_path=meta_json_path or None,
                intro_duration=float(branding_info.get("intro_duration") or 0.0),
                outro_duration=float(branding_info.get("outro_duration") or 0.0),
                expected_aspect_ratio=eff_aspect,
                expected_width=eff_exp_w,
                expected_height=eff_exp_h,
                mastering_metrics=master_info,
            )
            qc_passed = bool(qc_res.passed)
            qc_summary = str(qc_res.telegram_summary or "")
            qc_issues = list(qc_res.issues or [])
            qc_metrics = dict(qc_res.metrics or {})
            print(qc_summary, flush=True)
        except Exception as ex:
            msg = f"qc_gate: {type(ex).__name__}: {str(ex)[:140]}"
            errors.append(msg)
            print(f"⚠️ [ProdSuite] {msg}", flush=True)

    bundle = {
        "enabled": True,
        "mode": mc,
        "delivery_profile": profile,
        "episode_id": episode_id,
        "title": eff_title,
        "aspect_ratio": eff_aspect,
        "video_path": str(v_path),
        "clean_video_path": str(eff_clean_video) if eff_clean_video is not None else "",
        "srt_path": str(eff_srt) if (eff_srt and eff_srt.is_file()) else "",
        "thumb_path": thumb_path,
        "caption_path": caption_path,
        "meta_json_path": meta_json_path,
        "short_mp4_path": short_mp4_path,
        "branding": branding_info,
        "mastering": master_info,
        "qc_passed": qc_passed,
        "qc_issues": qc_issues,
        "qc_metrics": qc_metrics,
        "qc_summary": qc_summary,
        "errors": errors,
    }
    _write_bundle_json(out_dir, bundle)
    if qc_passed is False and _env_flag("STRICT_QC_GATE", False):
        raise QCGateBlockedError(f"STRICT_QC_GATE blocked delivery for {episode_id}: {'; '.join(qc_issues)[:240]}")
    return bundle


def deliver_companions_to_drive(
    episode_code: str,
    bundle: Dict[str, Any],
    *,
    story_mode: str = "",
) -> Dict[str, str]:
    """Upload ``_thumb.jpg``, ``_caption.txt``, and ``_SHORT.mp4`` to Drive with filename dedupe (replace/archive)."""
    results: Dict[str, str] = {}
    seen_names: set[str] = set()
    for key in ("thumb_path", "caption_path", "short_mp4_path"):
        raw = str(bundle.get(key) or "").strip()
        if not raw:
            continue
        fp = Path(raw)
        if not fp.is_file():
            continue
        if fp.name.lower() in seen_names:
            continue
        seen_names.add(fp.name.lower())
        try:
            url = dharma_drive_sync.upload_companion_file_to_drive(
                episode_code,
                fp,
                story_mode=story_mode,
                filename=fp.name,
                replace_existing=True,
            )
            results[key] = url
        except Exception as ex:
            print(f"⚠️ [Companion Drive] {fp.name}: {str(ex)[:100]}", flush=True)
            results[key] = ""
    return results


def resolve_telegram_destination(
    mode_code: str,
    *,
    bot_token: str = "",
    chat_id: str = "",
    channel_label: str = "Telegram",
    routes_json: Optional[str] = None,
) -> Tuple[str, str, Optional[int], str, bool]:
    """Resolve Telegram destination for ``mode_code`` via ``TELEGRAM_ROUTES_JSON`` with safe fallback."""
    mc = segment_cache.normalize_mode_code(mode_code) if mode_code else ""
    return shared_media_core.resolve_telegram_route(
        mc or mode_code,
        bot_token=bot_token,
        chat_id=chat_id,
        routes_json=routes_json,
        channel_label=channel_label,
    )


def send_video_to_telegram(
    video_path: Union[str, Path],
    caption: str,
    *,
    bot_token: str,
    chat_id: str,
    filename: Optional[str] = None,
    channel_label: str = "Telegram",
    message_thread_id: Optional[int] = None,
    mode_code: str = "",
) -> bool:
    """Send any MP4 to Telegram with real ffprobe width/height/duration, optional topic thread, and supports_streaming=true."""
    eff_tok, eff_chat, eff_tid, eff_lbl = bot_token, chat_id, message_thread_id, channel_label
    if mode_code and eff_tid is None:
        r_tok, r_chat, r_tid, r_lbl, matched = resolve_telegram_destination(
            mode_code, bot_token=bot_token, chat_id=chat_id, channel_label=channel_label
        )
        if matched:
            eff_tok, eff_chat, eff_tid, eff_lbl = r_tok, r_chat, r_tid, r_lbl
    vp = Path(video_path)
    vw, vh, vdur = shared_media_core.ffprobe_video_meta(vp)
    kwargs: Dict[str, Any] = {
        "filename": filename or vp.name,
        "meta": {"width": vw, "height": vh, "total_duration": vdur},
        "channel_label": eff_lbl,
    }
    if eff_tid is not None:
        kwargs["message_thread_id"] = eff_tid
    return shared_media_core.send_telegram_video(
        vp,
        caption,
        eff_tok,
        eff_chat,
        **kwargs,
    )


def deliver_companions_to_telegram(
    episode_code: str,
    bundle: Dict[str, Any],
    *,
    bot_token: str,
    chat_id: str,
    channel_label: str = "Telegram",
    title: str = "",
    message_thread_id: Optional[int] = None,
    mode_code: str = "",
) -> Dict[str, bool]:
    """Send ``_thumb.jpg``, ``_caption.txt``, and ``_SHORT.mp4`` to Telegram without raising."""
    results: Dict[str, bool] = {}
    eff_mode = segment_cache.normalize_mode_code(str(mode_code or bundle.get("mode") or ""))
    eff_tok, eff_chat, eff_tid, eff_lbl = bot_token, chat_id, message_thread_id, channel_label
    if eff_mode and eff_tid is None:
        r_tok, r_chat, r_tid, r_lbl, matched = resolve_telegram_destination(
            eff_mode, bot_token=bot_token, chat_id=chat_id, channel_label=channel_label
        )
        if matched:
            eff_tok, eff_chat, eff_tid, eff_lbl = r_tok, r_chat, r_tid, r_lbl
    if not (eff_tok and eff_chat):
        return results
    label = title or episode_code
    prof = bundle.get("delivery_profile")
    if not isinstance(prof, dict):
        prof = get_mode_delivery_profile(eff_mode, str(bundle.get("aspect_ratio") or ""))
    if eff_mode == "08":
        cap_header = "📝 Captions (YouTube Shorts + TikTok + Reels)"
    else:
        cap_header = (
            "📝 แคปชั่น YouTube + Facebook"
            if prof.get("group") == "longform"
            else "📝 แคปชั่น Shorts + TikTok + Reels"
        )

    tid_kw: Dict[str, Any] = {"message_thread_id": eff_tid} if eff_tid is not None else {}

    thumb_raw = str(bundle.get("thumb_path") or "").strip()
    if thumb_raw and Path(thumb_raw).is_file():
        results["thumb_path"] = shared_media_core.send_telegram_photo(
            Path(thumb_raw),
            f"🖼️ ปกตอน {label}",
            eff_tok,
            eff_chat,
            channel_label=eff_lbl,
            **tid_kw,
        )

    cap_raw = str(bundle.get("caption_path") or "").strip()
    if cap_raw and Path(cap_raw).is_file():
        results["caption_path"] = shared_media_core.send_telegram_document(
            Path(cap_raw),
            f"{cap_header} | {label}",
            eff_tok,
            eff_chat,
            filename=Path(cap_raw).name,
            channel_label=eff_lbl,
            **tid_kw,
        )

    short_raw = str(bundle.get("short_mp4_path") or "").strip()
    if short_raw and Path(short_raw).is_file():
        sp = Path(short_raw)
        sw, sh, sdur = shared_media_core.ffprobe_video_meta(sp)
        results["short_mp4_path"] = shared_media_core.send_telegram_video(
            sp,
            f"✂️ คลิปไฮไลต์ 9:16 | {label}",
            eff_tok,
            eff_chat,
            filename=sp.name,
            meta={"width": sw, "height": sh, "total_duration": sdur},
            channel_label=eff_lbl,
            **tid_kw,
        )
    return results


def _find_main_mp4(hint: str = "", ep_dir_name: str = "") -> Optional[Path]:
    if hint and Path(hint).is_file():
        return Path(hint)
    skip_dirs = {".git", "node_modules", "_v292_tmp", "_phys_tmp", "_delivery_out", "_segment_cache", "_patch_out", "_patch_cache"}
    skip_suffixes = ("_SHORT.mp4", "_tgcomp.mp4", "_v292mix.mp4", "_intro.mp4", "_outro.mp4", "_wm.mp4")
    cands: List[Tuple[float, Path]] = []
    if ep_dir_name:
        direct = REPO_ROOT / f"{ep_dir_name}_final.mp4"
        if direct.is_file():
            return direct
    for p in REPO_ROOT.rglob("*.mp4"):
        if any(part in skip_dirs for part in p.parts):
            continue
        if p.name.endswith(skip_suffixes):
            continue
        try:
            st = p.stat()
            if st.st_size > 20_000:
                cands.append((st.st_mtime, p))
        except OSError:
            continue
    if not cands:
        return None
    cands.sort(key=lambda x: x[0], reverse=True)
    return cands[0][1]


def _sync_chosen_bgm_into_cache(cache_dir: Path, bgm_file_hint: Path) -> str:
    if not bgm_file_hint.is_file():
        return ""
    bgm_rel = bgm_file_hint.read_text(encoding="utf-8", errors="ignore").strip()
    if not bgm_rel:
        return ""
    manifest_p = cache_dir / segment_cache.MANIFEST_FILENAME
    if manifest_p.is_file():
        try:
            manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
            if not manifest.get("bgm_path"):
                manifest["bgm_path"] = bgm_rel
                segment_cache.save_manifest(cache_dir, manifest)
        except Exception:
            pass
    return bgm_rel


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run Round-4 post-production suite for rendered episode MP4.")
    parser.add_argument("--mode", default=os.environ.get("MODE_CODE", "09"))
    parser.add_argument("--episode-id", default=os.environ.get("EP_NUMBER", ""))
    parser.add_argument("--ep-dir", default=os.environ.get("EP_DIR", ""))
    parser.add_argument("--video", default=os.environ.get("VIDEO_FILE", ""))
    parser.add_argument("--clean-video", default=os.environ.get("CLEAN_VIDEO_FILE", ""))
    parser.add_argument("--aspect-ratio", default=os.environ.get("ASPECT_RATIO", "9:16"))
    parser.add_argument("--title", default=os.environ.get("CLIP_TITLE", ""))
    parser.add_argument("--srt", default="")
    parser.add_argument("--script", default="")
    parser.add_argument("--reference", default="")
    parser.add_argument("--already-has-bgm", action="store_true", help="Skip mixing extra BGM (only normalize to -14 LUFS).")
    parser.add_argument("--no-existing-bgm", action="store_true", help="Allow audio_mastering to auto-pick local BGM if present.")
    parser.add_argument("--output-dir", default=str(DEFAULT_DELIVERY_DIR))
    args = parser.parse_args(argv)

    mc = segment_cache.normalize_mode_code(args.mode)
    ep_dir_name = str(args.ep_dir or "").strip()
    delivery_meta: Dict[str, Any] = {}
    if ep_dir_name:
        dm_p = REPO_ROOT / "episodes" / ep_dir_name / "delivery_meta.json"
        if dm_p.is_file():
            try:
                delivery_meta = json.loads(dm_p.read_text(encoding="utf-8"))
            except Exception:
                delivery_meta = {}

    video_p = _find_main_mp4(args.video, ep_dir_name)
    if video_p is None:
        print("⚠️ [ProdSuite CLI] ไม่พบไฟล์ MP4 หลัก -> ข้าม post-production suite", flush=True)
        return 0

    ep_id = str(args.episode_id or delivery_meta.get("episode_id") or ep_dir_name or video_p.stem).strip()
    title = str(args.title or delivery_meta.get("title") or ep_id).strip()
    aspect = str(delivery_meta.get("aspect_ratio") or args.aspect_ratio or "9:16").strip()
    clean_video_p = str(args.clean_video or delivery_meta.get("clean_video_path") or "").strip()
    srt_p = str(args.srt or delivery_meta.get("srt_path") or "").strip()
    if not srt_p and ep_dir_name:
        cand_srt = REPO_ROOT / "episodes" / ep_dir_name / f"{ep_dir_name}.srt"
        if cand_srt.is_file():
            srt_p = str(cand_srt)
    script_p = str(args.script or delivery_meta.get("script_path") or "").strip()
    ref_txt = str(args.reference or delivery_meta.get("reference") or "").strip()

    bgm_rel = _sync_chosen_bgm_into_cache(segment_cache.DEFAULT_CACHE_ROOT, REPO_ROOT / "_v292_chosen_bgm.txt")
    if args.no_existing_bgm:
        eff_already_bgm = False
    else:
        eff_already_bgm = bool(
            args.already_has_bgm
            or mc in ("08", "11", "92")
            or bgm_rel
            or (REPO_ROOT / "_v292_chosen_bgm.txt").is_file()
        )

    bundle = run_delivery_production_suite(
        video_p,
        mode=mc,
        episode_id=ep_id,
        title=title,
        aspect_ratio=aspect,
        srt_path=srt_p or None,
        script_path=script_p or None,
        reference=ref_txt,
        output_dir=args.output_dir,
        already_has_bgm=eff_already_bgm,
        bgm_path=bgm_rel or None,
        clean_video_path=clean_video_p or None,
    )
    print(f"✅ [ProdSuite CLI] done mode={mc} ep={ep_id} errors={len(bundle.get('errors') or [])}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
