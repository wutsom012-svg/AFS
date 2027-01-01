#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Auto thumbnail, 16:9 intro/outro card, and 9:16 watermark engine.

Cover resolution priority (strictly ordered):
  1. Custom cover in `assets/covers/<mode>/<episode>.png/.jpg/.jpeg`
  2. Paid 16:9 cover generation via `GEMINI_IMAGE_PAID_KEY` (fallback: `PAID_IMAGE_API_KEY`; ONLY when `USE_PAID_IMAGE=true`)
  3. Clean raw scene image from free model renders
  4. Sharpest frame extracted from clean `video_path` (when subtitles are not burned in)
  5. Optional `default_cover.png/.jpg` or dark gradient fallback
"""
from __future__ import annotations

import argparse
import base64
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from gemini_client import API_BASE_GEMINI, redact_key_error  # noqa: E402
from shared_media_core import fit_cover_image, sanitize_positive_flux_prompt  # noqa: E402

try:
    import numpy as np
except Exception:  # pragma: no cover - optional fallback
    np = None  # type: ignore[assignment]

try:
    import cv2  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional fallback
    cv2 = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_COVERS_DIR = REPO_ROOT / "assets" / "covers"
LONGFORM_COVER_MODES = frozenset({"01", "02", "03", "09", "92"})
DEFAULT_LANDSCAPE_SIZE: Tuple[int, int] = (1280, 720)
DEFAULT_PORTRAIT_SIZE: Tuple[int, int] = (1080, 1920)
DEFAULT_INTRO_DURATION = 2.0
DEFAULT_OUTRO_DURATION = 4.0

USE_PAID_IMAGE_ENV_VAR = "USE_PAID_IMAGE"
PAID_IMAGE_ENV_VAR = "GEMINI_IMAGE_PAID_KEY"
PAID_IMAGE_FALLBACK_ENV_VAR = "PAID_IMAGE_API_KEY"
PAID_IMAGE_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-image",
    "gemini-3.1-flash-lite-image",
)

MODE_ALIASES: Dict[str, str] = {
    "AUDIOBOOK": "01",
    "DUAL_MOM_SON": "01",
    "BOOK_FILE": "01",
    "TRIPITAKA_SERIES": "02",
    "SUTTACENTRAL": "02",
    "HISTORY_LONGFORM": "03",
    "PROMPT_HISTORY": "03",
    "PSYCH_COMEDY": "05",
    "PSYCH_COMEDY_2D": "05",
    "TON_FREESTYLE_TALK": "05",
    "SHADIAN": "07",
    "SHADIAN_2D": "07",
    "SHADIAN_ASSET_DIRECTOR": "07",
    "ARCADE_ASMR": "08",
    "PHYSICS_ASMR": "08",
    "MATH_BATTLE": "08",
    "COOKING_ASMR": "08",
    "AUTO_ANIME": "09",
    "ANIME": "09",
    "ANIME_MYSTERY_LEGEND": "09",
    "AUTO_COMPILATION": "92",
}

_MODE_VISUAL_MOODS: Dict[str, str] = {
    "01": "warm candlelit ancient Indian forest monastery atmosphere, serene wisdom ambiance",
    "02": "cinematic atmospheric sacred realism, ancient Indian Bodh Gaya forest grove, lush full emerald-green leafy Bodhi tree canopy, deep teal and emerald twilight sky lit by a glowing golden full moon, warm golden rays, blooming sacred lotus pond, distant silhouetted hemispherical Sanchi sandstone stupa, warm golden amber clay oil lamp glow, floating fireflies, dramatic depth of field, rich realistic textures",
    "03": "cinematic historical documentary realism, 35mm film photography aesthetic, dramatic chiaroscuro lighting, authentic ancient period architecture and textures, atmospheric depth",
    "09": "Solo Leveling manhwa anime film still, crisp cel shading, mysterious dramatic rim lighting",
    "92": "epic theatrical documentary compilation scene, deep moody lighting rays, layered depth",
}

_BOLD_FONT_NAMES: Tuple[str, ...] = (
    "Kanit-Bold.ttf",
    "NotoSansThai-Bold.ttf",
    "Prompt-Bold.ttf",
    "Sarabun-Bold.ttf",
    "Kanit-SemiBold.ttf",
    "Kanit-Medium.ttf",
)

_SYSTEM_FONT_CANDIDATES: Tuple[str, ...] = (
    "/usr/share/fonts/truetype/noto/NotoSansThai-Bold.ttf",
    "/usr/share/fonts/opentype/tlwg/Loma-Bold.otf",
    "/usr/share/fonts/truetype/tlwg/Loma-Bold.ttf",
    "/usr/share/fonts/opentype/tlwg/Garuda-Bold.otf",
    "/usr/share/fonts/truetype/tlwg/Garuda-Bold.ttf",
    "/usr/share/fonts/opentype/tlwg/Waree-Bold.otf",
    "/usr/share/fonts/truetype/tlwg/Waree-Bold.ttf",
    "/usr/share/fonts/opentype/tlwg/Loma.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)

_COVER_EXTS: Tuple[str, ...] = (".png", ".jpg", ".jpeg")


def normalize_mode_code(mode: str) -> str:
    """Normalize a channel mode alias or folder code into its `assets/covers/<mode>` directory name."""
    raw = str(mode or "").strip()
    if not raw:
        return ""
    up = raw.upper()
    if up in MODE_ALIASES:
        return MODE_ALIASES[up]
    if raw.isdigit():
        return raw.zfill(2) if len(raw) == 1 else raw
    return raw


def _episode_stem_candidates(episode: str) -> List[str]:
    raw = str(episode or "").strip()
    if not raw:
        return []
    stem = Path(raw).stem.strip() or raw
    candidates: List[str] = [stem]
    m = re.match(r"^ep[\s._-]*(\d+)$", stem, flags=re.IGNORECASE)
    if m:
        num = int(m.group(1))
        for alt in (f"EP{num:02d}", f"EP{num}"):
            if alt not in candidates:
                candidates.append(alt)
    return candidates


def _resolve_covers_dir(covers_dir: Optional[Union[str, Path]] = None) -> Path:
    return Path(covers_dir) if covers_dir is not None else DEFAULT_COVERS_DIR


def find_custom_cover(
    mode: str,
    episode: str,
    covers_dir: Optional[Union[str, Path]] = None,
) -> Optional[Path]:
    """Return the first existing custom cover `<covers_dir>/<mode>/<episode>.png/.jpg/.jpeg`."""
    mode_code = normalize_mode_code(mode)
    if not mode_code:
        return None
    mode_dir = _resolve_covers_dir(covers_dir) / mode_code
    if not mode_dir.is_dir():
        return None
    for stem in _episode_stem_candidates(episode):
        for ext in _COVER_EXTS:
            cand = mode_dir / f"{stem}{ext}"
            if cand.is_file() and cand.stat().st_size > 0:
                return cand
    return None


def find_channel_logo(
    mode: str,
    covers_dir: Optional[Union[str, Path]] = None,
) -> Optional[Path]:
    """Return `<covers_dir>/<mode>/logo.png` when present and non-empty."""
    mode_code = normalize_mode_code(mode)
    if not mode_code:
        return None
    logo = _resolve_covers_dir(covers_dir) / mode_code / "logo.png"
    if logo.is_file() and logo.stat().st_size > 0:
        return logo
    return None


def _find_default_cover(
    mode: str,
    covers_dir: Optional[Union[str, Path]] = None,
) -> Optional[Path]:
    mode_code = normalize_mode_code(mode)
    if not mode_code:
        return None
    mode_dir = _resolve_covers_dir(covers_dir) / mode_code
    if not mode_dir.is_dir():
        return None
    for ext in _COVER_EXTS:
        cand = mode_dir / f"default_cover{ext}"
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
    return None


def build_paid_cover_prompt(
    mode: str,
    episode: str,
    title: str = "",
    scene_hint: str = "",
) -> str:
    """Build an English-only 16:9 cover background prompt free of Thai text and AI-slop tokens."""
    mode_code = normalize_mode_code(mode)
    mood = _MODE_VISUAL_MOODS.get(
        mode_code,
        "cinematic documentary film still, moody atmospheric depth",
    )
    parts: List[str] = [mood]
    clean_hint = sanitize_positive_flux_prompt(scene_hint)
    if clean_hint:
        parts.append(clean_hint)
    clean_title = sanitize_positive_flux_prompt(title)
    clean_title = re.sub(r"\([^)]*\)", " ", clean_title)
    clean_title = re.sub(r"\b(?:EP\.?\s*\d+|TIPITAKA[-_A-Z0-9.]+|HIST[-_A-Z0-9]+|BOOK[-_A-Z0-9]+|(?:UD|MN|DN|SN|AN|ITI)\s*\d+(?:\.\d+)?(?:-P\d+)?)\b", " ", clean_title, flags=re.IGNORECASE)
    clean_title = re.sub(r"\s+", " ", clean_title).strip(" ,.-—–|:")
    if clean_title and clean_title.lower() not in clean_hint.lower():
        parts.append(f"inspired by theme: {clean_title}")
    elif not clean_hint:
        clean_ep = sanitize_positive_flux_prompt(episode)
        if clean_ep:
            parts.append(f"atmospheric key visual for episode {clean_ep}")

    parts.extend(
        [
            "dramatic lighting",
            "clean negative space for headline",
            "horizontal 16:9 widescreen composition",
        ]
    )
    body = ", ".join(p.strip(" ,.") for p in parts if p.strip(" ,."))
    # Strip any accidental trailing 'no text' duplicates before appending canonical guard.
    body = re.sub(
        r",?\s*(?:no text|no watermark|no letters)\b",
        "",
        body,
        flags=re.IGNORECASE,
    ).strip(" ,.")
    return f"{body}, no text, no watermark, no letters"


def _save_fitted_image(
    raw_bytes: bytes,
    out_path: Path,
    size: Tuple[int, int] = DEFAULT_LANDSCAPE_SIZE,
) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(io.BytesIO(raw_bytes)) as im:
        fitted = fit_cover_image(im, size[0], size[1], head_safe_landscape=True, mode="RGB")
        if out_path.suffix.lower() in (".jpg", ".jpeg"):
            fitted.save(out_path, format="JPEG", quality=92, optimize=True)
        else:
            fitted.save(out_path, format="PNG")
    return out_path.is_file() and out_path.stat().st_size > 0


def is_paid_image_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return True ONLY when USE_PAID_IMAGE is explicitly set to 'true'."""
    source = os.environ if env is None else env
    return str(source.get(USE_PAID_IMAGE_ENV_VAR) or "").strip().lower() == "true"


