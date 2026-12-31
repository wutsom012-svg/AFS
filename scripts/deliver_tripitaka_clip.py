# -*- coding: utf-8 -*-
# Anime-Studio-Factory V12.2 — Deliver Tripitaka MP4 (via shared_media_core + Unified Drive Subfolder)
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from dharma_drive_sync import fetch_sheet_control_settings, resolve_drive_subfolder, upload_mp4_to_drive
from shared_media_core import resolve_telegram_route, send_telegram_message, send_telegram_video


def _update_sheet_mp4_link(ep_code: str, title: str, drive_url: str) -> None:
    gas_url = os.environ.get("DHARMA_GAS_URL", "").strip()
    if not gas_url or not drive_url:
        return
    try:
        from datetime import datetime, timedelta, timezone
        ts = datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M +07")
        summary = f"{ts} | {title}\n🎬 MP4 Drive: {drive_url}"
        requests.post(
            gas_url,
            json={"action": "mark_done", "code": ep_code, "episode_code": ep_code, "title": title, "continuity_summary": summary},
            timeout=25,
        )
        print(f"📝 อัปเดตลิงก์ MP4 Drive ลงคอลัมน์ Log ของตอน {ep_code} เรียบร้อย", flush=True)
    except Exception as ex:
        print(f"⚠️ อัปเดตลิงก์ Drive ลงชีตข้าม: {str(ex)[:80]}", flush=True)


