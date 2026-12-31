#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Preflight system health check for secrets (SET/MISSING only) and repository resources.

Reports in readable Thai separated into ready items vs missing optional add-ons,
and optionally sends the summary to Telegram when bot credentials are configured.
Never prints, returns, or forwards any secret value, prefix, suffix, or length.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

try:
    import requests
except Exception:  # pragma: no cover - optional in minimal offline envs
    requests = None  # type: ignore[assignment]

try:
    from PIL import ImageFont
except Exception:  # pragma: no cover - optional in minimal offline envs
    ImageFont = None  # type: ignore[assignment]

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

CORE_SECRETS: Tuple[str, ...] = (
    "GEMINI_API_KEYS",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "DHARMA_GAS_URL",
)
OPTIONAL_SECRETS: Tuple[str, ...] = (
    "GEMINI_IMAGE_PAID_KEY",
    "PIXABAY_API_KEY",
    "FREESOUND_API_KEY",
    "ELEVENLABS_API_KEY",
    "YOUTUBE_CLIENT_ID",
)
ALL_CHECKED_SECRETS: Tuple[str, ...] = CORE_SECRETS + OPTIONAL_SECRETS

COVER_MODES: Tuple[str, ...] = ("01", "02", "03", "09", "92")
ALLOWED_AUDIO_EXTS = frozenset({".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"})
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg"})


def _redact_bot_token(text: str) -> str:
    return re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(text or ""))