def _split_paid_image_keys(raw: str) -> List[str]:
    """Split comma/semicolon/newline-separated paid API keys into a clean deduplicated list."""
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
    """Resolve one or more paid image API keys (comma-separated supported) ONLY when USE_PAID_IMAGE='true'."""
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
    """Resolve primary paid image API key ONLY when USE_PAID_IMAGE='true': explicit -> GEMINI_IMAGE_PAID_KEY -> PAID_IMAGE_API_KEY."""
    keys = resolve_paid_image_api_keys(explicit_key=explicit_key, env=env)
    return keys[0] if keys else ""


def _resolve_paid_image_api_key(explicit_key: Optional[str] = None) -> str:
    """Backward-compatible alias for `resolve_paid_image_api_key`."""
    return resolve_paid_image_api_key(explicit_key)


_PAID_RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


def generate_paid_cover_image(
    prompt: str,
    out_path: Union[str, Path],
    api_key: Optional[str] = None,
    size: Tuple[int, int] = DEFAULT_LANDSCAPE_SIZE,
    timeout: int = 65,
) -> bool:
    """Generate a 16:9 background cover using paid key ONLY when USE_PAID_IMAGE='true'."""
    if not is_paid_image_enabled():
        return False
    eff_keys = resolve_paid_image_api_keys(api_key)
    if not eff_keys:
        return False

    pref_model = os.environ.get("PAID_IMAGE_MODEL", "").strip()
    models_queue = list(dict.fromkeys([m for m in (pref_model, *PAID_IMAGE_MODELS) if m]))
    ar_tag = "16:9" if size[0] >= size[1] else "9:16"
    p_out = Path(out_path)
    req_headers = {"User-Agent": "AnimeStudioFactory/14.1"}
    retry_delays = (1.0, 2.0)

    for eff_key in eff_keys:
        for mdl in models_queue:
            for use_img_cfg in (True, False):
                gen_cfg: Dict[str, Any] = {"responseModalities": ["IMAGE"]}
                if use_img_cfg:
                    gen_cfg["imageConfig"] = {"aspectRatio": ar_tag}
                resp = None
                req_failed = False
                for attempt in range(len(retry_delays) + 1):
                    try:
                        resp = requests.post(
                            f"{API_BASE_GEMINI}/{mdl}:generateContent?key={eff_key}",
                            headers=req_headers,
                            json={
                                "contents": [{"parts": [{"text": str(prompt or "").strip()}]}],
                                "generationConfig": gen_cfg,
                            },
                            timeout=timeout,
                        )
                    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as ex:
                        if attempt < len(retry_delays):
                            time.sleep(retry_delays[attempt])
                            continue
                        print(
                            f"⚠️ [AutoCover] {mdl} request error: {redact_key_error(ex)}",
                            flush=True,
                        )
                        req_failed = True
                        break
                    except Exception as ex:
                        print(
                            f"⚠️ [AutoCover] {mdl} request error: {redact_key_error(ex)}",
                            flush=True,
                        )
                        req_failed = True
                        break
                    if resp.status_code in _PAID_RETRYABLE_STATUSES and attempt < len(retry_delays):
                        time.sleep(retry_delays[attempt])
                        continue
                    break

                if req_failed or resp is None:
                    break

                if resp.status_code == 200:
                    try:
                        payload = resp.json()
                    except Exception:
                        break
                    img_b64: Optional[str] = None
                    for cand in payload.get("candidates") or []:
                        for prt in ((cand or {}).get("content") or {}).get("parts") or []:
                            if not isinstance(prt, dict) or prt.get("thought") is True:
                                continue
                            idata = prt.get("inlineData") or prt.get("inline_data") or {}
                            data_val = idata.get("data")
                            mime = str(idata.get("mimeType") or idata.get("mime_type") or "")
                            if data_val and (not mime or mime.startswith("image/")):
                                img_b64 = data_val
                                break
                        if img_b64:
                            break
                    if img_b64:
                        try:
                            raw_bytes = base64.b64decode(img_b64)
                            if _save_fitted_image(raw_bytes, p_out, size=size):
                                return True
                        except Exception as ex:
                            print(
                                f"⚠️ [AutoCover] failed saving image from {mdl}: {redact_key_error(ex)}",
                                flush=True,
                            )
                    break
                if resp.status_code == 400 and use_img_cfg:
                    continue
                print(
                    f"⚠️ [AutoCover] {mdl} HTTP {resp.status_code}: {redact_key_error(resp.text)}",
                    flush=True,
                )
                break
    return False


def compute_sharpness_score(image_or_path: Union[Image.Image, str, Path]) -> float:
    """Compute a non-negative Laplacian-variance sharpness score for a PIL Image or image file path."""
    if isinstance(image_or_path, Image.Image):
        gray = image_or_path.convert("L")
    else:
        with Image.open(image_or_path) as im:
            gray = im.convert("L")

    if gray.width < 3 or gray.height < 3:
        return 0.0

    if cv2 is not None and np is not None:
        arr_u8 = np.asarray(gray, dtype=np.uint8)
        return max(0.0, float(cv2.Laplacian(arr_u8, cv2.CV_64F).var()))

    if np is not None:
        arr = np.asarray(gray, dtype=np.float64)
        lap = (
            arr[:-2, 1:-1]
            + arr[2:, 1:-1]
            + arr[1:-1, :-2]
            + arr[1:-1, 2:]
            - 4.0 * arr[1:-1, 1:-1]
        )
        return max(0.0, float(np.var(lap)))

    kernel = ImageFilter.Kernel(
        (3, 3),
        (0, 1, 0, 1, -4, 1, 0, 1, 0),
        scale=1,
        offset=128,
    )
    lap_im = gray.filter(kernel)
    return max(0.0, float(ImageStat.Stat(lap_im).var[0]))


def _probe_video_duration(video_path: Path) -> float:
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
            timeout=15,
        )
        txt = (r.stdout or "").strip()
        if r.returncode == 0 and txt:
            return max(0.0, float(txt))
    except Exception:
        pass
    return 0.0


