#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Safe YouTube Data API v3 draft uploader (private/unlisted only, disabled by default).

Features:
  - OAuth2 refresh token flow via ``YOUTUBE_CLIENT_ID``, ``YOUTUBE_CLIENT_SECRET``,
    and ``YOUTUBE_REFRESH_TOKEN_<MODE>``.
  - Reads title, description, and tags from ``<episode>_meta.json`` (created by ``auto_seo_pack.py``).
  - Enforces ``privacyStatus`` lock: defaults to ``"private"``, allows ``"unlisted"``,
    and rejects ``"public"`` or unknown values.
  - Uploads companion ``<episode>_thumb.jpg`` (or ``.png``/``.jpeg``) as custom thumbnail.
  - Supports ``--dry-run`` (zero network calls) and graceful skip when secrets are missing
    or ``ENABLE_AUTO_UPLOAD`` is not enabled.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

try:
    import requests
except Exception:  # pragma: no cover - optional fallback
    requests = None  # type: ignore[assignment]

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import segment_cache  # noqa: E402

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
YT_VIDEO_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YT_THUMBNAIL_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"

ALLOWED_PRIVACY_STATUSES = frozenset({"private", "unlisted"})
DEFAULT_PRIVACY_STATUS = "private"

MAX_TITLE_LEN = 100
MAX_DESCRIPTION_LEN = 5000
MAX_TAGS_TOTAL_CHARS = 500

MODE_CATEGORY_ID: Dict[str, str] = {
    "01": "27",
    "02": "27",
    "03": "27",
    "04": "27",
    "05": "27",
    "06": "27",
    "07": "1",
    "08": "24",
    "09": "1",
    "10": "27",
    "11": "10",
    "92": "27",
}

_TRUE_TOKENS = frozenset({"1", "true", "yes", "on"})
_THUMB_EXTS = (".jpg", ".jpeg", ".png")


def _redact_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    msg = str(text or "")
    for sec in secrets:
        val = str(sec or "").strip()
        if len(val) >= 4:
            msg = msg.replace(val, "***")
    return msg


def _clean_text(text: Any) -> str:
    s = str(text or "").strip()
    s = re.sub(r"[?？]{2,}", "?", s)
    s = re.sub(r"[!！]{2,}", "!", s)
    return s


def validate_privacy_status(privacy_status: str) -> str:
    """Enforce safe privacy lock: strictly ``private`` or ``unlisted`` only."""
    norm = str(privacy_status or "").strip().lower()
    if norm not in ALLOWED_PRIVACY_STATUSES:
        raise ValueError(
            f"Unsupported privacyStatus {privacy_status!r} — only 'private' or 'unlisted' allowed"
        )
    return norm


