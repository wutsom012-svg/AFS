# -*- coding: utf-8 -*-
# Anime-Studio-Factory V12.2 — Unified Dharma Studio Delivery (via shared_media_core + Sheet Controls)
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from dharma_drive_sync import fetch_sheet_control_settings, resolve_drive_subfolder, upload_mp4_to_drive
from shared_media_core import resolve_telegram_route, send_telegram_message, send_telegram_video


def _infer_mode_code(meta: dict, story_mode: str) -> str:
    explicit = str(meta.get("mode_code") or os.environ.get("MODE_CODE") or "").strip()
    if explicit:
        return explicit.zfill(2) if explicit.isdigit() and len(explicit) == 1 else explicit
    profile_u = str(os.environ.get("CHANNEL_PROFILE") or "").strip().upper()
    sm_u = str(story_mode or "").strip().upper()
    if "PSYCH_COMEDY" in profile_u or "PSYCH_COMEDY" in sm_u or "TON_FREESTYLE" in sm_u:
        return "05"
    if "SHADIAN" in profile_u or "SHADIAN" in sm_u:
        return "07"
    if "DHARMA_CAST_B" in profile_u or "NEN_DHARMA_WALK" in sm_u:
        return "06"
    if sm_u:
        return "10"
    return "10"


def main() -> None:
    meta_p = REPO_ROOT / "_hf_project" / "meta.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
    story_mode = str(meta.get("story_mode") or os.environ.get("STORY_MODE") or "DHARMA_60S_PURE").strip()
    ep_code = str(meta.get("episode_code") or meta.get("episode_id") or "DHARMA_EP").strip()
    title = str(meta.get("title") or ep_code).strip()
    mode_code = _infer_mode_code(meta, story_mode)

    mp4_cand = Path(str(meta.get("final_mp4") or os.environ.get("DHARMA_MP4") or ""))
    if not mp4_cand.exists():
        skip_sfx = ("video_raw", "_SHORT.mp4", "_tgcomp.mp4", "_intro.mp4", "_outro.mp4", "_wm.mp4")
        cands = [
            p for p in sorted(REPO_ROOT.glob("*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True)
            if not any(tag in p.name for tag in skip_sfx)
        ]
        mp4_cand = cands[0] if cands else (REPO_ROOT / "dharma_hf_out.mp4")

    assert mp4_cand.exists(), f"❌ ไม่พบไฟล์ MP4 ที่เรนเดอร์เสร็จแล้ว: {mp4_cand}"
    cfg = fetch_sheet_control_settings()

    prod_bundle: dict = {}
    if mode_code:
        try:
            import production_delivery as _pd

            if _pd.is_production_suite_enabled(mode_code):
                prod_bundle = _pd.run_delivery_production_suite(
                    mp4_cand,
                    mode=mode_code,
                    episode_id=ep_code,
                    title=title,
                    aspect_ratio=str(meta.get("aspect_ratio") or os.environ.get("ASPECT_RATIO") or "9:16"),
                    srt_path=meta.get("srt_path") or None,
                    script_path=meta.get("script_path") or None,
                    already_has_bgm=True,
                    bgm_path=meta.get("bgm_path") or None,
                    raw_scene_images=meta.get("scene_images") or None,
                )
        except Exception as _pd_ex:
            if type(_pd_ex).__name__ == "QCGateBlockedError":
                raise
            print(f"⚠️ [ProdSuite] ข้ามชั่วคราว (ไม่ทำให้ส่งคลิปเดิมพัง): {str(_pd_ex)[:140]}", flush=True)
            prod_bundle = {}
    if not prod_bundle.get("enabled"):
        try:
            from shared_media_core import apply_mode_watermark

            apply_mode_watermark(mp4_cand, mp4_cand, mode_code or "10")
        except Exception as _wm_ex:
            print(f"⚠️ [Watermark] ข้ามชั่วคราว: {str(_wm_ex)[:120]}", flush=True)

    ap = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(mp4_cand)],
        capture_output=True, text=True, timeout=15,
    )
    print(f"🔎 [Verify MP4] {mp4_cand.name} ({mp4_cand.stat().st_size / 1048576:.2f} MB) | audio_stream={'OK ✅' if 'audio' in ap.stdout else 'MISSING ❌'}", flush=True)

    drive_url = ""
    sub_folder = resolve_drive_subfolder(story_mode, ep_code)
    if str(cfg.get("upload_drive_mode", "MP4_AND_IMAGES")).upper() != "OFF":
        drive_url = upload_mp4_to_drive(ep_code, mp4_cand, story_mode=story_mode)
        if prod_bundle:
            try:
                import production_delivery as _pd

                _pd.deliver_companions_to_drive(ep_code, prod_bundle, story_mode=story_mode)
            except Exception as _cd_ex:
                print(f"⚠️ [Companion Drive] ข้ามชั่วคราว: {str(_cd_ex)[:120]}", flush=True)

    bot_tok, chat_id, thread_id, route_lbl, route_matched = resolve_telegram_route(
        mode_code,
        bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        channel_label="Dharma Telegram",
    )
    is_standalone_mode = mode_code in ("05", "06", "07")
    force_tg = os.environ.get("FORCE_SEND_TELEGRAM", "").strip().lower() in ("1", "true", "yes")
    if not bool(cfg.get("send_telegram", True)) and not is_standalone_mode and not force_tg and not route_matched:
        print("⏸️ ข้ามการส่ง Telegram ตามตั้งค่าในแท็บตั้งค่าการผลิตของชีต", flush=True)
        return

    base_cap = str(meta.get("caption") or f"🎬 [{ep_code}] {title}").strip()
    if prod_bundle.get("qc_passed") is True:
        base_cap = f"{base_cap}\n✅ QC Gate: PASS"
    elif prod_bundle.get("qc_passed") is False:
        base_cap = f"{base_cap}\n⚠️ QC Gate: {len(prod_bundle.get('qc_issues') or [])} issues"
    if drive_url and drive_url not in base_cap:
        base_cap = f"{base_cap}\n☁️ Drive ({sub_folder}): {drive_url}"

    ok_tg = False
    try:
        ok_tg = send_telegram_video(
            mp4_cand,
            base_cap,
            bot_tok,
            chat_id,
            filename=f"{ep_code}.mp4",
            meta=meta,
            channel_label=route_lbl,
            message_thread_id=thread_id,
        )
    except Exception as _tg_ex:
        print(f"⚠️ ส่งคลิปเข้า {route_lbl} ล้มเหลว/หมดเวลา: {str(_tg_ex)[:140]}", flush=True)
        ok_tg = False

    if not ok_tg and bot_tok and chat_id:
        if drive_url:
            print(f"ℹ️ อัปโหลดขึ้น Drive สำเร็จแล้ว ({drive_url}) — ส่งข้อความสำรองพร้อมลิงก์ Drive เข้า Telegram แทนโดยไม่ให้ workflow ล้ม", flush=True)
        fallback_msg = base_cap + "\n\n⚠️ ส่งไฟล์วิดีโอเข้า Telegram ไม่สำเร็จ/หมดเวลา — โหลดไฟล์เต็มได้จาก Google Drive ด้านบน หรือ GitHub Actions Artifacts ครับ"
        send_telegram_message(
            fallback_msg,
            bot_tok,
            chat_id,
            message_thread_id=thread_id,
            channel_label=route_lbl,
        )

    if prod_bundle and bot_tok and chat_id:
        try:
            import production_delivery as _pd

            _pd.deliver_companions_to_telegram(
                ep_code,
                prod_bundle,
                bot_token=bot_tok,
                chat_id=chat_id,
                channel_label=route_lbl,
                title=title,
                message_thread_id=thread_id,
                mode_code=mode_code,
            )
        except Exception as _ct_ex:
            print(f"⚠️ [Companion Telegram] ข้ามชั่วคราว: {str(_ct_ex)[:120]}", flush=True)


if __name__ == "__main__":
    main()