def extract_sharpest_frame(
    video_path: Union[str, Path],
    out_path: Union[str, Path],
    sample_count: int = 6,
    size: Optional[Tuple[int, int]] = None,
) -> Optional[Path]:
    """Extract candidate frames via FFmpeg (or OpenCV fallback) and save the sharpest frame."""
    v_path = Path(video_path)
    if not v_path.is_file():
        return None
    p_out = Path(out_path)
    count = max(1, int(sample_count))

    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        duration = _probe_video_duration(v_path)
        if duration > 0.2:
            if count == 1:
                timestamps = [round(duration * 0.5, 3)]
            else:
                start = duration * 0.10
                span = duration * 0.80
                timestamps = [
                    round(start + span * (i / float(count - 1)), 3)
                    for i in range(count)
                ]
        else:
            timestamps = [round(0.5 + i * 1.5, 3) for i in range(count)]

        candidates: List[Path] = []
        for idx, ts in enumerate(timestamps, start=1):
            frame_p = tmp_dir / f"cand_{idx:02d}.jpg"
            try:
                r = subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-v",
                        "error",
                        "-ss",
                        f"{ts:.3f}",
                        "-i",
                        str(v_path),
                        "-vframes",
                        "1",
                        "-q:v",
                        "2",
                        str(frame_p),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if r.returncode == 0 and frame_p.is_file() and frame_p.stat().st_size > 0:
                    candidates.append(frame_p)
            except Exception:
                continue

        if not candidates:
            single_p = tmp_dir / "cand_single.jpg"
            try:
                r = subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-v",
                        "error",
                        "-ss",
                        "1.0",
                        "-i",
                        str(v_path),
                        "-vframes",
                        "1",
                        "-q:v",
                        "2",
                        str(single_p),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if r.returncode == 0 and single_p.is_file() and single_p.stat().st_size > 0:
                    candidates.append(single_p)
            except Exception:
                pass

        best_path: Optional[Path] = None
        best_score = -1.0
        for cand in candidates:
            try:
                score = compute_sharpness_score(cand)
            except Exception:
                continue
            if score > best_score:
                best_score = score
                best_path = cand

        if best_path is not None:
            p_out.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(best_path) as im:
                rgb = im.convert("RGB")
                if size is not None:
                    rgb = fit_cover_image(rgb, size[0], size[1], head_safe_landscape=True, mode="RGB")
                if p_out.suffix.lower() in (".jpg", ".jpeg"):
                    rgb.save(p_out, format="JPEG", quality=92, optimize=True)
                else:
                    rgb.save(p_out, format="PNG")
            return p_out if p_out.is_file() else None

        # Optional OpenCV fallback if FFmpeg could not extract any frames.
        if cv2 is not None:
            cap = cv2.VideoCapture(str(v_path))
            try:
                total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                if total_frames > 0:
                    indices = (
                        [total_frames // 2]
                        if count == 1
                        else [
                            int(round((total_frames - 1) * (0.10 + 0.80 * i / float(count - 1))))
                            for i in range(count)
                        ]
                    )
                    best_im: Optional[Image.Image] = None
                    best_cv_score = -1.0
                    for fi in indices:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, fi))
                        ok, frame = cap.read()
                        if not ok or frame is None:
                            continue
                        rgb_arr = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                        pil_im = Image.fromarray(rgb_arr)
                        sc = compute_sharpness_score(pil_im)
                        if sc > best_cv_score:
                            best_cv_score = sc
                            best_im = pil_im
                    if best_im is not None:
                        p_out.parent.mkdir(parents=True, exist_ok=True)
                        if size is not None:
                            best_im = fit_cover_image(
                                best_im, size[0], size[1], head_safe_landscape=True, mode="RGB"
                            )
                        if p_out.suffix.lower() in (".jpg", ".jpeg"):
                            best_im.save(p_out, format="JPEG", quality=92, optimize=True)
                        else:
                            best_im.save(p_out, format="PNG")
                        return p_out if p_out.is_file() else None
            finally:
                cap.release()

    return None


_RAW_IMAGE_EXTS: Tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp")
_EXCLUDED_RAW_IMAGE_TOKENS: Tuple[str, ...] = (
    "_subs",
    "sub_",
    "_vignette",
    "_thumb",
    "logo",
    "contact_sheet",
    "intro_overlay",
    "outro_card",
    "_prep_",
)


def _is_clean_raw_image_path(path_obj: Path) -> bool:
    if not path_obj.is_file() or path_obj.suffix.lower() not in _RAW_IMAGE_EXTS:
        return False
    try:
        if path_obj.stat().st_size <= 0:
            return False
    except OSError:
        return False
    name_low = path_obj.name.lower()
    parts_low = {p.lower() for p in path_obj.parts}
    if "_subs" in parts_low:
        return False
    return not any(tok in name_low for tok in _EXCLUDED_RAW_IMAGE_TOKENS)


def select_sharpest_raw_image(
    image_paths: Sequence[Union[str, Path]],
    out_path: Optional[Union[str, Path]] = None,
    size: Optional[Tuple[int, int]] = None,
) -> Optional[Path]:
    """Select the sharpest clean raw scene image (ignoring subtitle/overlay/thumb files)."""
    best_path: Optional[Path] = None
    best_score = -1.0
    for raw_p in image_paths or ():
        if raw_p is None or not str(raw_p).strip():
            continue
        cand = Path(raw_p)
        if not _is_clean_raw_image_path(cand):
            continue
        try:
            score = compute_sharpness_score(cand)
        except Exception:
            continue
        if score > best_score:
            best_score = score
            best_path = cand

    if best_path is None:
        return None
    if out_path is not None and size is not None:
        p_out = Path(out_path)
        p_out.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(best_path) as im:
            rgb = fit_cover_image(im.convert("RGB"), size[0], size[1], head_safe_landscape=True, mode="RGB")
            if p_out.suffix.lower() in (".jpg", ".jpeg"):
                rgb.save(p_out, format="JPEG", quality=92, optimize=True)
            else:
                rgb.save(p_out, format="PNG")
        return p_out if p_out.is_file() else best_path
    return best_path


def resolve_cover_image(
    mode: str,
    episode: str,
    *,
    video_path: Optional[Union[str, Path]] = None,
    raw_scene_images: Optional[Sequence[Union[str, Path]]] = None,
    has_burned_subtitles: bool = False,
    title: str = "",
    scene_hint: str = "",
    covers_dir: Optional[Union[str, Path]] = None,
    work_dir: Optional[Union[str, Path]] = None,
    size: Tuple[int, int] = DEFAULT_LANDSCAPE_SIZE,
    paid_api_key: Optional[str] = None,
) -> Tuple[Optional[Path], str]:
    """Resolve cover background: custom -> paid 16:9 API (longform) -> raw scene image -> clean video frame -> default/gradient."""
    mode_code = normalize_mode_code(mode)

    # (1) Custom cover in assets/covers/<mode>/<episode>.png/.jpg/.jpeg
    custom = find_custom_cover(mode_code, episode, covers_dir=covers_dir)
    if custom is not None:
        return custom, "custom_cover"

    out_base = Path(work_dir) if work_dir is not None else Path(tempfile.gettempdir())
    out_base.mkdir(parents=True, exist_ok=True)
    safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", str(episode or "episode")).strip("_") or "episode"

    # (2) Paid 16:9 generation for longform modes ONLY when USE_PAID_IMAGE='true'
    is_landscape = int(size[0]) >= int(size[1])
    eff_key = _resolve_paid_image_api_key(paid_api_key) if is_paid_image_enabled() else ""
    if is_paid_image_enabled() and mode_code in LONGFORM_COVER_MODES and is_landscape and eff_key:
        prompt = build_paid_cover_prompt(mode_code, episode, title=title, scene_hint=scene_hint)
        paid_path = out_base / f"{safe_ep}_paid_bg.jpg"
        if generate_paid_cover_image(prompt, paid_path, api_key=paid_api_key, size=size):
            return paid_path, "paid_api"

    # (3) Clean raw scene image (pre-subtitle burn-in)
    if raw_scene_images:
        raw_out = out_base / f"{safe_ep}_raw_bg.jpg"
        picked = select_sharpest_raw_image(raw_scene_images, out_path=raw_out, size=size)
        if picked is not None:
            return picked, "raw_scene_image"

    # (4) Sharpest frame from video ONLY when subtitles are not burned into video_path
    if not has_burned_subtitles and video_path is not None and Path(video_path).is_file():
        frame_path = out_base / f"{safe_ep}_frame_bg.jpg"
        extracted = extract_sharpest_frame(video_path, frame_path, size=size)
        if extracted is not None:
            return extracted, "video_frame"

    # (5) Graceful fallback: channel default_cover or gradient canvas
    default_cover = _find_default_cover(mode_code, covers_dir=covers_dir)
    if default_cover is not None:
        return default_cover, "default_cover"
    return None, "fallback_gradient"


def find_thai_font(
    font_path: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
) -> Optional[Path]:
    """Locate a Thai-capable bold font file, prioritizing explicit path then repo fonts then system fonts."""
    if font_path is not None:
        fp = Path(font_path)
        if fp.is_file():
            return fp

    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    for rel_dir in ("_fonts", "assets/fonts", "fonts"):
        fdir = root / rel_dir
        if not fdir.is_dir():
            continue
        for fname in _BOLD_FONT_NAMES:
            cand = fdir / fname
            if cand.is_file():
                return cand
        for pattern in ("*.ttf", "*.otf"):
            matches = sorted(p for p in fdir.glob(pattern) if p.is_file())
            if matches:
                return matches[0]

    local_fonts_dir = Path.home() / ".local" / "share" / "fonts"
    for fname in ("Kanit-Bold.ttf", "Kanit-SemiBold.ttf", "NotoSansThai-Bold.ttf"):
        cand = local_fonts_dir / fname
        if cand.is_file():
            return cand

    for sys_fp in _SYSTEM_FONT_CANDIDATES:
        cand = Path(sys_fp)
        if cand.is_file():
            return cand

    return None


def _load_font(
    size: int,
    font_path: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
) -> Union[ImageFont.FreeTypeFont, ImageFont.ImageFont]:
    fp = find_thai_font(font_path=font_path, repo_root=repo_root)
    if fp is not None:
        try:
            return ImageFont.truetype(str(fp), max(12, int(size)))
        except Exception:
            pass
    return ImageFont.load_default()