def resolve_youtube_credentials(
    mode: str,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Resolve OAuth2 credentials from env vars without printing or leaking values."""
    source = os.environ if env is None else env
    mc = segment_cache.normalize_mode_code(mode)
    refresh_env = f"YOUTUBE_REFRESH_TOKEN_{mc}" if mc else "YOUTUBE_REFRESH_TOKEN"

    client_id = str(source.get("YOUTUBE_CLIENT_ID") or "").strip()
    client_secret = str(source.get("YOUTUBE_CLIENT_SECRET") or "").strip()
    refresh_token = str(source.get(refresh_env) or "").strip()

    missing: List[str] = []
    if not client_id:
        missing.append("YOUTUBE_CLIENT_ID")
    if not client_secret:
        missing.append("YOUTUBE_CLIENT_SECRET")
    if not refresh_token:
        missing.append(refresh_env)

    return {
        "ready": len(missing) == 0,
        "mode": mc,
        "refresh_token_env": refresh_env,
        "missing_env": missing,
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
    }


def _normalize_tags(raw_tags: Any, raw_hashtags: Any = None, max_total_chars: int = MAX_TAGS_TOTAL_CHARS) -> List[str]:
    candidates: List[str] = []
    for source in (raw_tags, raw_hashtags):
        if isinstance(source, list):
            candidates.extend(str(x or "") for x in source)
        elif isinstance(source, str) and source.strip():
            candidates.extend(re.split(r"[,;\s]+", source.strip()))

    tags: List[str] = []
    seen = set()
    used_chars = 0
    for item in candidates:
        tag = _clean_text(item).lstrip("#").strip(" ,.;")
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        add_len = len(tag) + (1 if tags else 0)
        if used_chars + add_len > max_total_chars:
            break
        seen.add(key)
        tags.append(tag)
        used_chars += add_len
    return tags


def load_youtube_metadata(
    meta_path: Union[str, Path],
    *,
    title_index: int = 0,
    mode: str = "",
    fallback_title: str = "",
) -> Dict[str, Any]:
    """Load YouTube title, description, tags, and category from ``<episode>_meta.json``."""
    mp = Path(meta_path)
    if not mp.is_file():
        raise FileNotFoundError(f"Metadata JSON not found: {mp}")
    raw = json.loads(mp.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Metadata JSON must be an object: {mp}")

    yt = raw.get("youtube") if isinstance(raw.get("youtube"), dict) else {}
    titles_raw = yt.get("titles") if isinstance(yt.get("titles"), list) else []
    titles = [_clean_text(t) for t in titles_raw if _clean_text(t)]

    if titles:
        idx = max(0, min(len(titles) - 1, int(title_index)))
        chosen_title = titles[idx]
    else:
        chosen_title = _clean_text(raw.get("title") or fallback_title or raw.get("episode") or mp.stem)
    chosen_title = chosen_title[:MAX_TITLE_LEN].strip()

    description = _clean_text(yt.get("description") or "")
    if not description:
        parts: List[str] = []
        intro = _clean_text(yt.get("description_intro") or "")
        if intro:
            parts.append(intro)
        ts_list = yt.get("timestamps") if isinstance(yt.get("timestamps"), list) else []
        ts_clean = [_clean_text(t) for t in ts_list if _clean_text(t)]
        if ts_clean:
            parts.append("Timestamps:\n" + "\n".join(ts_clean))
        ref = _clean_text(yt.get("reference") or "")
        if ref:
            parts.append(f"แหล่งอ้างอิง:\n{ref}")
        hts = yt.get("hashtags") if isinstance(yt.get("hashtags"), list) else []
        ht_line = " ".join(_clean_text(h) for h in hts if _clean_text(h))
        if ht_line:
            parts.append(ht_line)
        description = "\n\n".join(parts)
    description = description[:MAX_DESCRIPTION_LEN].strip()

    tags = _normalize_tags(yt.get("tags"), yt.get("hashtags"))
    eff_mode = segment_cache.normalize_mode_code(mode or str(raw.get("mode") or ""))
    category_id = MODE_CATEGORY_ID.get(eff_mode, "27")

    return {
        "title": chosen_title,
        "description": description,
        "tags": tags,
        "category_id": category_id,
        "mode": eff_mode,
        "episode": str(raw.get("episode") or "").strip(),
    }


def find_companion_thumbnail(
    meta_path: Optional[Union[str, Path]],
    video_path: Union[str, Path],
    explicit_thumb: Optional[Union[str, Path]] = None,
) -> Optional[Path]:
    """Locate ``<episode>_thumb.jpg/.jpeg/.png`` next to metadata or video."""
    if explicit_thumb is not None and str(explicit_thumb).strip():
        tp = Path(explicit_thumb)
        if tp.is_file() and tp.stat().st_size > 0:
            return tp

    candidates: List[Path] = []
    if meta_path is not None and str(meta_path).strip():
        mp = Path(meta_path)
        stem = mp.name[:-len("_meta.json")] if mp.name.endswith("_meta.json") else mp.stem
        for ext in _THUMB_EXTS:
            candidates.append(mp.parent / f"{stem}_thumb{ext}")

    vp = Path(video_path)
    for ext in _THUMB_EXTS:
        candidates.append(vp.parent / f"{vp.stem}_thumb{ext}")

    for cand in candidates:
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
    return None


def build_upload_payload(
    metadata: Dict[str, Any],
    *,
    privacy_status: str = DEFAULT_PRIVACY_STATUS,
) -> Dict[str, Any]:
    """Build canonical YouTube Data API v3 upload metadata body."""
    locked_privacy = validate_privacy_status(privacy_status)
    title = _clean_text(metadata.get("title") or "")[:MAX_TITLE_LEN].strip()
    if not title:
        raise ValueError("YouTube video title must not be empty")
    description = _clean_text(metadata.get("description") or "")[:MAX_DESCRIPTION_LEN].strip()
    tags = _normalize_tags(metadata.get("tags") or [])
    category_id = str(metadata.get("category_id") or "27").strip() or "27"

    return {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": locked_privacy,
            "selfDeclaredMadeForKids": False,
        },
    }


def refresh_access_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
    *,
    timeout: int = 30,
) -> str:
    """Exchange OAuth2 refresh token for a short-lived Google access token."""
    if requests is None:
        raise RuntimeError("requests library is required for YouTube OAuth2")
    resp = requests.post(
        OAUTH_TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=timeout,
    )
    if resp.status_code != 200:
        safe = _redact_secrets(resp.text[:240], (client_id, client_secret, refresh_token))
        raise RuntimeError(f"OAuth2 token refresh failed (HTTP {resp.status_code}): {safe}")
    data = resp.json()
    token = str(data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("OAuth2 token refresh succeeded but access_token is missing")
    return token


def upload_video_resumable(
    access_token: str,
    video_path: Path,
    payload: Dict[str, Any],
    *,
    timeout_init: int = 30,
    timeout_upload: int = 600,
) -> str:
    """Upload MP4 video using YouTube Data API v3 resumable upload protocol."""
    if requests is None:
        raise RuntimeError("requests library is required for YouTube upload")
    vp = Path(video_path)
    file_size = vp.stat().st_size
    init_headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Length": str(file_size),
        "X-Upload-Content-Type": "video/mp4",
    }
    init_resp = requests.post(
        YT_VIDEO_UPLOAD_URL,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers=init_headers,
        json=payload,
        timeout=timeout_init,
    )
    if init_resp.status_code not in (200, 201):
        safe = _redact_secrets(init_resp.text[:240], (access_token,))
        raise RuntimeError(f"YouTube resumable init failed (HTTP {init_resp.status_code}): {safe}")

    upload_url = str(init_resp.headers.get("Location") or init_resp.headers.get("location") or "").strip()
    if not upload_url:
        raise RuntimeError("YouTube resumable init response missing Location header")

    with open(vp, "rb") as vf:
        put_resp = requests.put(
            upload_url,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(file_size),
            },
            data=vf,
            timeout=timeout_upload,
        )
    if put_resp.status_code not in (200, 201):
        safe = _redact_secrets(put_resp.text[:240], (access_token,))
        raise RuntimeError(f"YouTube video upload failed (HTTP {put_resp.status_code}): {safe}")

    body = put_resp.json()
    video_id = str(body.get("id") or "").strip()
    if not video_id:
        raise RuntimeError("YouTube upload completed but response missing video id")
    return video_id


def upload_custom_thumbnail(
    access_token: str,
    video_id: str,
    thumb_path: Path,
    *,
    timeout: int = 60,
) -> bool:
    """Upload custom thumbnail image for an uploaded YouTube video."""
    if requests is None:
        raise RuntimeError("requests library is required for thumbnail upload")
    tp = Path(thumb_path)
    if not tp.is_file() or tp.stat().st_size <= 0:
        return False
    mime = "image/png" if tp.suffix.lower() == ".png" else "image/jpeg"
    resp = requests.post(
        YT_THUMBNAIL_UPLOAD_URL,
        params={"videoId": video_id, "uploadType": "media"},
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": mime,
        },
        data=tp.read_bytes(),
        timeout=timeout,
    )
    if resp.status_code != 200:
        safe = _redact_secrets(resp.text[:240], (access_token,))
        raise RuntimeError(f"YouTube thumbnail upload failed (HTTP {resp.status_code}): {safe}")
    return True


def upload_draft_video(
    video_path: Union[str, Path],
    meta_path: Union[str, Path],
    *,
    mode: str,
    thumbnail_path: Optional[Union[str, Path]] = None,
    privacy_status: str = DEFAULT_PRIVACY_STATUS,
    title_index: int = 0,
    dry_run: bool = False,
    respect_enable_flag: bool = False,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Validate, prepare, and optionally upload a draft video + custom thumbnail to YouTube."""
    locked_privacy = validate_privacy_status(privacy_status)
    env_map = os.environ if env is None else env
    mc = segment_cache.normalize_mode_code(mode)

    vp = Path(video_path)
    mp = Path(meta_path)
    metadata = load_youtube_metadata(mp, title_index=title_index, mode=mc, fallback_title=vp.stem)
    thumb_p = find_companion_thumbnail(mp, vp, explicit_thumb=thumbnail_path)
    payload = build_upload_payload(metadata, privacy_status=locked_privacy)
    creds = resolve_youtube_credentials(mc, env=env_map)

    base_result: Dict[str, Any] = {
        "mode": mc,
        "privacy_status": locked_privacy,
        "secrets_ready": bool(creds["ready"]),
        "missing_env": list(creds["missing_env"]),
        "video_path": str(vp),
        "meta_path": str(mp),
        "thumbnail_path": str(thumb_p) if thumb_p is not None else "",
        "payload": payload,
        "video_id": "",
        "video_url": "",
        "thumbnail_uploaded": False,
        "thumbnail_error": "",
    }

    if dry_run:
        return {
            **base_result,
            "status": "dry_run",
            "reason": "",
            "uploaded": False,
            "dry_run": True,
        }

    if respect_enable_flag:
        enabled_raw = str(env_map.get("ENABLE_AUTO_UPLOAD") or "").strip().lower()
        if enabled_raw not in _TRUE_TOKENS:
            print("ℹ️ [YouTubeDraft] ENABLE_AUTO_UPLOAD ปิดอยู่ -> ข้ามการอัปโหลดจริง (graceful skip)", flush=True)
            return {
                **base_result,
                "status": "skipped",
                "reason": "auto_upload_disabled",
                "uploaded": False,
                "dry_run": False,
            }

    if not creds["ready"]:
        missing_txt = ", ".join(creds["missing_env"])
        print(f"ℹ️ [YouTubeDraft] ยังไม่ได้ตั้งค่า Secrets ({missing_txt}) -> ข้ามการอัปโหลด (graceful skip)", flush=True)
        return {
            **base_result,
            "status": "skipped",
            "reason": "missing_youtube_secrets",
            "uploaded": False,
            "dry_run": False,
        }

    if not vp.is_file() or vp.stat().st_size <= 0:
        raise FileNotFoundError(f"Video file missing or empty: {vp}")

    access_token = refresh_access_token(
        creds["client_id"],
        creds["client_secret"],
        creds["refresh_token"],
    )
    video_id = upload_video_resumable(access_token, vp, payload)

    thumb_uploaded = False
    thumb_error = ""
    if thumb_p is not None:
        try:
            thumb_uploaded = upload_custom_thumbnail(access_token, video_id, thumb_p)
        except Exception as ex:
            thumb_error = _redact_secrets(
                str(ex)[:180],
                (access_token, creds["client_id"], creds["client_secret"], creds["refresh_token"]),
            )
            print(f"⚠️ [YouTubeDraft] อัปโหลดปกไม่สำเร็จ (วิดีโออัปแล้ว): {thumb_error}", flush=True)

    video_url = f"https://www.youtube.com/watch?v={video_id}"
    print(f"✅ [YouTubeDraft] อัปโหลดสำเร็จ ({locked_privacy}): {video_url} | thumb={thumb_uploaded}", flush=True)
    return {
        **base_result,
        "status": "uploaded",
        "reason": "",
        "uploaded": True,
        "dry_run": False,
        "video_id": video_id,
        "video_url": video_url,
        "thumbnail_uploaded": thumb_uploaded,
        "thumbnail_error": thumb_error,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Upload episode video draft to YouTube (private/unlisted only).")
    parser.add_argument("--mode", required=True, help="Channel mode code (e.g. 01, 02, 03, 05, 07, 08, 09, 92).")
    parser.add_argument("--video", required=True, help="Path to rendered MP4 file.")
    parser.add_argument("--meta", required=True, help="Path to <episode>_meta.json from auto_seo_pack.py.")
    parser.add_argument("--thumbnail", default="", help="Optional path to custom thumbnail image.")
    parser.add_argument(
        "--privacy",
        default=DEFAULT_PRIVACY_STATUS,
        choices=sorted(ALLOWED_PRIVACY_STATUSES),
        help="YouTube privacyStatus (locked to private or unlisted; default: private).",
    )
    parser.add_argument("--title-index", type=int, default=0, help="Index into youtube.titles (0, 1, or 2).")
    parser.add_argument("--dry-run", action="store_true", help="Build payload and preview without calling YouTube API.")
    parser.add_argument("--respect-enable-flag", action="store_true", help="Skip unless ENABLE_AUTO_UPLOAD=true.")
    parser.add_argument("--json", action="store_true", help="Print JSON summary.")
    args = parser.parse_args(argv)

    res = upload_draft_video(
        args.video,
        args.meta,
        mode=args.mode,
        thumbnail_path=args.thumbnail or None,
        privacy_status=args.privacy,
        title_index=args.title_index,
        dry_run=args.dry_run,
        respect_enable_flag=args.respect_enable_flag,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
    else:
        print(
            f"🚀 [YouTubeDraft] status={res['status']} | mode={res['mode']} | "
            f"privacy={res['privacy_status']} | title={res['payload']['snippet']['title']} | "
            f"thumb={'yes' if res['thumbnail_path'] else 'none'} | "
            f"url={res['video_url'] or '-'}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