def main() -> None:
    meta_p = REPO_ROOT / "_hf_project" / "meta.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
    ep_code = str(meta.get("episode_code") or meta.get("episode_id") or "TIPITAKA_EP").strip()
    title = str(meta.get("title") or ep_code).strip()
    sutta = str(meta.get("sutta_ref") or "").strip()
    principle = str(meta.get("dharma_principle") or "").strip()

    mp4_cand = Path(str(meta.get("final_mp4") or ""))
    if not mp4_cand.exists():
        skip_sfx = ("_SHORT.mp4", "_tgcomp.mp4", "_intro.mp4", "_outro.mp4", "_wm.mp4")
        cands = [
            p for p in sorted(REPO_ROOT.glob("*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True)
            if not p.name.endswith(skip_sfx)
        ]
        mp4_cand = cands[0] if cands else (REPO_ROOT / "dharma_hf_out.mp4")

    assert mp4_cand.exists(), f"ไม่พบไฟล์ MP4 ที่เรนเดอร์แล้ว: {mp4_cand}"
    cfg = fetch_sheet_control_settings()

    pipeline_mode = str(
        meta.get("pipeline_mode")
        or os.environ.get("PIPELINE_MODE")
        or os.environ.get("INPUT_MODE")
        or ""
    ).strip().upper()
    run_id = str(meta.get("run_id") or os.environ.get("GITHUB_RUN_ID") or "").strip()
    draft_run_id = str(meta.get("draft_run_id") or os.environ.get("DRAFT_RUN_ID") or "").strip()
    audio_source = str(meta.get("audio_source") or os.environ.get("AUDIO_SOURCE") or "").strip()
    is_draft = pipeline_mode == "DRAFT"
    is_final = pipeline_mode == "FINAL"

    story_mode = str(meta.get("story_mode") or "TRIPITAKA_SERIES").strip()
    mode_code = str(meta.get("mode_code") or "").strip()
    if not mode_code:
        sm_up = story_mode.upper()
        if "HISTORY" in sm_up:
            mode_code = "03"
        elif "AUDIOBOOK" in sm_up or "BOOK_FILE" in sm_up or "DUAL_MOM" in sm_up:
            mode_code = "01"
        elif "ENGLISH" in sm_up or "EN_AB" in sm_up or "ENAB" in sm_up:
            mode_code = "04"
        else:
            mode_code = "02"

    def _trim_final_srt_pad_tail_for_longform(srt_raw: str, video_p: Path, mc: str) -> None:
        """Trim trailing TTS pad_tail (<= 1.8s) off the final SRT cue for Mode 02/03 only (01/04 untouched)."""
        if mc not in ("02", "03") or not srt_raw or not video_p.is_file():
            return
        sp = Path(srt_raw)
        if not sp.is_file():
            return
        try:
            import qc_gate as _qg

            raw_txt = sp.read_text(encoding="utf-8")
            cues = _qg.parse_srt_cues(raw_txt)
            if not cues:
                return
            vid_dur = _qg.probe_video_duration(video_p) if hasattr(_qg, "probe_video_duration") else None
            speech_end = _qg.detect_actual_speech_end_sec(
                video_p,
                intro_duration=0.0,
                outro_duration=0.0,
                total_duration=vid_dur,
            )
            if speech_end is None or speech_end <= 0.0:
                return
            last_idx, last_st, last_en, _ = cues[-1]
            diff = last_en - float(speech_end)
            if 0.15 < diff <= 1.80:
                new_en = round(max(last_st + 0.20, float(speech_end)), 3)

                def _fmt_ts(sec: float) -> str:
                    ms = max(0, int(round(sec * 1000.0)))
                    hh, rem = divmod(ms, 3600000)
                    mm, rem = divmod(rem, 60000)
                    ss, mmm = divmod(rem, 1000)
                    return f"{hh:02d}:{mm:02d}:{ss:02d},{mmm:03d}"

                lines_out: list[str] = []
                for idx_c, st_c, en_c, txt_c in cues:
                    eff_en = new_en if idx_c == last_idx else en_c
                    lines_out.append(f"{idx_c}\n{_fmt_ts(st_c)} --> {_fmt_ts(eff_en)}\n{txt_c}\n")
                sp.write_text("\n".join(lines_out), encoding="utf-8")
                print(
                    f"🔧 [Mode {mc} SRT Sync] Trimmed final cue #{last_idx} pad_tail: {last_en:.3f}s -> {new_en:.3f}s (speech_end={speech_end:.3f}s)",
                    flush=True,
                )
        except Exception as _st_ex:
            print(f"⚠️ [Mode {mc} SRT Sync] skip: {str(_st_ex)[:100]}", flush=True)

    prod_bundle: dict = {}
    if not is_draft:
        _trim_final_srt_pad_tail_for_longform(str(meta.get("srt_path") or ""), mp4_cand, mode_code)
        try:
            import production_delivery as _pd

            prod_bundle = _pd.run_delivery_production_suite(
                mp4_cand,
                mode=mode_code,
                episode_id=ep_code,
                title=title,
                aspect_ratio=str(meta.get("aspect_ratio") or ("16:9" if int(meta.get("width") or 1280) >= int(meta.get("height") or 720) else "9:16")),
                srt_path=meta.get("srt_path") or None,
                script_path=meta.get("script_path") or None,
                reference=sutta,
                already_has_bgm=True,
                bgm_path=meta.get("bgm_path") or None,
                skip_branding=bool(meta.get("has_branding_intro")),
                raw_scene_images=meta.get("scene_images") or None,
                has_burned_subtitles=True,
                clean_video_path=meta.get("clean_video_path") or None,
            )
        except Exception as _pd_ex:
            if type(_pd_ex).__name__ == "QCGateBlockedError":
                raise
            print(f"⚠️ [ProdSuite] ข้ามชั่วคราว (ไม่ทำให้ส่งคลิปเดิมพัง): {str(_pd_ex)[:140]}", flush=True)
            prod_bundle = {}
        if not prod_bundle.get("enabled"):
            try:
                from shared_media_core import apply_mode_watermark

                apply_mode_watermark(mp4_cand, mp4_cand, mode_code)
            except Exception as _wm_ex:
                print(f"⚠️ [Watermark] ข้ามชั่วคราว: {str(_wm_ex)[:120]}", flush=True)

    drive_url = ""
    drive_ep_code = f"{ep_code}_DRAFT_{run_id}" if (is_draft and run_id) else (f"{ep_code}_DRAFT" if is_draft else ep_code)
    sub_folder = resolve_drive_subfolder(story_mode, drive_ep_code)
    if str(cfg.get("upload_drive_mode", "MP4_AND_IMAGES")).upper() != "OFF":
        drive_url = upload_mp4_to_drive(drive_ep_code, mp4_cand, story_mode=story_mode)
        if drive_url and not is_draft:
            _update_sheet_mp4_link(ep_code, title, drive_url)
        if prod_bundle and not is_draft:
            try:
                import production_delivery as _pd

                _pd.deliver_companions_to_drive(drive_ep_code, prod_bundle, story_mode=story_mode)
            except Exception as _cd_ex:
                print(f"⚠️ [Companion Drive] ข้ามชั่วคราว: {str(_cd_ex)[:120]}", flush=True)

    # === [V12.4_TG_TARGET_ROUTE START] ===
    tg_target = (os.environ.get("TG_TARGET") or os.environ.get("INPUT_TG_TARGET") or "TRIPITAKA").strip().upper()
    tg_yt_tok = os.environ.get("TG_YOUTUBE_BOT_TOKEN", "").strip()
    tg_yt_chat = os.environ.get("TG_YOUTUBE_CHAT_ID", "").strip()
    tg_trip_tok = os.environ.get("TG_TRIPITAKA_BOT_TOKEN", "").strip()
    tg_trip_chat = os.environ.get("TG_TRIPITAKA_CHAT_ID", "").strip()
    rt_tok, rt_chat, thread_id, rt_lbl, route_matched = resolve_telegram_route(
        mode_code,
        bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        channel_label=f"Mode {mode_code} Telegram",
    )
    if route_matched and rt_tok and rt_chat:
        bot_tok, chat_id, channel_lbl = rt_tok, rt_chat, rt_lbl
    elif tg_target == "YOUTUBE" and tg_yt_tok and tg_yt_chat:
        bot_tok, chat_id, thread_id = tg_yt_tok, tg_yt_chat, None
        channel_lbl = "ช่องซีรีส์ยาวลงยูทูป (TG_YOUTUBE)"
    elif tg_trip_tok and tg_trip_chat:
        bot_tok, chat_id, thread_id = tg_trip_tok, tg_trip_chat, None
        channel_lbl = "ช่องพระไตรปิฎกแยก (TG_TRIPITAKA)"
    else:
        bot_tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        thread_id = None
        channel_lbl = "ช่องหลัก (Fallback)"

    has_dedicated = (
        route_matched
        or (tg_target == "YOUTUBE" and bool(tg_yt_tok and tg_yt_chat))
        or bool(tg_trip_tok and tg_trip_chat)
    )
    is_standalone_mode = mode_code in ("01", "02", "03", "04")
    if not bool(cfg.get("send_telegram", True)) and not has_dedicated and not is_standalone_mode:
        print("⏸️ ข้ามการส่ง Telegram (ถูกตั้งค่าปิดไว้ในชีต)", flush=True)
        return
    # === [V12.4_TG_TARGET_ROUTE END] ===

    head_prefix = "📝 [DRAFT PREVIEW] " if is_draft else ("🎬 [FINAL] " if is_final else "")
    lines = [f"{head_prefix}📖 {title}", f"🪷 หลักธรรม: {principle[:200]}", f"📚 อ้างอิง: {sutta[:240]}"]
    if prod_bundle.get("qc_passed") is True:
        lines.append("✅ QC Gate: PASS")
    elif prod_bundle.get("qc_passed") is False:
        lines.append(f"⚠️ QC Gate: {len(prod_bundle.get('qc_issues') or [])} issues")
    if is_draft and run_id:
        lines.append(f"🆔 Draft Run ID: {run_id}")
        lines.append("▶️ นำเลข Run ID นี้ไปใส่ช่อง draft_run_id ในโหมด FINAL ได้เลย")
    elif is_final:
        if draft_run_id:
            lines.append(f"🖼️ ภาพ QC จาก Draft Run ID: {draft_run_id}")
        if audio_source:
            lines.append(f"🎙️ Audio Source: {audio_source}")
    if drive_url:
        lines.append(f"☁️ Drive ({sub_folder}): {drive_url}")
    lines.append(str(meta.get("hashtags") or "#พระไตรปิฎก #สารคดีธรรมะ #SuttaCentral"))
    cap = "\n".join(lines)[:1000]

    tg_filename = f"{ep_code}_DRAFT_{run_id}.mp4" if (is_draft and run_id) else (f"{ep_code}_DRAFT.mp4" if is_draft else f"{ep_code}.mp4")
    ok_tg = False
    try:
        ok_tg = send_telegram_video(
            mp4_cand,
            cap,
            bot_tok,
            chat_id,
            filename=tg_filename,
            meta=meta,
            channel_label=channel_lbl,
            message_thread_id=thread_id,
        )
    except Exception as _tg_ex:
        print(f"⚠️ ส่งคลิปเข้า Telegram ({channel_lbl}) ล้มเหลว/หมดเวลา: {str(_tg_ex)[:140]}", flush=True)
        ok_tg = False

    if not ok_tg and bot_tok and chat_id:
        if drive_url:
            print(f"ℹ️ อัปโหลดขึ้น Drive สำเร็จแล้ว ({drive_url}) — ส่งข้อความสำรองพร้อมลิงก์ Drive เข้า Telegram แทนโดยไม่ให้ workflow ล้ม", flush=True)
        fallback_msg = cap + "\n\n⚠️ ส่งไฟล์วิดีโอเข้า Telegram ไม่สำเร็จ/หมดเวลา (หรือไฟล์ใหญ่เกิน 50 MB) — โหลดไฟล์เต็มได้จาก Google Drive ด้านบน หรือ GitHub Actions Artifacts ครับ"
        send_telegram_message(
            fallback_msg,
            bot_tok,
            chat_id,
            message_thread_id=thread_id,
            channel_label=channel_lbl,
        )

    if prod_bundle and not is_draft and bot_tok and chat_id:
        try:
            import production_delivery as _pd

            _pd.deliver_companions_to_telegram(
                ep_code,
                prod_bundle,
                bot_token=bot_tok,
                chat_id=chat_id,
                channel_label=channel_lbl,
                title=title,
                message_thread_id=thread_id,
                mode_code=mode_code,
            )
        except Exception as _ct_ex:
            print(f"⚠️ [Companion Telegram] ข้ามชั่วคราว: {str(_ct_ex)[:120]}", flush=True)


if __name__ == "__main__":
    main()