_GENERIC_SERIES_PREFIXES = (
    "พระไตรปิฎก",
    "สารคดีประวัติศาสตร์",
    "หนังสือเสียงธรรมะ",
    "หนังสือเสียง",
    "บทพูดแม่ลูก",
)

_MODE_FALLBACK_HEADLINES: Dict[str, str] = {
    "01": "ข้อคิด แม่ตอบลูก",
    "02": "พุทธพจน์ ตื่นรู้",
    "03": "จุดเปลี่ยน โลก",
    "09": "ตำนาน ลึกลับ",
}

_TRAILING_THAI_CONNECTORS = frozenset(
    {"ที่", "ของ", "และ", "กับ", "ใน", "จาก", "เพื่อ", "โดย", "แห่ง", "ซึ่ง", "สู่", "บทที่", "ตอนที่"}
)

_LATIN_OR_PALI_RE = re.compile(r"[A-Za-z\u0100-\u024F\u1E00-\u1EFF]")
_THAI_CHAR_RE = re.compile(r"[\u0E00-\u0E7F]")
_THAI_COMBINING_RE = re.compile(r"[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]")


def _extract_thai_only_phrase(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not cleaned:
        return ""
    cleaned = re.sub(r"[?？]{2,}", "?", cleaned)
    cleaned = re.sub(r"[!！]{2,}", "!", cleaned)
    cleaned = re.sub(r"^EP\.?\s*\d+\s*[:\-–—|]\s*", "", cleaned, flags=re.IGNORECASE).strip()

    # Strip parenthetical/bracketed episode or English/Pali tags
    cleaned = re.sub(r"\([^)]*[A-Za-z\u0100-\u024F\u1E00-\u1EFF][^)]*\)", " ", cleaned)
    cleaned = re.sub(r"\[[^\]]*\]", " ", cleaned)
    cleaned = re.sub(r"\(\s*ตอนที่\s*\d+(?:/\d+)?\s*\)", " ", cleaned)
    cleaned = re.sub(r"\(\s*\d+(?:st|nd|rd|th)?\s*\)", " ", cleaned, flags=re.IGNORECASE)

    # Prefer the subtitle right side of `—` / `–` / `|` / `:` when the left side is a generic series prefix
    if re.search(r"[—–|:]", cleaned):
        parts = [p.strip() for p in re.split(r"[—–|:]", cleaned) if p.strip()]
        if len(parts) >= 2:
            left_th = _THAI_CHAR_RE.findall(parts[0])
            right_raw = " ".join(parts[1:])
            right_no_en = re.sub(r"[A-Za-z\u0100-\u024F\u1E00-\u1EFF0-9()]+", " ", right_raw).strip()
            right_th = _THAI_CHAR_RE.findall(right_no_en)
            if (
                any(parts[0].startswith(gp) for gp in _GENERIC_SERIES_PREFIXES)
                and (len(right_no_en.split()) >= 2 or len(right_th) >= 8)
                and len(left_th) > 0
            ):
                cleaned = right_raw

    # Strip episode/sutta codes and Latin/Pali tokens
    cleaned = re.sub(
        r"\b(?:TIPITAKA|HIST|BOOK|ENAB)[-_A-Za-z0-9.]+\b|\bEP\.?\s*\d+\b|\b(?:UD|MN|DN|SN|AN|ITI)\s*\d+(?:\.\d+)?(?:-P\d+)?\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[—–|:;/()]+", " ", cleaned)
    raw_tokens = [t.strip(" ,.-_'\"") for t in cleaned.split(" ") if t.strip(" ,.-_'\"")]
    thai_tokens: List[str] = []
    for tok in raw_tokens:
        if _LATIN_OR_PALI_RE.search(tok):
            continue
        if re.fullmatch(r"\d+(?:st|nd|rd|th)", tok, flags=re.IGNORECASE):
            continue
        if not _THAI_CHAR_RE.search(tok) and not re.fullmatch(r"\d+", tok):
            continue
        thai_tokens.append(tok)

    # Drop leading generic series prefix token if meaningful Thai topic tokens remain
    while len(thai_tokens) >= 2 and thai_tokens[0] in _GENERIC_SERIES_PREFIXES:
        rem_th = sum(len(_THAI_CHAR_RE.findall(t)) for t in thai_tokens[1:])
        if rem_th >= 6:
            thai_tokens.pop(0)
        else:
            break

    # Remove bare lone episode digits orphaned at start/end (keep numbers after 'ที่', e.g. 'โพธิสูตรที่ 1')
    while thai_tokens and re.fullmatch(r"\d+", thai_tokens[0]):
        thai_tokens.pop(0)
    while thai_tokens and re.fullmatch(r"\d+", thai_tokens[-1]):
        if len(thai_tokens) >= 2 and thai_tokens[-2].endswith("ที่"):
            break
        thai_tokens.pop()

    return re.sub(r"\s+", " ", " ".join(thai_tokens)).strip(" ,.-—–|:")


def _is_generic_only_phrase(phrase: str) -> bool:
    p = phrase.strip()
    if not p:
        return True
    if p in _GENERIC_SERIES_PREFIXES:
        return True
    stripped = re.sub(r"(?:\s+(?:บทที่|ตอนที่|ภาคที่|ชุดที่)(?:\s*\d+[\d_/-]*)?)+\s*$", "", p).strip()
    return not stripped or stripped in _GENERIC_SERIES_PREFIXES


def _trim_spaceless_thai(text: str, max_chars: int = 18) -> str:
    s = text.strip()
    cap = max(1, int(max_chars))
    if len(s) <= cap:
        return s
    try:
        from pythainlp.tokenize import word_tokenize  # type: ignore[import-not-found]

        words = [w for w in word_tokenize(s, keep_whitespace=False) if w.strip()]
        picked: List[str] = []
        total = 0
        for w in words:
            if picked and total + len(w) > cap:
                break
            if not picked and len(w) > cap:
                break
            picked.append(w)
            total += len(w)
        while len(picked) >= 2 and picked[-1] in _TRAILING_THAI_CONNECTORS:
            picked.pop()
        if picked:
            return "".join(picked).strip()
    except Exception:
        pass
    cut = cap
    while cut > 1 and _THAI_COMBINING_RE.match(s[cut]):
        cut -= 1
    return s[:cut].rstrip()


def compact_thai_headline(
    text: str,
    max_words: int = 3,
    *,
    max_chars: int = 18,
    mode: str = "",
    fallback_text: str = "",
) -> str:
    """Clean punctuation, remove episode/English codes, and shorten to a punchy 1-3 word (<=18 chars) Thai headline."""
    raw_in = str(text or "").strip()
    raw_fb = str(fallback_text or "").strip()
    if not raw_in and not raw_fb:
        return ""

    cleaned = _extract_thai_only_phrase(raw_in)
    word_cap = max(1, int(max_words))
    char_cap = max(1, int(max_chars))
    if _is_generic_only_phrase(cleaned) or len(_THAI_CHAR_RE.findall(cleaned)) < 4:
        fb_clean = _extract_thai_only_phrase(raw_fb)
        if not _is_generic_only_phrase(fb_clean) and len(_THAI_CHAR_RE.findall(fb_clean)) >= 4:
            cleaned = fb_clean
        else:
            mode_code = normalize_mode_code(mode)
            cleaned = _MODE_FALLBACK_HEADLINES.get(mode_code, "ธรรมะ นำใจ")
    elif len(cleaned) > char_cap and raw_fb:
        fb_clean = _extract_thai_only_phrase(raw_fb)
        if (
            not _is_generic_only_phrase(fb_clean)
            and len(_THAI_CHAR_RE.findall(fb_clean)) >= 4
            and len(fb_clean) <= char_cap
            and len(fb_clean.split()) <= word_cap
        ):
            cleaned = fb_clean

    tokens = [t for t in cleaned.split(" ") if t]
    picked: List[str] = []
    cur_len = 0
    for tok in tokens:
        if len(picked) >= word_cap:
            break
        add_len = len(tok) if not picked else (1 + len(tok))
        if cur_len + add_len <= char_cap:
            picked.append(tok)
            cur_len += add_len
        elif not picked:
            trimmed = _trim_spaceless_thai(tok, max_chars=char_cap)
            if trimmed:
                picked.append(trimmed)
                cur_len = len(trimmed)
            break
        else:
            break
    while len(picked) >= 2 and picked[-1] in _TRAILING_THAI_CONNECTORS:
        picked.pop()
    cleaned = " ".join(picked)

    cleaned = re.sub(r"[A-Za-z]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-—–|:")
    if len(cleaned) > char_cap:
        cleaned = _trim_spaceless_thai(cleaned, max_chars=char_cap).strip(" ,.-—–|:")
    return cleaned


def format_episode_label(episode: str, title: str = "") -> str:
    """Format an intro card episode title like `EP.01 ...` without duplicating prefixes."""
    raw_ep = str(episode or "").strip()
    m = re.match(r"^ep\.?\s*(\d+)$", raw_ep, flags=re.IGNORECASE)
    if m:
        ep_label = f"EP.{int(m.group(1)):02d}"
    else:
        ep_label = raw_ep.upper() if raw_ep else "EP.01"

    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
    clean_title = re.sub(r"[?？]{2,}", "?", clean_title)
    clean_title = re.sub(r"[!！]{2,}", "!", clean_title)
    if not clean_title:
        return ep_label
    if re.match(r"^EP\.?\s*\d+\b", clean_title, flags=re.IGNORECASE):
        return clean_title
    return f"{ep_label} {clean_title}"


def _make_gradient_bg(size: Tuple[int, int]) -> Image.Image:
    w, h = int(size[0]), int(size[1])
    img = Image.new("RGB", (w, h), (16, 18, 28))
    dr = ImageDraw.Draw(img)
    for y in range(h):
        t = y / float(max(1, h - 1))
        r = int(round(18 + 26 * t))
        g = int(round(22 + 12 * (1.0 - t)))
        b = int(round(40 - 16 * t))
        dr.line([(0, y), (w, y)], fill=(r, g, b))
    return img


def detect_negative_space_side(img: Image.Image) -> str:
    """Return 'left' or 'right' indicating which side has calmer negative space (ties prefer 'left')."""
    gray = img.convert("L")
    w, h = gray.size
    if w < 10 or h < 10:
        return "left"
    left_crop = gray.crop((0, int(h * 0.15), int(w * 0.45), int(h * 0.85)))
    right_crop = gray.crop((int(w * 0.55), int(h * 0.10), w, int(h * 0.78)))
    left_score = compute_sharpness_score(left_crop) + ImageStat.Stat(left_crop).stddev[0] * 1.5
    right_score = compute_sharpness_score(right_crop) + ImageStat.Stat(right_crop).stddev[0] * 1.5
    # Bias slightly toward 'left' because left placement stays naturally clear of YouTube's bottom-right timestamp.
    return "right" if right_score < (left_score * 0.85) else "left"


def compute_thumbnail_safe_text_rect(
    width: int,
    height: int,
    side: str = "left",
) -> Tuple[int, int, int, int]:
    """Return (x0, y0, x1, y1) strictly disjoint from YouTube's bottom-right 20% timestamp reserve."""
    w, h = int(width), int(height)
    if str(side or "left").strip().lower() == "right":
        return (
            int(round(w * 0.30)),
            int(round(h * 0.14)),
            int(round(w * 0.95)),
            int(round(h * 0.74)),
        )
    return (
        int(round(w * 0.05)),
        int(round(h * 0.24)),
        int(round(w * 0.74)),
        int(round(h * 0.84)),
    )


def _apply_directional_scrim(
    base_rgba: Image.Image,
    side: str = "left",
    max_alpha: int = 215,
) -> Image.Image:
    """Apply a smooth directional gradient shadow behind the headline side for 160px readability."""
    w, h = base_rgba.size
    scrim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dr = ImageDraw.Draw(scrim)
    is_right = str(side or "left").strip().lower() == "right"
    if not is_right:
        x_end = int(round(w * 0.76))
        span = max(1, x_end)
        for x in range(0, x_end):
            t = 1.0 - (x / float(span))
            alpha = int(round(max_alpha * (t ** 1.15)))
            dr.line([(x, 0), (x, h)], fill=(0, 0, 0, alpha))
    else:
        x_start = int(round(w * 0.24))
        span = max(1, w - x_start)
        for x in range(x_start, w):
            t = (x - x_start) / float(span)
            alpha = int(round(max_alpha * (t ** 1.15)))
            dr.line([(x, 0), (x, h)], fill=(0, 0, 0, alpha))
    return Image.alpha_composite(base_rgba, scrim)


def _apply_bottom_scrim(base_rgba: Image.Image, start_ratio: float = 0.42, max_alpha: int = 195) -> Image.Image:
    w, h = base_rgba.size
    scrim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dr = ImageDraw.Draw(scrim)
    y_start = int(round(h * start_ratio))
    span = max(1, h - y_start)
    for y in range(y_start, h):
        t = (y - y_start) / float(span)
        alpha = int(round(max_alpha * (t ** 1.25)))
        dr.line([(0, y), (w, y)], fill=(0, 0, 0, alpha))
    return Image.alpha_composite(base_rgba, scrim)


def _measure_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Union[ImageFont.FreeTypeFont, ImageFont.ImageFont],
    stroke_width: int = 0,
) -> Tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    return max(0, bbox[2] - bbox[0]), max(0, bbox[3] - bbox[1])


