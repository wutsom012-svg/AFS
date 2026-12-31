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


def upload_file_to_drive_gas(
    file_path: Path,
    subfolder: str = DRIVE_SUBFOLDER_DEFAULT,
    mime_type: str = "video/mp4",
) -> Optional[str]:
    """Upload file to Google Drive via DHARMA_GAS_URL webhook if configured."""
    gas_url = os.getenv("DHARMA_GAS_URL", "").strip()
    if not gas_url or not file_path.exists():
        return None
    try:
        import requests
    except Exception:
        return None

    size_mb = file_path.stat().st_size / (1024 * 1024)
    if size_mb > 38.0:
        # GAS base64 POST limit safety; still upload metadata/script/thumb and skip giant raw blob if over GAS cap
        print(f"⚠️ [Drive] {file_path.name} is {size_mb:.1f} MB (>38 MB GAS limit); upload via Actions artifact.", flush=True)
        return None

    payload = {
        "action": "upload_file",
        "subfolder": subfolder,
        "filename": file_path.name,
        "mimeType": mime_type,
        "content_b64": base64.b64encode(file_path.read_bytes()).decode("ascii"),
    }
    try:
        r = requests.post(gas_url, json=payload, timeout=120)
        if r.status_code == 200:
            data = r.json() if "json" in r.headers.get("content-type", "") else {"raw": r.text}
            return str(data.get("url") or data.get("fileUrl") or data.get("id") or "uploaded")
    except Exception as exc:
        print(f"⚠️ [Drive] Upload warning for {file_path.name}: {exc}", flush=True)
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

    # If video <= 48 MB, send full MP4 directly; otherwise send crisp thumbnail + Drive link/summary
    if video_mp4 and video_mp4.exists() and video_mp4.stat().st_size <= 48 * 1024 * 1024:
        url = f"https://api.telegram.org/bot{token}/sendVideo"
        data = dict(base_data, caption=caption[:1024], supports_streaming="true")
        try:
            with video_mp4.open("rb") as vf:
                r = requests.post(url, data=data, files={"video": (video_mp4.name, vf, "video/mp4")}, timeout=120)
            if r.status_code == 200:
                print("✅ [Telegram] Sent Mode 12 video preview to Topic 12.", flush=True)
                return True
        except Exception as exc:
            print(f"⚠️ [Telegram] Video upload fallback to photo: {exc}", flush=True)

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
    """Upload deliverables to Google Drive (`12_ละครยาว_25D`) and notify Telegram Topic 12."""
    mp4 = Path(summary["final_mp4"]) if summary.get("final_mp4") else None
    thumb = Path(summary["thumbnail_jpg"]) if summary.get("thumbnail_jpg") else None
    script_md = Path(summary["script_md"]) if summary.get("script_md") else None

    drive_links: Dict[str, Optional[str]] = {}
    if mp4 and mp4.exists():
        drive_links["video"] = upload_file_to_drive_gas(mp4, subfolder=drive_subfolder, mime_type="video/mp4")
    if thumb and thumb.exists():
        drive_links["thumbnail"] = upload_file_to_drive_gas(thumb, subfolder=drive_subfolder, mime_type="image/jpeg")
    if script_md and script_md.exists():
        drive_links["script_md"] = upload_file_to_drive_gas(script_md, subfolder=drive_subfolder, mime_type="text/markdown")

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
    elif drive_links.get("script_md"):
        lines.append(f"📝 Script on Drive ({drive_subfolder}): {drive_links['script_md']}")

    tg_ok = send_telegram_mode12_notification(
        caption="\n".join(lines),
        thumb_jpg=thumb,
        video_mp4=mp4,
    )
    return {"drive_links": drive_links, "telegram_sent": tg_ok}