def _load_json_dict(path: Path) -> Tuple[bool, bool, Dict[str, Any]]:
    """Return ``(exists, valid_json, data_dict)`` without raising."""
    if not path.is_file():
        return False, False, {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return True, True, raw
        return True, False, {}
    except (OSError, ValueError):
        return True, False, {}


def resolve_paid_image_api_key(env: Optional[Mapping[str, str]] = None) -> str:
    """Resolve paid image key: GEMINI_IMAGE_PAID_KEY primary, PAID_IMAGE_API_KEY fallback."""
    source = os.environ if env is None else env
    return (
        str(source.get("GEMINI_IMAGE_PAID_KEY") or "").strip()
        or str(source.get("PAID_IMAGE_API_KEY") or "").strip()
    )


def check_secrets(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Check presence of core and optional secrets strictly as SET or MISSING."""
    source = os.environ if env is None else env
    core: Dict[str, str] = {}
    optional: Dict[str, str] = {}
    secrets: Dict[str, str] = {}

    for key in CORE_SECRETS:
        status = "SET" if str(source.get(key) or "").strip() else "MISSING"
        core[key] = status
        secrets[key] = status

    for key in OPTIONAL_SECRETS:
        if key == "GEMINI_IMAGE_PAID_KEY":
            status = "SET" if resolve_paid_image_api_key(source) else "MISSING"
        else:
            status = "SET" if str(source.get(key) or "").strip() else "MISSING"
        optional[key] = status
        secrets[key] = status

    missing_core = [k for k in CORE_SECRETS if core[k] == "MISSING"]
    missing_optional = [k for k in OPTIONAL_SECRETS if optional[k] == "MISSING"]
    return {
        "secrets": secrets,
        "core": core,
        "optional": optional,
        "core_ready": len(missing_core) == 0,
        "missing_core": missing_core,
        "missing_optional": missing_optional,
    }


def check_thai_fonts(repo_root: Union[str, Path] = REPO_ROOT) -> Dict[str, Any]:
    """Verify Thai font availability for both Pillow and FFmpeg/fontconfig."""
    root = Path(repo_root)
    pillow_font = ""
    pillow_ok = False
    try:
        import auto_thumbnail_engine

        fp = auto_thumbnail_engine.find_thai_font(repo_root=root)
        if fp is not None and fp.is_file():
            pillow_font = str(fp)
            if ImageFont is not None:
                try:
                    ImageFont.truetype(str(fp), 24)
                    pillow_ok = True
                except Exception:
                    pillow_ok = False
            else:
                pillow_ok = True
    except Exception:
        pillow_ok = False

    ffmpeg_fonts: List[str] = []
    ffmpeg_ok = False
    try:
        res = subprocess.run(
            ["fc-list", ":lang=th", "file"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0:
            lines = sorted({ln.strip().rstrip(":") for ln in (res.stdout or "").splitlines() if ln.strip()})
            ffmpeg_fonts = lines
            ffmpeg_ok = len(ffmpeg_fonts) > 0
    except Exception:
        ffmpeg_ok = False

    return {
        "pillow_font": pillow_font,
        "pillow_ok": pillow_ok,
        "ffmpeg_fonts_count": len(ffmpeg_fonts),
        "ffmpeg_ok": ffmpeg_ok,
        "ok": pillow_ok and ffmpeg_ok,
    }


def check_bgm_pool(
    repo_root: Union[str, Path] = REPO_ROOT,
    *,
    min_bytes: int = 4096,
) -> Dict[str, Any]:
    """Count real audio BGM tracks in ``assets/bgm/`` (Zero-Drone compliant)."""
    bgm_root = Path(repo_root) / "assets" / "bgm"
    exists = bgm_root.is_dir()
    by_category: Dict[str, int] = {}
    total = 0

    if exists:
        for p in sorted(bgm_root.rglob("*")):
            try:
                if not p.is_file() or p.suffix.lower() not in ALLOWED_AUDIO_EXTS:
                    continue
                if p.stat().st_size < int(min_bytes):
                    continue
            except OSError:
                continue
            rel = p.relative_to(bgm_root)
            cat = rel.parts[0] if len(rel.parts) > 1 else "root"
            by_category[cat] = by_category.get(cat, 0) + 1
            total += 1

    return {
        "path": str(bgm_root),
        "exists": exists,
        "total": total,
        "by_category": by_category,
        "zero_drone_ready": total > 0,
    }


def check_covers(repo_root: Union[str, Path] = REPO_ROOT) -> Dict[str, Any]:
    """Inspect ``assets/covers/{01,02,03,09,92}/`` for custom covers, default cover, and logo."""
    covers_root = Path(repo_root) / "assets" / "covers"
    modes: Dict[str, Dict[str, Any]] = {}
    total_covers = 0
    logos_present: List[str] = []
    logos_missing: List[str] = []

    for mode in COVER_MODES:
        mode_dir = covers_root / mode
        dir_exists = mode_dir.is_dir()
        has_logo = False
        has_default = False
        cover_files: List[str] = []

        if dir_exists:
            for p in sorted(mode_dir.iterdir()):
                try:
                    if not p.is_file() or p.stat().st_size <= 0:
                        continue
                except OSError:
                    continue
                low = p.name.lower()
                if low == "logo.png":
                    has_logo = True
                elif p.stem.lower() == "default_cover" and p.suffix.lower() in IMAGE_EXTS:
                    has_default = True
                elif p.suffix.lower() in IMAGE_EXTS:
                    cover_files.append(p.name)

        modes[mode] = {
            "dir_exists": dir_exists,
            "has_logo": has_logo,
            "has_default_cover": has_default,
            "cover_count": len(cover_files),
            "cover_files": cover_files,
        }
        total_covers += len(cover_files)
        if has_logo:
            logos_present.append(mode)
        else:
            logos_missing.append(mode)

    return {
        "modes": modes,
        "total_covers": total_covers,
        "logos_present": logos_present,
        "logos_missing": logos_missing,
    }


def check_pronunciation_dict(repo_root: Union[str, Path] = REPO_ROOT) -> Dict[str, Any]:
    """Validate ``config/thai_pronunciation.json`` and count valid pronunciation mappings."""
    dict_path = Path(repo_root) / "config" / "thai_pronunciation.json"
    exists, valid_json, data = _load_json_dict(dict_path)
    entry_count = 0
    if valid_json:
        for k, v in data.items():
            if isinstance(k, str) and isinstance(v, str):
                term = k.strip()
                if term and not term.startswith("_"):
                    entry_count += 1
    return {
        "path": str(dict_path),
        "exists": exists,
        "valid_json": valid_json,
        "entry_count": entry_count,
    }


def check_episode_counters(repo_root: Union[str, Path] = REPO_ROOT) -> Dict[str, Any]:
    """Read current episode cursor/counter JSON files under ``episodes/`` gracefully."""
    ep_dir = Path(repo_root) / "episodes"

    ex01, ok01, d01 = _load_json_dict(ep_dir / "tripitaka_book_cursor.json")
    books01 = d01.get("books") if isinstance(d01.get("books"), dict) else {}
    c01 = {
        "exists": ex01,
        "valid_json": ok01,
        "active_book": str(d01.get("active_book") or ""),
        "books_count": len(books01),
    }

    ex02, ok02, d02 = _load_json_dict(ep_dir / "tipitaka_84000_cursor.json")
    c02 = {
        "exists": ex02,
        "valid_json": ok02,
        "episode_no": d02.get("episode_no", 1) if ok02 else None,
        "next_uid": str(d02.get("next_uid") or ""),
        "last_episode_id": str(d02.get("last_episode_id") or ""),
    }

    ex03, ok03, d03 = _load_json_dict(ep_dir / "history_topics_cursor.json")
    topics03 = d03.get("topics") if isinstance(d03.get("topics"), list) else []
    c03 = {
        "exists": ex03,
        "valid_json": ok03,
        "episode_no": d03.get("episode_no", 1) if ok03 else None,
        "index": d03.get("index", 0) if ok03 else None,
        "total_topics": len(topics03),
        "last_episode_id": str(d03.get("last_episode_id") or ""),
    }

    ex04, ok04, d04 = _load_json_dict(ep_dir / "english_dialogue_cursor.json")
    topics04 = d04.get("topics") if isinstance(d04.get("topics"), list) else []
    c04 = {
        "exists": ex04,
        "valid_json": ok04,
        "episode_no": d04.get("episode_no", 1) if ok04 else None,
        "index": d04.get("index", 0) if ok04 else None,
        "total_topics": len(topics04),
        "last_episode_id": str(d04.get("last_episode_id") or ""),
    }

    ex92, ok92, d92 = _load_json_dict(ep_dir / "compilation_history.json")
    compiled92 = d92.get("compiled") if isinstance(d92.get("compiled"), dict) else {}
    c92 = {
        "exists": ex92,
        "valid_json": ok92,
        "compiled_count": len(compiled92),
    }

    return {"01": c01, "02": c02, "03": c03, "04": c04, "92": c92}


def run_health_check(
    repo_root: Union[str, Path] = REPO_ROOT,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Run all preflight health checks and return a structured secret-safe report dict."""
    root = Path(repo_root)
    return {
        "repo_root": str(root),
        "secrets": check_secrets(env),
        "thai_fonts": check_thai_fonts(root),
        "bgm_pool": check_bgm_pool(root),
        "covers": check_covers(root),
        "pronunciation_dict": check_pronunciation_dict(root),
        "episode_counters": check_episode_counters(root),
    }


def format_health_report_th(report: Dict[str, Any]) -> str:
    """Format the health check report in readable Thai (ready vs optional missing)."""
    sec = report.get("secrets") or {}
    core = sec.get("core") or {}
    optional = sec.get("optional") or {}
    fonts = report.get("thai_fonts") or {}
    bgm = report.get("bgm_pool") or {}
    covers = report.get("covers") or {}
    pdict = report.get("pronunciation_dict") or {}
    counters = report.get("episode_counters") or {}

    ready_lines: List[str] = []
    missing_core_lines: List[str] = []
    missing_opt_lines: List[str] = []

    for k in CORE_SECRETS:
        st = "SET" if core.get(k) == "SET" else "MISSING"
        if st == "SET":
            ready_lines.append(f"- คีย์หลัก {k}: SET")
        else:
            missing_core_lines.append(f"- คีย์หลัก {k}: MISSING")

    for k in OPTIONAL_SECRETS:
        st = "SET" if optional.get(k) == "SET" else "MISSING"
        if st == "SET":
            ready_lines.append(f"- ตัวเสริม {k}: SET")
        else:
            missing_opt_lines.append(f"- ตัวเสริม {k}: MISSING")

    pillow_name = Path(fonts["pillow_font"]).name if fonts.get("pillow_font") else "ไม่พบ"
    if fonts.get("pillow_ok"):
        ready_lines.append(f"- ฟอนต์ไทย Pillow: พร้อม ({pillow_name})")
    else:
        missing_opt_lines.append(f"- ฟอนต์ไทย Pillow: ไม่พบ ({pillow_name})")

    ff_cnt = int(fonts.get("ffmpeg_fonts_count") or 0)
    if fonts.get("ffmpeg_ok"):
        ready_lines.append(f"- ฟอนต์ไทย FFmpeg/fontconfig: พร้อม ({ff_cnt} ไฟล์)")
    else:
        missing_opt_lines.append("- ฟอนต์ไทย FFmpeg/fontconfig: ไม่พบ (แนะนำติดตั้ง fonts-thai-tlwg)")

    bgm_total = int(bgm.get("total") or 0)
    by_cat = bgm.get("by_category") or {}
    cat_txt = ", ".join(f"{cat}={cnt}" for cat, cnt in sorted(by_cat.items())) if by_cat else "ไม่มีไฟล์"
    if bgm_total > 0:
        ready_lines.append(f"- คลัง BGM (assets/bgm/): {bgm_total} ไฟล์ ({cat_txt})")
    else:
        missing_opt_lines.append("- คลัง BGM (assets/bgm/): 0 ไฟล์ (Zero-Drone: ระบบจะปรับ -14 LUFS เสียงพูดล้วน)")

    if pdict.get("valid_json") and int(pdict.get("entry_count") or 0) > 0:
        ready_lines.append(f"- พจนานุกรมอ่านไทย: {pdict['entry_count']} คำ")
    else:
        missing_opt_lines.append("- พจนานุกรมอ่านไทย (config/thai_pronunciation.json): ไม่พบหรือไฟล์เสีย")

    lines: List[str] = [
        "🩺 รายงานตรวจสุขภาพระบบ & เช็กคีย์ (Preflight)",
        "",
        "✅ พร้อมใช้ (Ready)",
    ]
    lines.extend(ready_lines or ["- ยังไม่มีรายการที่พร้อมใช้"])

    lines.extend(["", "🔐 สถานะคีย์ Secrets (SET / MISSING)"])
    for k in CORE_SECRETS:
        st = "SET" if core.get(k) == "SET" else "MISSING"
        lines.append(f"- [หลัก] {k}: {st}")
    for k in OPTIONAL_SECRETS:
        st = "SET" if optional.get(k) == "SET" else "MISSING"
        lines.append(f"- [เสริม] {k}: {st}")

    lines.extend(["", "📦 ทรัพยากรใน Repo & ตัวนับตอนปัจจุบัน"])
    lines.append(f"- ฟอนต์ไทย Pillow: {'OK' if fonts.get('pillow_ok') else 'MISSING'} ({pillow_name})")
    lines.append(f"- ฟอนต์ไทย FFmpeg: {'OK' if fonts.get('ffmpeg_ok') else 'MISSING'} ({ff_cnt} ไฟล์)")
    lines.append(f"- BGM ใน assets/bgm/: {bgm_total} ไฟล์ ({cat_txt})")

    cover_modes = covers.get("modes") or {}
    lines.append(f"- ปกและโลโก้ (assets/covers/): ปกเฉพาะตอนรวม {int(covers.get('total_covers') or 0)} ไฟล์")
    for m in COVER_MODES:
        info = cover_modes.get(m) or {}
        logo_lbl = "logo=OK" if info.get("has_logo") else "logo=-"
        def_lbl = "default=OK" if info.get("has_default_cover") else "default=-"
        lines.append(f"  - โหมด {m}: ปก {int(info.get('cover_count') or 0)} ไฟล์ | {def_lbl} | {logo_lbl}")

    dict_state = f"{pdict.get('entry_count', 0)} คำ" if pdict.get("valid_json") else "ไม่พบ/JSON ไม่ถูกต้อง"
    lines.append(f"- config/thai_pronunciation.json: {dict_state}")

    c01 = counters.get("01") or {}
    c02 = counters.get("02") or {}
    c03 = counters.get("03") or {}
    c04 = counters.get("04") or {}
    c92 = counters.get("92") or {}
    lines.append("- ตัวนับตอนปัจจุบัน:")
    lines.append(
        f"  - 01 หนังสือเสียง: active={c01.get('active_book') or '-'} (books={c01.get('books_count', 0)})"
    )
    lines.append(
        f"  - 02 พระไตรปิฎก: EP {c02.get('episode_no') if c02.get('episode_no') is not None else '-'} | next={c02.get('next_uid') or '-'} | last={c02.get('last_episode_id') or '-'}"
    )
    lines.append(
        f"  - 03 ประวัติศาสตร์: EP {c03.get('episode_no') if c03.get('episode_no') is not None else '-'} | idx={c03.get('index', '-')}/{c03.get('total_topics', 0)} | last={c03.get('last_episode_id') or '-'}"
    )
    lines.append(
        f"  - 04 อังกฤษ A/B: EP {c04.get('episode_no') if c04.get('episode_no') is not None else '-'} | idx={c04.get('index', '-')}/{c04.get('total_topics', 0)} | last={c04.get('last_episode_id') or '-'}"
    )
    lines.append(f"  - 92 รวมคลิปยาว: compiled={c92.get('compiled_count', 0)} คลิป")

    if missing_core_lines:
        lines.extend(["", "⚠️ คีย์หลักที่ยังไม่ได้ใส่"])
        lines.extend(missing_core_lines)

    lines.extend(["", "🧩 ตัวเสริมที่ยังไม่ได้ใส่ (Optional / Missing)"])
    if missing_opt_lines:
        lines.extend(missing_opt_lines)
    else:
        lines.append("- ครบทุกตัวเสริมแล้ว")

    text = "\n".join(lines)
    text = re.sub(r"[?？]{2,}", "?", text)
    text = re.sub(r"[!！]{2,}", "!", text)
    return text


def send_health_report_telegram(
    report_text: str,
    *,
    bot_token: str = "",
    chat_id: str = "",
    timeout: int = 20,
    mode_code: str = "96",
) -> bool:
    """Send preflight report to Telegram when token and chat ID are configured."""
    tok = str(bot_token or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    cid = str(chat_id or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    thread_id = None
    try:
        import shared_media_core as _smc

        tok, cid, thread_id, _lbl, _matched = _smc.resolve_telegram_route(
            mode_code or os.environ.get("MODE_CODE") or "96",
            bot_token=tok,
            chat_id=cid,
            channel_label="HealthCheck",
        )
    except Exception:
        thread_id = None
    if not tok or not cid:
        print("ℹ️ [HealthCheck] ข้ามการส่ง Telegram (ยังไม่ได้ตั้งค่า TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)", flush=True)
        return False
    if requests is None:
        print("⚠️ [HealthCheck] ข้ามการส่ง Telegram (ไม่พบไลบรารี requests)", flush=True)
        return False

    url = f"https://api.telegram.org/bot{tok}/sendMessage"
    payload = {"chat_id": cid, "text": str(report_text or "")[:4000]}
    if thread_id is not None:
        payload["message_thread_id"] = str(thread_id)
    try:
        resp = requests.post(
            url,
            data=payload,
            timeout=timeout,
        )
        ok = resp.status_code == 200
        if not ok:
            print(
                f"⚠️ [HealthCheck] Telegram HTTP {resp.status_code}: {_redact_bot_token(resp.text[:160])}",
                flush=True,
            )
        return ok
    except Exception as ex:
        print(f"⚠️ [HealthCheck] ส่ง Telegram ไม่สำเร็จ: {_redact_bot_token(str(ex))[:140]}", flush=True)
        return False


def check_gas_endpoints(
    env: Optional[Mapping[str, str]] = None,
    *,
    timeout: int = 25,
) -> Dict[str, Any]:
    """Probe DHARMA_GAS_URL V7.6 actions (ping, list_visual_bank_images, list_videos) without leaking URL."""
    source = os.environ if env is None else env
    gas_url = str(source.get("DHARMA_GAS_URL") or "").strip()
    if not gas_url:
        return {"skipped": True, "reason": "missing_gas_url", "ok": False, "actions": {}}
    if requests is None:
        return {"skipped": True, "reason": "missing_requests", "ok": False, "actions": {}}

    actions: Dict[str, Dict[str, Any]] = {}
    # 1) GET ?action=ping (or get_settings fallback)
    try:
        sep = "&" if "?" in gas_url else "?"
        r_ping = requests.get(f"{gas_url}{sep}action=ping", timeout=timeout)
        j_ping = r_ping.json() if r_ping.status_code == 200 else {}
        ok_ping = bool(r_ping.status_code == 200 and isinstance(j_ping, dict) and j_ping.get("ok"))
        actions["ping"] = {"ok": ok_ping, "http": r_ping.status_code, "version": str(j_ping.get("version") or "")}
    except Exception as ex:
        actions["ping"] = {"ok": False, "http": 0, "error": type(ex).__name__}

    # 2) POST list_visual_bank_images
    try:
        r_vb = requests.post(gas_url, json={"action": "list_visual_bank_images", "mode": ""}, timeout=timeout)
        j_vb = r_vb.json() if r_vb.status_code == 200 else {}
        ok_vb = bool(r_vb.status_code == 200 and isinstance(j_vb, dict) and j_vb.get("ok"))
        actions["list_visual_bank_images"] = {
            "ok": ok_vb,
            "http": r_vb.status_code,
            "count": len(j_vb.get("files") or []) if isinstance(j_vb, dict) else 0,
        }
    except Exception as ex:
        actions["list_visual_bank_images"] = {"ok": False, "http": 0, "error": type(ex).__name__}

    # 3) POST list_videos
    try:
        r_lv = requests.post(gas_url, json={"action": "list_videos", "subfolder": ""}, timeout=timeout)
        j_lv = r_lv.json() if r_lv.status_code == 200 else {}
        ok_lv = bool(r_lv.status_code == 200 and isinstance(j_lv, dict) and j_lv.get("ok"))
        actions["list_videos"] = {
            "ok": ok_lv,
            "http": r_lv.status_code,
            "count": len(j_lv.get("files") or []) if isinstance(j_lv, dict) else 0,
        }
    except Exception as ex:
        actions["list_videos"] = {"ok": False, "http": 0, "error": type(ex).__name__}

    all_ok = all(bool(v.get("ok")) for v in actions.values())
    return {"skipped": False, "ok": all_ok, "actions": actions}


def check_cf_pool_summary(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Count configured Cloudflare accounts without leaking any account ID or token."""
    source = os.environ if env is None else env
    raw_pool = str(source.get("CF_ACCOUNTS") or "").strip()
    ids = set()
    if raw_pool:
        for item in re.split(r"[\n,;]+", raw_pool):
            item = item.strip()
            if ":" in item:
                aid, tok = item.split(":", 1)
                if aid.strip() and tok.strip():
                    ids.add(aid.strip())
    s_id = str(source.get("CF_ACCOUNT_ID") or "").strip()
    s_tk = str(source.get("CF_API_TOKEN") or "").strip()
    if s_id and s_tk:
        ids.add(s_id)
    return {
        "accounts_count": len(ids),
        "nvidia_nim_set": bool(str(source.get("NVIDIA_API_KEY") or "").strip()),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Preflight health check for AFS secrets and repository resources.")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="Path to repository root.")
    parser.add_argument("--json", action="store_true", help="Print JSON output instead of Thai summary.")
    parser.add_argument("--no-telegram", action="store_true", help="Skip Telegram notification.")
    parser.add_argument("--strict", action="store_true", help="Exit 1 if any core secret is MISSING.")
    parser.add_argument("--probe-gas", action="store_true", help="Probe DHARMA_GAS_URL V7.6 endpoints (ping, list_visual_bank_images, list_videos).")
    args = parser.parse_args(argv)

    report = run_health_check(repo_root=args.repo_root)
    report["cf_pool"] = check_cf_pool_summary()
    if args.probe_gas:
        report["gas_probe"] = check_gas_endpoints()
    text_report = format_health_report_th(report)
    extra_lines: List[str] = []
    cf_info = report.get("cf_pool") or {}
    extra_lines.append(
        f"- Cloudflare FLUX Pool: {int(cf_info.get('accounts_count') or 0)} บัญชี | NVIDIA_API_KEY={'SET' if cf_info.get('nvidia_nim_set') else 'MISSING'}"
    )
    if args.probe_gas:
        gp = report.get("gas_probe") or {}
        if gp.get("skipped"):
            extra_lines.append(f"- GAS V7.6 Probe: SKIPPED ({gp.get('reason')})")
        else:
            acts = gp.get("actions") or {}
            parts = [f"{k}={'OK' if (v or {}).get('ok') else 'FAIL'}" for k, v in acts.items()]
            extra_lines.append(f"- GAS V7.6 Probe: {'ALL OK' if gp.get('ok') else 'PARTIAL/FAIL'} ({', '.join(parts)})")
            try:
                import dharma_drive_sync as _dds

                bg_files = _dds.list_visual_bank_images(mode="02_backgrounds")
                bg_names = ", ".join(str(f.get("name") or "") for f in bg_files[:8])
                extra_lines.append(
                    f"- AFS_Visual_Bank/02_backgrounds: {len(bg_files)} ภาพ"
                    + (f" ({bg_names})" if bg_names else "")
                )
            except Exception:
                pass
    if extra_lines:
        text_report = text_report + "\n\n🌐 สถานะ Endpoint & Image Pool\n" + "\n".join(extra_lines)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    else:
        print(text_report, flush=True)

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as sf:
                sf.write("```text\n" + text_report + "\n```\n")
        except OSError:
            pass

    if not args.no_telegram:
        send_health_report_telegram(text_report)

    if args.strict and not report["secrets"]["core_ready"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