def _wrap_headline_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Union[ImageFont.FreeTypeFont, ImageFont.ImageFont],
    max_width: int,
    stroke_width: int,
    max_lines: int = 2,
) -> List[str]:
    clean = str(text or "").strip()
    if not clean:
        return []
    tw, _ = _measure_text(draw, clean, font, stroke_width)
    if tw <= max_width or max_lines <= 1:
        return [clean]

    words = clean.split(" ")
    if len(words) >= 2:
        lines: List[str] = []
        cur = ""
        for word in words:
            trial = f"{cur} {word}".strip()
            if cur and _measure_text(draw, trial, font, stroke_width)[0] > max_width and len(lines) < max_lines - 1:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        if cur:
            lines.append(cur)
        return lines[:max_lines]

    # Spaceless Thai fallback: split on a Thai word boundary nearest the midpoint.
    try:
        from pythainlp.tokenize import word_tokenize  # type: ignore[import-not-found]

        toks = [t for t in word_tokenize(clean, keep_whitespace=False) if t.strip()]
        if len(toks) >= 2:
            best_i = 1
            best_diff = float("inf")
            acc = 0
            half = len(clean) / 2.0
            for i in range(1, len(toks)):
                acc += len(toks[i - 1])
                diff = abs(acc - half)
                if diff < best_diff:
                    best_diff = diff
                    best_i = i
            l1 = "".join(toks[:best_i]).strip()
            l2 = "".join(toks[best_i:]).strip()
            if l1 and l2:
                return [l1, l2]
    except Exception:
        pass
    mid = len(clean) // 2
    while mid < len(clean) and _THAI_COMBINING_RE.match(clean[mid]):
        mid += 1
    if mid >= len(clean):
        mid = len(clean) // 2
        while mid > 1 and _THAI_COMBINING_RE.match(clean[mid]):
            mid -= 1
    return [clean[:mid].strip(), clean[mid:].strip()]


def _draw_styled_text_lines(
    canvas_rgba: Image.Image,
    lines: Sequence[str],
    center_y: int,
    font: Union[ImageFont.FreeTypeFont, ImageFont.ImageFont],
    fill: Tuple[int, int, int, int] = (255, 246, 214, 255),
    stroke_width: int = 6,
    shadow_offset: Tuple[int, int] = (4, 6),
    shadow_blur: int = 6,
) -> Image.Image:
    if not lines:
        return canvas_rgba
    w, h = canvas_rgba.size
    probe = ImageDraw.Draw(canvas_rgba)
    line_metrics = [_measure_text(probe, ln, font, stroke_width) for ln in lines]
    line_gap = max(8, int(round(max((mh for _, mh in line_metrics), default=40) * 0.22)))
    total_h = sum(mh for _, mh in line_metrics) + line_gap * max(0, len(lines) - 1)
    y_start = max(12, min(h - total_h - 12, center_y - total_h // 2))

    # Blurred drop shadow layer
    shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sdr = ImageDraw.Draw(shadow_layer)
    y_cur = y_start
    for ln, (lw, lh) in zip(lines, line_metrics):
        x_cur = (w - lw) // 2
        sdr.text(
            (x_cur + shadow_offset[0], y_cur + shadow_offset[1]),
            ln,
            font=font,
            fill=(0, 0, 0, 215),
            stroke_width=stroke_width,
            stroke_fill=(0, 0, 0, 215),
        )
        y_cur += lh + line_gap
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(1, shadow_blur)))
    out = Image.alpha_composite(canvas_rgba, shadow_layer)

    # Foreground bold text with thick black stroke
    fg_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fdr = ImageDraw.Draw(fg_layer)
    y_cur = y_start
    for ln, (lw, lh) in zip(lines, line_metrics):
        x_cur = (w - lw) // 2
        fdr.text(
            (x_cur, y_cur),
            ln,
            font=font,
            fill=fill,
            stroke_width=stroke_width,
            stroke_fill=(0, 0, 0, 255),
        )
        y_cur += lh + line_gap
    return Image.alpha_composite(out, fg_layer)


