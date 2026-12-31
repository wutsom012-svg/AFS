#!/usr/bin/env python3
"""
Mode 12 Self-Contained Delivery Helper (Google Drive + Telegram Topic 12).

- Uploads rendered MP4 / Thumbnail / Script pack to Google Drive subfolder `12_ละครยาว_25D`
  via `DHARMA_GAS_URL` (zero modification of existing repo delivery scripts).
- Sends preview/notification to Telegram Topic 12 via `TELEGRAM_ROUTES_JSON` with automatic
  fallback to `TG_YOUTUBE_BOT_TOKEN` / `TELEGRAM_BOT_TOKEN` & chat ID secrets.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

DRIVE_SUBFOLDER_DEFAULT = "12_ละครยาว_25D"
MODE12_STORY_MODE = "CUTOUT_LONGFORM_DRAMA"


def resolve_telegram_route(topic_key: str = "12") -> Tuple[str, str, Optional[int]]:
    """
    Resolve (bot_token, chat_id, message_thread_id) from TELEGRAM_ROUTES_JSON (Topic 12),
    with graceful fallback to standard repo Telegram secrets.
    """
    routes_raw = os.getenv("TELEGRAM_ROUTES_JSON", "").strip()
    if routes_raw:
        try:
            routes = json.loads(routes_raw)
            for candidate in (topic_key, f"mode{topic_key}", "mode_12", "cutout_drama", "12_cutout_longform_drama"):
                entry = routes.get(candidate)
                if isinstance(entry, dict):
                    token = str(entry.get("bot_token") or entry.get("token") or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
                    chat_id = str(entry.get("chat_id") or os.getenv("TELEGRAM_CHAT_ID", "")).strip()
                    thread_id = entry.get("thread_id") or entry.get("message_thread_id") or entry.get("topic_id")
                    if token and chat_id:
                        return token, chat_id, int(thread_id) if thread_id is not None else None
        except Exception:
            pass

    token = (
        os.getenv("TG_YOUTUBE_BOT_TOKEN", "").strip()
        or os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    )
    chat_id = (
        os.getenv("TG_YOUTUBE_CHAT_ID", "").strip()
        or os.getenv("TELEGRAM_CHAT_ID", "").strip()
    )
    thread_env = os.getenv("TG_TOPIC_12_THREAD_ID", "").strip()
    thread_id = int(thread_env) if thread_env.isdigit() else None
    return token, chat_id, thread_id


def build_gas_upload_payload(
    file_path: Path,
    subfolder: str = DRIVE_SUBFOLDER_DEFAULT,
    mime_type: str = "video/mp4",
    *,
    episode_code: str = "",
    story_mode: str = MODE12_STORY_MODE,
) -> Dict[str, Any]:
    """
    Build a GAS V7.6 organizer-compatible upload payload for `DHARMA_GAS_URL`:
    - MP4 files use `action: "upload_episode_video"` -> saved directly to `Dharma_Finished_Videos/<subfolder>/<filename>`.
    - Companion files (`_thumb.jpg`, `_chapters.txt`, `script.md`) use `action: "upload_episode_image"`
      with `episode_code: ""` so GAS saves them directly inside `Dharma_Finished_Videos/<subfolder>/<filename>`
      right alongside the MP4.
    """
    p = Path(file_path)
    target_sub = str(subfolder or DRIVE_SUBFOLDER_DEFAULT).strip() or DRIVE_SUBFOLDER_DEFAULT
    b64_data = base64.b64encode(p.read_bytes()).decode("ascii")
    is_video = p.suffix.lower() == ".mp4" or str(mime_type).lower().startswith("video/")

    if is_video:
        return {
            "action": "upload_episode_video",
            "episode_code": episode_code or p.stem,
            "story_mode": story_mode,
            "subfolder": target_sub,
            "filename": p.name,
            "base64": b64_data,
            "replace_existing": True,
            "dedupe_policy": "archive_or_replace",
        }

    return {
        "action": "upload_episode_image",
        "episode_code": episode_code,
        "story_mode": story_mode,
        "subfolder": target_sub,
        "filename": p.name,
        "mime_type": mime_type,
        "base64": b64_data,
        "replace_existing": True,
        "dedupe_policy": "archive_or_replace",
    }


def upload_file_to_drive_gas(
    file_path: Path,
    subfolder: str = DRIVE_SUBFOLDER_DEFAULT,
    mime_type: str = "video/mp4",
    *,
    episode_code: str = "",
    story_mode: str = MODE12_STORY_MODE,
) -> Optional[str]:
    """Upload file to Google Drive (`Dharma_Finished_Videos/<subfolder>/`) via GAS V7.6 `DHARMA_GAS_URL`."""
    gas_url = os.getenv("DHARMA_GAS_URL", "").strip()
    p = Path(file_path)
    if not gas_url or not p.exists():
        return None
    try:
        import requests
    except Exception:
        return None

    size_mb = p.stat().st_size / (1024 * 1024)
    if size_mb > 38.0:
        # GAS base64 POST limit safety; still upload thumbnail/chapters/script and skip oversized raw blob
        print(f"⚠️ [Drive] {p.name} is {size_mb:.1f} MB (>38 MB GAS limit); upload via Actions artifact.", flush=True)
        return None

    payload = build_gas_upload_payload(
        p,
        subfolder=subfolder,
        mime_type=mime_type,
        episode_code=episode_code,
        story_mode=story_mode,
    )
    timeout_pair = (30, 240) if payload["action"] == "upload_episode_video" else (20, 90)
    for attempt in (1, 2):
        try:
            r = requests.post(gas_url, json=payload, timeout=timeout_pair)
            if r.status_code != 200:
                print(f"⚠️ [Drive] HTTP {r.status_code} for {p.name}: {r.text[:140]}", flush=True)
                return None
            data = r.json() if "json" in r.headers.get("content-type", "").lower() else json.loads(r.text)
            if isinstance(data, dict) and data.get("ok") is False:
                print(f"⚠️ [Drive] GAS rejected {p.name} ({payload['action']}): {data.get('error')}", flush=True)
                return None
            if isinstance(data, dict):
                url = str(
                    data.get("file_url")
                    or data.get("folder_url")
                    or data.get("url")
                    or data.get("fileUrl")
                    or data.get("file_id")
                    or data.get("id")
                    or ""
                ).strip()
                if url:
                    print(f"☁️ [Drive] Uploaded {p.name} -> {subfolder}/ ({url})", flush=True)
                    return url
            return None
        except Exception as exc:
            print(f"⚠️ [Drive] Upload attempt {attempt}/2 warning for {p.name}: {exc}", flush=True)
            if attempt == 2:
                return None
    return None


def _extract_video_rotation(stream: Dict[str, Any]) -> int:
    """Return display rotation degrees from ffprobe stream tags or side_data_list."""
    if not isinstance(stream, dict):
        return 0
    tags = stream.get("tags") or {}
    if isinstance(tags, dict) and tags.get("rotate") is not None:
        try:
            return int(round(float(tags["rotate"])))
        except (ValueError, TypeError):
            pass
    for sd in stream.get("side_data_list") or []:
        if isinstance(sd, dict) and sd.get("rotation") is not None:
            try:
                return int(round(float(sd["rotation"])))
            except (ValueError, TypeError):
                pass
    return 0


def ffprobe_video_meta(video_path: Path) -> Tuple[int, int, int]:
    """Probe exact integer (width, height, duration_sec) from video via ffprobe, respecting rotation tags."""
    import subprocess

    w, h, dur = 0, 0, 1
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,duration:stream_tags=rotate:stream_side_data=rotation:format=duration",
                "-of",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if r.returncode == 0 and r.stdout.strip():
            info = json.loads(r.stdout)
            streams = info.get("streams") or []
            sdur = None
            if streams:
                st0 = streams[0]
                pw = int(st0.get("width") or 0)
                ph = int(st0.get("height") or 0)
                if pw > 0 and ph > 0:
                    rot = _extract_video_rotation(st0)
                    if abs(rot) % 180 == 90:
                        pw, ph = ph, pw
                    w, h = pw, ph
                sdur = st0.get("duration")
            fdur = (info.get("format") or {}).get("duration")
            raw_dur = fdur if fdur is not None else sdur
            if raw_dur is not None:
                dur = max(1, int(round(float(raw_dur))))
    except Exception:
        pass
    return w, h, max(1, dur)


def _prepare_tg_video_thumb(thumb_jpg: Optional[Path], video_mp4: Path, w: int, h: int) -> Optional[Path]:
    """Build a Telegram-compliant <=320px JPEG thumbnail (<200 KB) preserving video aspect ratio."""
    out_thumb = video_mp4.with_name(video_mp4.stem + "_tgthumb.jpg")
    if thumb_jpg and thumb_jpg.exists():
        try:
            from PIL import Image

            with Image.open(thumb_jpg) as im:
                rgb = im.convert("RGB")
                rgb.thumbnail((320, 320), Image.Resampling.LANCZOS)
                rgb.save(out_thumb, format="JPEG", quality=82, optimize=True)
            if out_thumb.exists() and 500 < out_thumb.stat().st_size <= 195_000:
                return out_thumb
        except Exception:
            pass
    try:
        import subprocess

        scale_expr = "scale=-2:320,setsar=1" if (h > 0 and w > 0 and h >= w) else "scale=320:-2,setsar=1"
        r = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error", "-ss", "1.0",
                "-i", str(video_mp4), "-vframes", "1",
                "-vf", scale_expr, "-q:v", "4", str(out_thumb),
            ],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if r.returncode == 0 and out_thumb.exists() and 500 < out_thumb.stat().st_size <= 195_000:
            return out_thumb
    except Exception:
        pass
    return None


def send_telegram_mode12_notification(
    caption: str,
    thumb_jpg: Optional[Path] = None,
    video_mp4: Optional[Path] = None,
) -> bool:
    """Send preview photo/video or notification message to Telegram Topic 12."""
    token, chat_id, thread_id = resolve_telegram_route("12")
    if not token or not chat_id:
        print("ℹ️ [Telegram] No Telegram credentials configured; skipping notification.", flush=True)
        return False

    try:
        import requests
    except Exception:
        return False

    base_data: Dict[str, Any] = {"chat_id": chat_id}
    if thread_id is not None:
        base_data["message_thread_id"] = thread_id

    # If video <= 48 MB, send full MP4 directly with ffprobe width/height/duration so 16:9 never squishes
    if video_mp4 and video_mp4.exists() and video_mp4.stat().st_size <= 48 * 1024 * 1024:
        url = f"https://api.telegram.org/bot{token}/sendVideo"
        vw, vh, vdur = ffprobe_video_meta(video_mp4)
        data: Dict[str, Any] = dict(
            base_data,
            caption=caption[:1024],
            supports_streaming="true",
            duration=int(vdur),
        )
        if vw > 0 and vh > 0:
            data["width"] = int(vw)
            data["height"] = int(vh)
        tg_thumb = _prepare_tg_video_thumb(thumb_jpg, video_mp4, vw, vh)
        print(
            f"📐 [Mode 12 TG Meta] {vw}x{vh} | {vdur}s | supports_streaming=true | thumb={'OK' if tg_thumb else 'none'}",
            flush=True,
        )
        try:
            with video_mp4.open("rb") as vf:
                files: Dict[str, Any] = {"video": (video_mp4.name, vf, "video/mp4")}
                tf_handle = None
                try:
                    if tg_thumb and tg_thumb.exists():
                        tf_handle = tg_thumb.open("rb")
                        files["thumbnail"] = (tg_thumb.name, tf_handle, "image/jpeg")
                    r = requests.post(url, data=data, files=files, timeout=120)
                finally:
                    if tf_handle:
                        tf_handle.close()
            if r.status_code == 200:
                print("✅ [Telegram] Sent Mode 12 video preview to Topic 12.", flush=True)
                return True
        except Exception as exc:
            print(f"⚠️ [Telegram] Video upload fallback to photo: {exc}", flush=True)
        finally:
            if tg_thumb and tg_thumb.exists():
                tg_thumb.unlink(missing_ok=True)

    if thumb_jpg and thumb_jpg.exists():
        url = f"https://api.telegram.org/bot{token}/sendPhoto"
        data = dict(base_data, caption=caption[:1024])
        try:
            with thumb_jpg.open("rb") as pf:
                r = requests.post(url, data=data, files={"photo": (thumb_jpg.name, pf, "image/jpeg")}, timeout=60)
            if r.status_code == 200:
                print("✅ [Telegram] Sent Mode 12 thumbnail & summary to Topic 12.", flush=True)
                return True
        except Exception as exc:
            print(f"⚠️ [Telegram] Photo send error: {exc}", flush=True)

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        r = requests.post(url, data=dict(base_data, text=caption[:4000]), timeout=30)
        return r.status_code == 200
    except Exception:
        return False


def deliver_mode12_outputs(
    summary: Dict[str, Any],
    drive_subfolder: str = DRIVE_SUBFOLDER_DEFAULT,
) -> Dict[str, Any]:
    """Upload MP4, _thumb.jpg, _chapters.txt, and script.md to Google Drive (`12_ละครยาว_25D`) & notify Topic 12."""
    mp4 = Path(summary["final_mp4"]) if summary.get("final_mp4") else None
    thumb = Path(summary["thumbnail_jpg"]) if summary.get("thumbnail_jpg") else None
    chapters_txt = Path(summary["chapters_txt"]) if summary.get("chapters_txt") else None
    script_md = Path(summary["script_md"]) if summary.get("script_md") else None

    drive_links: Dict[str, Optional[str]] = {}
    if mp4 and mp4.exists():
        drive_links["video"] = upload_file_to_drive_gas(mp4, subfolder=drive_subfolder, mime_type="video/mp4")
    if thumb and thumb.exists():
        drive_links["thumbnail"] = upload_file_to_drive_gas(thumb, subfolder=drive_subfolder, mime_type="image/jpeg")
    if chapters_txt and chapters_txt.exists():
        drive_links["chapters_txt"] = upload_file_to_drive_gas(
            chapters_txt, subfolder=drive_subfolder, mime_type="text/plain; charset=utf-8"
        )
    if script_md and script_md.exists():
        drive_links["script_md"] = upload_file_to_drive_gas(
            script_md, subfolder=drive_subfolder, mime_type="text/markdown; charset=utf-8"
        )

    title = summary.get("title", "Mode 12 Cutout Drama")
    mode = summary.get("mode", "auto_full")
    dur = summary.get("duration_sec", 0)
    lines = [
        f"🎭 Mode 12 — 2.5D Paper-Cutout Drama ({mode})",
        f"📖 {title}",
    ]
    if dur:
        lines.append(f"⏱️ ความยาว: {dur:.1f} วินาที | 1920x1080 24fps")
    if drive_links.get("video"):
        lines.append(f"☁️ Drive ({drive_subfolder}): {drive_links['video']}")
    elif drive_links.get("thumbnail"):
        lines.append(f"🖼️ Drive Thumb ({drive_subfolder}): {drive_links['thumbnail']}")
    elif drive_links.get("script_md"):
        lines.append(f"📝 Script on Drive ({drive_subfolder}): {drive_links['script_md']}")

    tg_ok = send_telegram_mode12_notification(
        caption="\n".join(lines),
        thumb_jpg=thumb,
        video_mp4=mp4,
    )
    return {"drive_links": drive_links, "telegram_sent": tg_ok}