def _draw_aligned_text_in_rect(
    canvas_rgba: Image.Image,
    lines: Sequence[str],
    rect: Tuple[int, int, int, int],
    font: Union[ImageFont.FreeTypeFont, ImageFont.ImageFont],
    *,
    align: str = "left",
    fill: Tuple[int, int, int, int] = (255, 246, 214, 255),
    stroke_width: int = 8,
    shadow_offset: Tuple[int, int] = (5, 7),
    shadow_blur: int = 8,
) -> Tuple[Image.Image, Tuple[int, int, int, int]]:
    if not lines:
        return canvas_rgba, rect
    w, h = canvas_rgba.size
    x0, y0, x1, y1 = rect
    probe = ImageDraw.Draw(canvas_rgba)
    line_metrics = [_measure_text(probe, ln, font, stroke_width) for ln in lines]
    line_gap = max(10, int(round(max((mh for _, mh in line_metrics), default=48) * 0.20)))
    total_h = sum(mh for _, mh in line_metrics) + line_gap * max(0, len(lines) - 1)
    y_start = max(y0, min(y1 - total_h, y0 + (y1 - y0 - total_h) // 2))

    def _x_for(lw: int) -> int:
        if align == "right":
            return max(x0, x1 - lw)
        if align == "center":
            return max(x0, min(x1 - lw, x0 + (x1 - x0 - lw) // 2))
        return x0

    shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sdr = ImageDraw.Draw(shadow_layer)
    y_cur = y_start
    for ln, (lw, lh) in zip(lines, line_metrics):
        xc = _x_for(lw)
        sdr.text(
            (xc + shadow_offset[0], y_cur + shadow_offset[1]),
            ln,
            font=font,
            fill=(0, 0, 0, 230),
            stroke_width=stroke_width,
            stroke_fill=(0, 0, 0, 230),
        )
        y_cur += lh + line_gap
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(1, shadow_blur)))
    out = Image.alpha_composite(canvas_rgba, shadow_layer)

    fg_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fdr = ImageDraw.Draw(fg_layer)
    y_cur = y_start
    bx0, by0, bx1, by1 = x1, y1, x0, y0
    for ln, (lw, lh) in zip(lines, line_metrics):
        xc = _x_for(lw)
        fdr.text(
            (xc, y_cur),
            ln,
            font=font,
            fill=fill,
            stroke_width=stroke_width,
            stroke_fill=(0, 0, 0, 255),
        )
        bx0 = min(bx0, xc)
        by0 = min(by0, y_cur)
        bx1 = max(bx1, xc + lw)
        by1 = max(by1, y_cur + lh)
        y_cur += lh + line_gap
    return Image.alpha_composite(out, fg_layer), (bx0, by0, bx1, by1)


def _paste_logo(
    canvas_rgba: Image.Image,
    logo_path: Optional[Union[str, Path]],
    *,
    position: str = "top_right",
    max_w_ratio: float = 0.16,
    max_h_ratio: float = 0.16,
    margin: int = 28,
) -> Image.Image:
    if logo_path is None:
        return canvas_rgba
    lp = Path(logo_path)
    if not lp.is_file():
        return canvas_rgba
    try:
        with Image.open(lp) as im_lg:
            lg = im_lg.convert("RGBA")
    except Exception as ex:
        print(f"⚠️ [AutoCover] unreadable logo {lp}: {ex}", flush=True)
        return canvas_rgba

    cw, ch = canvas_rgba.size
    max_w = max(32, int(round(cw * max_w_ratio)))
    max_h = max(32, int(round(ch * max_h_ratio)))
    scale = min(max_w / float(max(1, lg.width)), max_h / float(max(1, lg.height)))
    nw = max(1, int(round(lg.width * scale)))
    nh = max(1, int(round(lg.height * scale)))
    lg = lg.resize((nw, nh), Image.Resampling.LANCZOS)

    if position == "top_left":
        pos = (margin, margin)
    elif position == "top_center":
        pos = ((cw - nw) // 2, margin)
    elif position == "bottom_left":
        pos = (margin, ch - nh - margin)
    elif position == "bottom_right":
        pos = (cw - nw - margin, ch - nh - margin)
    else:
        pos = (cw - nw - margin, margin)

    layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    layer.paste(lg, pos, lg)
    return Image.alpha_composite(canvas_rgba, layer)


def _fit_headline_font_and_lines(
    draw: ImageDraw.ImageDraw,
    headline: str,
    canvas_w: int,
    base_size: int,
    min_size: int,
    stroke_ratio: float = 0.09,
    max_lines: int = 2,
    font_path: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    max_width_px: Optional[int] = None,
) -> Tuple[Union[ImageFont.FreeTypeFont, ImageFont.ImageFont], List[str], int]:
    max_w = int(max_width_px) if max_width_px is not None else int(round(canvas_w * 0.86))
    size = base_size
    best_font = _load_font(size, font_path=font_path, repo_root=repo_root)
    best_lines = [headline] if headline else []
    best_stroke = max(3, int(round(size * stroke_ratio)))

    while size >= min_size:
        font = _load_font(size, font_path=font_path, repo_root=repo_root)
        stroke_w = max(3, int(round(size * stroke_ratio)))
        lines = _wrap_headline_lines(draw, headline, font, max_w, stroke_w, max_lines=max_lines)
        fits = all(_measure_text(draw, ln, font, stroke_w)[0] <= max_w for ln in lines)
        best_font, best_lines, best_stroke = font, lines, stroke_w
        if fits:
            break
        size -= 4
    return best_font, best_lines, best_stroke


def render_thumbnail(
    bg_image_path: Optional[Union[str, Path]],
    headline: str,
    out_path: Union[str, Path],
    *,
    logo_path: Optional[Union[str, Path]] = None,
    size: Tuple[int, int] = DEFAULT_LANDSCAPE_SIZE,
    font_path: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    placement: Optional[str] = None,
    mode: str = "",
) -> Path:
    """Render a High-CTR Thai thumbnail (1-3 words, <=18 chars) on negative space, reserving bottom-right 20%."""
    w, h = int(size[0]), int(size[1])
    base_rgb: Optional[Image.Image] = None
    if bg_image_path is not None and Path(bg_image_path).is_file():
        try:
            with Image.open(bg_image_path) as im_bg:
                base_rgb = fit_cover_image(im_bg, w, h, head_safe_landscape=True, mode="RGB")
        except Exception as ex:
            print(f"⚠️ [AutoCover] unreadable background {bg_image_path}: {ex}", flush=True)
    if base_rgb is None:
        base_rgb = _make_gradient_bg((w, h))

    side = placement if placement in ("left", "right") else detect_negative_space_side(base_rgb)
    if w >= h:
        canvas = _apply_directional_scrim(base_rgb.convert("RGBA"), side=side, max_alpha=215)
        logo_pos = "top_right" if side == "left" else "top_left"
    else:
        canvas = _apply_bottom_scrim(base_rgb.convert("RGBA"), start_ratio=0.40, max_alpha=215)
        logo_pos = "top_right"

    canvas = _paste_logo(canvas, logo_path, position=logo_pos, max_w_ratio=0.14, max_h_ratio=0.14, margin=max(20, int(w * 0.025)))

    short_headline = compact_thai_headline(headline, max_words=3, max_chars=18, mode=mode)
    if short_headline:
        probe = ImageDraw.Draw(canvas)
        if w >= h:
            rect = compute_thumbnail_safe_text_rect(w, h, side=side)
            max_rect_w = max(80, rect[2] - rect[0])
            base_sz = max(48, int(round(h * 0.165)))
            min_sz = max(28, int(round(h * 0.085)))
            font, lines, stroke_w = _fit_headline_font_and_lines(
                probe,
                short_headline,
                w,
                base_size=base_sz,
                min_size=min_sz,
                stroke_ratio=0.10,
                max_lines=2,
                font_path=font_path,
                repo_root=repo_root,
                max_width_px=max_rect_w,
            )
            canvas, _ = _draw_aligned_text_in_rect(
                canvas,
                lines,
                rect,
                font=font,
                align=side,
                fill=(255, 246, 214, 255),
                stroke_width=stroke_w,
                shadow_offset=(max(4, stroke_w // 2), max(5, stroke_w)),
                shadow_blur=max(5, stroke_w),
            )
        else:
            base_sz = max(36, int(round(h * 0.072)))
            min_sz = max(24, int(round(h * 0.040)))
            font, lines, stroke_w = _fit_headline_font_and_lines(
                probe,
                short_headline,
                w,
                base_size=base_sz,
                min_size=min_sz,
                stroke_ratio=0.10,
                max_lines=2,
                font_path=font_path,
                repo_root=repo_root,
            )
            canvas = _draw_styled_text_lines(
                canvas,
                lines,
                center_y=int(round(h * 0.72)),
                font=font,
                fill=(255, 246, 214, 255),
                stroke_width=stroke_w,
                shadow_offset=(max(3, stroke_w // 2), max(4, stroke_w)),
                shadow_blur=max(4, stroke_w),
            )

    p_out = Path(out_path)
    p_out.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(p_out, format="JPEG", quality=92, optimize=True)
    return p_out


def create_episode_thumbnail(
    mode: str,
    episode: str,
    headline: str,
    output_dir: Union[str, Path],
    *,
    video_path: Optional[Union[str, Path]] = None,
    raw_scene_images: Optional[Sequence[Union[str, Path]]] = None,
    has_burned_subtitles: bool = False,
    fallback_headline: str = "",
    pre_resolved_cover: Optional[Tuple[Optional[Union[str, Path]], str]] = None,
    scene_hint: str = "",
    covers_dir: Optional[Union[str, Path]] = None,
    aspect_ratio: str = "16:9",
    font_path: Optional[Union[str, Path]] = None,
    paid_api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve background cover (free-first), composite 1-3 word High-CTR Thai headline + logo, and save `<episode>_thumb.jpg`."""
    mode_code = normalize_mode_code(mode)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    size = DEFAULT_PORTRAIT_SIZE if str(aspect_ratio).strip() == "9:16" else DEFAULT_LANDSCAPE_SIZE
    short_headline = compact_thai_headline(
        headline,
        max_words=3,
        max_chars=18,
        mode=mode_code,
        fallback_text=fallback_headline,
    )

    cover_path: Optional[Path] = None
    cover_source = ""
    if pre_resolved_cover is not None:
        cand_p, cand_src = pre_resolved_cover
        if cand_p is not None and Path(cand_p).is_file():
            cover_path = Path(cand_p)
            cover_source = str(cand_src or "custom_cover")

    if cover_path is None:
        cover_path, cover_source = resolve_cover_image(
            mode_code,
            episode,
            video_path=video_path,
            raw_scene_images=raw_scene_images,
            has_burned_subtitles=has_burned_subtitles,
            title=short_headline or headline,
            scene_hint=scene_hint,
            covers_dir=covers_dir,
            work_dir=out_dir,
            size=size,
            paid_api_key=paid_api_key,
        )
    placement = "left"
    if cover_path is not None and Path(cover_path).is_file() and size[0] >= size[1]:
        try:
            with Image.open(cover_path) as im_cov:
                fitted = fit_cover_image(im_cov, size[0], size[1], head_safe_landscape=True, mode="RGB")
                placement = detect_negative_space_side(fitted)
        except Exception:
            placement = "left"
    text_rect = compute_thumbnail_safe_text_rect(size[0], size[1], side=placement)

    logo_path = find_channel_logo(mode_code, covers_dir=covers_dir)
    safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", str(episode or "episode")).strip("_") or "episode"
    thumb_path = out_dir / f"{safe_ep}_thumb.jpg"

    render_thumbnail(
        cover_path,
        short_headline,
        thumb_path,
        logo_path=logo_path,
        size=size,
        font_path=font_path,
        placement=placement,
        mode=mode_code,
    )
    return {
        "thumb_path": thumb_path,
        "cover_path": cover_path,
        "cover_source": cover_source,
        "logo_path": logo_path,
        "headline": short_headline,
        "placement": placement,
        "text_bbox": text_rect,
        "aspect_ratio": "9:16" if size == DEFAULT_PORTRAIT_SIZE else "16:9",
        "mode": mode_code,
    }


def _assert_landscape(aspect_ratio: str, width: int, height: int, fn_name: str) -> None:
    if str(aspect_ratio).strip() == "9:16" or int(height) >= int(width):
        raise ValueError(
            f"Static {fn_name} is disabled for 9:16 vertical shorts; use overlay_watermark() instead."
        )


def build_intro_card(
    cover_path: Optional[Union[str, Path]],
    output_path: Union[str, Path],
    *,
    episode: str = "EP01",
    title: str = "",
    logo_path: Optional[Union[str, Path]] = None,
    duration: float = DEFAULT_INTRO_DURATION,
    width: int = DEFAULT_LANDSCAPE_SIZE[0],
    height: int = DEFAULT_LANDSCAPE_SIZE[1],
    fps: int = 30,
    aspect_ratio: str = "16:9",
    font_path: Optional[Union[str, Path]] = None,
    sample_rate: int = 44100,
) -> Path:
    """Render a 2.0s 16:9 intro video with gentle Ken Burns zoom, logo, and episode label."""
    _assert_landscape(aspect_ratio, width, height, "intro card")
    dur = max(0.5, float(duration))
    w, h = int(width), int(height)
    frames = max(1, int(round(dur * int(fps))))
    p_out = Path(output_path)
    p_out.parent.mkdir(parents=True, exist_ok=True)
    ep_label = format_episode_label(episode, title=title)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        bg_png = tmp / "intro_bg.png"
        ov_png = tmp / "intro_overlay.png"

        base_rgb: Optional[Image.Image] = None
        if cover_path is not None and Path(cover_path).is_file():
            try:
                with Image.open(cover_path) as im_cov:
                    base_rgb = fit_cover_image(im_cov, w, h, head_safe_landscape=True, mode="RGB")
            except Exception as ex:
                print(f"⚠️ [IntroCard] unreadable cover {cover_path}: {ex}", flush=True)
        if base_rgb is None:
            base_rgb = _make_gradient_bg((w, h))
        base_rgb.save(bg_png, format="PNG")

        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        overlay = _apply_bottom_scrim(overlay, start_ratio=0.45, max_alpha=185)
        overlay = _paste_logo(overlay, logo_path, position="top_center", max_w_ratio=0.16, max_h_ratio=0.18, margin=max(24, int(h * 0.06)))
        probe = ImageDraw.Draw(overlay)
        font, lines, stroke_w = _fit_headline_font_and_lines(
            probe,
            ep_label,
            w,
            base_size=max(30, int(round(h * 0.088))),
            min_size=max(20, int(round(h * 0.048))),
            stroke_ratio=0.09,
            max_lines=2,
            font_path=font_path,
        )
        overlay = _draw_styled_text_lines(
            overlay,
            lines,
            center_y=int(round(h * 0.72)),
            font=font,
            fill=(255, 246, 214, 255),
            stroke_width=stroke_w,
            shadow_offset=(3, 5),
            shadow_blur=6,
        )
        overlay.save(ov_png, format="PNG")

        fade_d = min(0.35, dur * 0.25)
        fade_out_st = max(0.0, dur - fade_d)
        from shared_media_core import build_smooth_ken_burns_filter

        kb_vf = build_smooth_ken_burns_filter("zoom_in", num_frames=frames, width=w, height=h, fps=int(fps))
        vf = (
            f"[0:v]{kb_vf}[bg];"
            f"[bg][1:v]overlay=0:0:shortest=1,"
            f"fade=t=in:st=0:d={fade_d:.2f},fade=t=out:st={fade_out_st:.2f}:d={fade_d:.2f}[v]"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(bg_png),
                "-loop",
                "1",
                "-t",
                f"{dur:.2f}",
                "-i",
                str(ov_png),
                "-f",
                "lavfi",
                "-t",
                f"{dur:.2f}",
                "-i",
                f"anullsrc=channel_layout=stereo:sample_rate={int(sample_rate)}",
                "-filter_complex",
                vf,
                "-map",
                "[v]",
                "-map",
                "2:a",
                "-t",
                f"{dur:.2f}",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                "-movflags",
                "+faststart",
                str(p_out),
            ],
            check=True,
        )
    return p_out


def build_outro_card_image(
    out_path: Union[str, Path],
    *,
    logo_path: Optional[Union[str, Path]] = None,
    cover_path: Optional[Union[str, Path]] = None,
    cta_text: str = "ขอบคุณที่รับชม • กดติดตามเพื่อไม่พลาดตอนต่อไป",
    channel_name: str = "",
    size: Tuple[int, int] = DEFAULT_LANDSCAPE_SIZE,
    font_path: Optional[Union[str, Path]] = None,
) -> Path:
    """Create a 16:9 outro PNG with top branding strip (~28%) and unobstructed End Screen space (~68%)."""
    w, h = int(size[0]), int(size[1])
    bg: Optional[Image.Image] = None
    if cover_path is not None and Path(cover_path).is_file():
        try:
            with Image.open(cover_path) as im_cov:
                fitted = fit_cover_image(im_cov, w, h, head_safe_landscape=True, mode="RGB")
                blurred = fitted.filter(ImageFilter.GaussianBlur(radius=22)).convert("RGBA")
                dim = Image.new("RGBA", (w, h), (10, 12, 20, 210))
                bg = Image.alpha_composite(blurred, dim)
        except Exception as ex:
            print(f"⚠️ [OutroCard] unreadable cover {cover_path}: {ex}", flush=True)
    if bg is None:
        bg = _make_gradient_bg((w, h)).convert("RGBA")

    # Keep branding strictly within the upper ~28% strip so YouTube End Screen cards stay clear.
    band_h = int(round(h * 0.28))
    band = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bdr = ImageDraw.Draw(band)
    bdr.rectangle((0, 0, w, band_h), fill=(8, 10, 18, 165))
    bdr.line([(int(w * 0.08), band_h), (int(w * 0.92), band_h)], fill=(255, 224, 140, 110), width=2)
    bg = Image.alpha_composite(bg, band)

    margin = max(24, int(round(w * 0.03)))
    bg = _paste_logo(
        bg,
        logo_path,
        position="top_left",
        max_w_ratio=0.12,
        max_h_ratio=0.18,
        margin=margin,
    )

    clean_cta = re.sub(r"\s+", " ", str(cta_text or "")).strip()
    clean_ch = re.sub(r"\s+", " ", str(channel_name or "")).strip()
    header_lines = [ln for ln in (clean_ch, clean_cta) if ln]
    if header_lines:
        probe = ImageDraw.Draw(bg)
        max_text_w = int(round(w * 0.66))
        size_px = max(24, int(round(h * 0.048)))
        min_px = max(16, int(round(h * 0.026)))
        chosen_font = _load_font(size_px, font_path=font_path)
        chosen_stroke = max(2, int(round(size_px * 0.04)))
        while size_px >= min_px:
            cand_font = _load_font(size_px, font_path=font_path)
            cand_stroke = max(2, int(round(size_px * 0.04)))
            if all(_measure_text(probe, ln, cand_font, cand_stroke)[0] <= max_text_w for ln in header_lines):
                chosen_font, chosen_stroke = cand_font, cand_stroke
                break
            chosen_font, chosen_stroke = cand_font, cand_stroke
            size_px -= 2
        bg = _draw_styled_text_lines(
            bg,
            header_lines,
            center_y=band_h // 2,
            font=chosen_font,
            fill=(255, 246, 214, 255),
            stroke_width=chosen_stroke,
            shadow_offset=(2, 3),
            shadow_blur=4,
        )

    p_out = Path(out_path)
    p_out.parent.mkdir(parents=True, exist_ok=True)
    bg.convert("RGB").save(p_out, format="PNG")
    return p_out


def build_outro_card(
    output_path: Union[str, Path],
    *,
    logo_path: Optional[Union[str, Path]] = None,
    cover_path: Optional[Union[str, Path]] = None,
    cta_text: str = "ขอบคุณที่รับชม • กดติดตามเพื่อไม่พลาดตอนต่อไป",
    channel_name: str = "",
    duration: float = DEFAULT_OUTRO_DURATION,
    width: int = DEFAULT_LANDSCAPE_SIZE[0],
    height: int = DEFAULT_LANDSCAPE_SIZE[1],
    fps: int = 30,
    aspect_ratio: str = "16:9",
    font_path: Optional[Union[str, Path]] = None,
    sample_rate: int = 44100,
) -> Path:
    """Render a 4.0s 16:9 outro video with channel logo and clean space for YouTube End Screen."""
    _assert_landscape(aspect_ratio, width, height, "outro card")
    dur = max(0.5, float(duration))
    w, h = int(width), int(height)
    p_out = Path(output_path)
    p_out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        outro_png = Path(td) / "outro_card.png"
        build_outro_card_image(
            outro_png,
            logo_path=logo_path,
            cover_path=cover_path,
            cta_text=cta_text,
            channel_name=channel_name,
            size=(w, h),
            font_path=font_path,
        )
        fade_d = min(0.45, dur * 0.25)
        fade_out_st = max(0.0, dur - fade_d)
        vf = f"fade=t=in:st=0:d={fade_d:.2f},fade=t=out:st={fade_out_st:.2f}:d={fade_d:.2f}"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-loop",
                "1",
                "-t",
                f"{dur:.2f}",
                "-i",
                str(outro_png),
                "-f",
                "lavfi",
                "-t",
                f"{dur:.2f}",
                "-i",
                f"anullsrc=channel_layout=stereo:sample_rate={int(sample_rate)}",
                "-vf",
                vf,
                "-r",
                str(int(fps)),
                "-t",
                f"{dur:.2f}",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                "-movflags",
                "+faststart",
                str(p_out),
            ],
            check=True,
        )
    return p_out


def overlay_watermark(
    video_path: Union[str, Path],
    output_path: Union[str, Path],
    *,
    logo_path: Optional[Union[str, Path]] = None,
    mode: str = "",
    covers_dir: Optional[Union[str, Path]] = None,
    opacity: float = 0.45,
    position: str = "top_right",
    scale_ratio: float = 0.14,
    margin: int = 36,
    video_width: Optional[int] = None,
) -> Path:
    """Overlay a translucent corner logo watermark onto a video (primary branding path for 9:16 shorts)."""
    v_in = Path(video_path)
    v_out = Path(output_path)
    v_out.parent.mkdir(parents=True, exist_ok=True)

    resolved_logo: Optional[Path] = Path(logo_path) if logo_path is not None else None
    if resolved_logo is None and mode:
        resolved_logo = find_channel_logo(mode, covers_dir=covers_dir)

    logo_ok = False
    if resolved_logo is not None and resolved_logo.is_file():
        try:
            with Image.open(resolved_logo) as im_lg:
                logo_ok = im_lg.width > 0 and im_lg.height > 0
        except Exception as ex:
            print(f"⚠️ [Watermark] unreadable logo {resolved_logo}: {ex}", flush=True)

    if not logo_ok or resolved_logo is None:
        print(
            f"⚠️ [Watermark] logo missing/unreadable for mode={mode or '-'} -> passing video through without watermark",
            flush=True,
        )
        if v_in.is_file() and v_in.resolve() != v_out.resolve():
            shutil.copy2(v_in, v_out)
        return v_out

    alpha = max(0.05, min(1.0, float(opacity)))
    base_w = int(video_width) if video_width is not None else DEFAULT_PORTRAIT_SIZE[0]
    logo_w = max(48, int(round(base_w * float(scale_ratio))))
    m = max(0, int(margin))

    pos_map = {
        "top_right": f"W-w-{m}:{m}",
        "top_left": f"{m}:{m}",
        "bottom_right": f"W-w-{m}:H-h-{m}",
        "bottom_left": f"{m}:H-h-{m}",
    }
    overlay_expr = pos_map.get(str(position or "").strip().lower(), pos_map["top_right"])
    fc = (
        f"[1:v]format=rgba,colorchannelmixer=aa={alpha:.2f},scale={logo_w}:-1[wm];"
        f"[0:v][wm]overlay={overlay_expr}[v]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(v_in),
            "-i",
            str(resolved_logo),
            "-filter_complex",
            fc,
            "-map",
            "[v]",
            "-map",
            "0:a?",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(v_out),
        ],
        check=True,
    )
    return v_out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate Thai episode thumbnails, 16:9 intro/outro cards, or 9:16 watermarked clips."
    )
    parser.add_argument("--mode", required=True, help="Channel mode code (e.g. 01, 02, 03, 09, 92) or alias.")
    parser.add_argument("--episode", required=True, help="Episode identifier (e.g. EP01).")
    parser.add_argument("--headline", default="", help="Thai headline for thumbnail (3-5 words).")
    parser.add_argument("--output-dir", default=".", help="Output directory.")
    parser.add_argument("--video", default="", help="Optional video path for sharpest-frame fallback or watermark.")
    parser.add_argument("--covers-dir", default="", help="Optional override for assets/covers directory.")
    parser.add_argument("--aspect-ratio", default="16:9", choices=("16:9", "9:16"))
    parser.add_argument("--scene-hint", default="", help="Optional English visual hint for paid cover generation.")
    parser.add_argument("--build-intro", action="store_true", help="Also build 2.0s 16:9 intro card.")
    parser.add_argument("--build-outro", action="store_true", help="Also build 4.0s 16:9 outro card.")
    parser.add_argument("--watermark", action="store_true", help="Apply corner watermark to --video.")
    args = parser.parse_args(argv)

    out_dir = Path(args.output_dir)
    covers_dir = Path(args.covers_dir) if args.covers_dir else None
    video_p = Path(args.video) if args.video else None
    headline = args.headline or format_episode_label(args.episode)

    res = create_episode_thumbnail(
        args.mode,
        args.episode,
        headline,
        out_dir,
        video_path=video_p,
        scene_hint=args.scene_hint,
        covers_dir=covers_dir,
        aspect_ratio=args.aspect_ratio,
    )
    print(f"✅ Thumbnail: {res['thumb_path']} (source={res['cover_source']})", flush=True)

    safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", args.episode).strip("_") or "episode"
    if args.build_intro and args.aspect_ratio == "16:9":
        intro_p = build_intro_card(
            res["cover_path"],
            out_dir / f"{safe_ep}_intro.mp4",
            episode=args.episode,
            title=args.headline,
            logo_path=res["logo_path"],
            aspect_ratio=args.aspect_ratio,
        )
        print(f"✅ Intro card: {intro_p}", flush=True)

    if args.build_outro and args.aspect_ratio == "16:9":
        outro_p = build_outro_card(
            out_dir / f"{safe_ep}_outro.mp4",
            logo_path=res["logo_path"],
            cover_path=res["cover_path"],
            aspect_ratio=args.aspect_ratio,
        )
        print(f"✅ Outro card: {outro_p}", flush=True)

    if args.watermark and video_p is not None:
        wm_p = overlay_watermark(
            video_p,
            out_dir / f"{safe_ep}_wm.mp4",
            logo_path=res["logo_path"],
            mode=args.mode,
            covers_dir=covers_dir,
        )
        print(f"✅ Watermarked video: {wm_p}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
