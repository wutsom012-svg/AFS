import json
import os
import re
import subprocess
import time
from pathlib import Path

import requests

EP_NUMBER = str(os.getenv("EP_NUMBER", "") or "").strip()
ASPECT_RATIO = str(os.getenv("ASPECT_RATIO", "9:16") or "9:16").strip()
VOICE_TONE = str(os.getenv("VOICE_TONE", "") or "").strip()
TELEGRAM_TARGET = str(os.getenv("TELEGRAM_TARGET", "AUTO") or "AUTO").strip()
CUSTOM_CAPTION = str(os.getenv("CUSTOM_CAPTION", "") or "").strip()
VIDEO_FILE_HINT = str(os.getenv("VIDEO_FILE", "") or "").strip()

ANIME_BOT_TOKEN = str(os.getenv("ANIME_BOT_TOKEN", "") or "").strip()
ANIME_CHAT_ID = str(os.getenv("ANIME_CHAT_ID", "") or "").strip()
YOUTUBE_BOT_TOKEN = str(os.getenv("YOUTUBE_BOT_TOKEN", "") or "").strip()
YOUTUBE_CHAT_ID = str(os.getenv("YOUTUBE_CHAT_ID", "") or "").strip()
PHYSICS_BOT_TOKEN = str(os.getenv("PHYSICS_BOT_TOKEN", "") or "").strip()
PHYSICS_CHAT_ID = str(os.getenv("PHYSICS_CHAT_ID", "") or "").strip()

DHARMA_KEYWORDS = (
    "พระพุทธ", "พระสูตร", "พระไตรปิฎก", "ธรรมะ", "พระสงฆ์",
    "พระราหุล", "อชาตศัตรู", "กุศล", "อกุศล", "มิจฉา", "สามัญผล",
    "นิพพาน", "สมาธิ", "ปัญญา", "สติ", "ศีล", "กรรม", "โอวาทปาติโมกข์",
    "มาฆบูชา", "วิสาขบูชา", "อาสาฬหบูชา", "จาตุรงคสันนิบาต", "ชาดก", "อัมพลัฏฐิกา",
)


def find_latest_mp4():
    if VIDEO_FILE_HINT:
        p = Path(VIDEO_FILE_HINT)
        if p.exists() and p.stat().st_size > 20_000:
            return p
    now = time.time()
    cands = []
    for p in Path(".").rglob("*.mp4"):
        if any(part in p.parts for part in (".git", "node_modules", "_v292_tmp", "_phys_tmp", "_delivery_out", "_segment_cache", "_patch_out", "_patch_cache")):
            continue
        if p.name.endswith(("_tgcomp.mp4", "_v292mix.mp4", "_SHORT.mp4", "_intro.mp4", "_outro.mp4", "_wm.mp4")):
            continue
        try:
            st = p.stat()
            if st.st_size > 40_000 and (now - st.st_mtime) < 3600:
                cands.append((st.st_mtime, p))
        except Exception:
            pass
    if not cands:
        return None
    cands.sort(key=lambda x: x[0], reverse=True)
    return cands[0][1]


def ffprobe_duration(p: Path) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
            capture_output=True, text=True, timeout=20,
        )
        return max(1.0, float(r.stdout.strip()))
    except Exception:
        return 60.0



def _extract_video_rotation(stream: dict) -> int:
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


def ffprobe_video_meta(p: Path):
    w, h, dur = 0, 0, 0
    try:
        r = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,duration:stream_tags=rotate:stream_side_data=rotation:format=duration",
                "-of", "json", str(p),
            ],
            capture_output=True, text=True, timeout=20,
        )
        if r.returncode == 0 and r.stdout.strip():
            info = json.loads(r.stdout)
            streams = info.get("streams") or []
            sdur = None
            if streams:
                st0 = streams[0]
                w = int(st0.get("width") or 0)
                h = int(st0.get("height") or 0)
                if w > 0 and h > 0:
                    rot = _extract_video_rotation(st0)
                    if abs(rot) % 180 == 90:
                        w, h = h, w
                sdur = st0.get("duration")
            fdur = (info.get("format") or {}).get("duration")
            raw_dur = fdur if fdur is not None else sdur
            if raw_dur is not None:
                dur = max(1, int(round(float(raw_dur))))
    except Exception:
        pass
    if dur <= 0:
        dur = int(round(ffprobe_duration(p)))
    return w, h, dur


def make_tg_thumbnail(mp4_path: Path, w: int, h: int):
    thumb_path = mp4_path.with_name(mp4_path.stem + "_tgthumb.jpg")
    scale_expr = "scale=-2:320,setsar=1" if h >= w else "scale=320:-2,setsar=1"
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", "1.0", "-i", str(mp4_path), "-vframes", "1", "-vf", scale_expr, "-q:v", "4", str(thumb_path)],
            capture_output=True, text=True, timeout=25,
        )
        if r.returncode == 0 and thumb_path.exists() and 1000 < thumb_path.stat().st_size <= 195_000:
            return thumb_path
    except Exception:
        pass
    return None


def compress_if_over_limit(mp4_path: Path, max_mb: float = 46.0) -> Path:
    try:
        import sys as _sys

        _sc_dir = str(Path(__file__).resolve().parent)
        if _sc_dir not in _sys.path:
            _sys.path.insert(0, _sc_dir)
        import shared_media_core as _smc

        return _smc.ensure_deliverable_mp4_size(
            mp4_path,
            max_mb=max_mb,
            allow_720p_fallback=True,
            out_path=mp4_path.with_name(mp4_path.stem + "_tgcomp.mp4"),
        )
    except Exception:
        size_mb = mp4_path.stat().st_size / (1024 * 1024)
        if size_mb <= max_mb:
            return mp4_path
        dur = ffprobe_duration(mp4_path)
        aud_kbps = 96 if dur > 600 else 128
        video_kbps = max(120, int((max_mb * 0.90 * 8192.0) / dur) - aud_kbps)
        comp_path = mp4_path.with_name(mp4_path.stem + "_tgcomp.mp4")
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(mp4_path),
            "-c:v", "libx264", "-preset", "medium",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1", "-pix_fmt", "yuv420p",
            "-b:v", f"{video_kbps}k", "-maxrate", f"{int(video_kbps * 1.12)}k", "-bufsize", f"{video_kbps * 2}k",
            "-c:a", "aac", "-b:a", f"{aud_kbps}k",
            "-movflags", "+faststart",
            str(comp_path),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if r.returncode == 0 and comp_path.exists() and comp_path.stat().st_size > 40_000:
            return comp_path
        return mp4_path


def detect_is_dharma() -> bool:
    ep_up = EP_NUMBER.upper()
    if ep_up.startswith("CLIP"):
        return True
    plan_file = Path("v292_audio_plan.json")
    text_blob = EP_NUMBER + "\n"
    if plan_file.exists():
        try:
            plan = json.loads(plan_file.read_text(encoding="utf-8"))
            if str(plan.get("theme", "")).upper() == "DHARMA_GOLD":
                return True
            text_blob += str(plan.get("sample_text", "")) + "\n"
        except Exception:
            pass
    now = time.time()
    for hp in Path(".").rglob("*.html"):
        if any(part in hp.parts for part in (".git", "node_modules", "_v292_tmp", "_phys_tmp")):
            continue
        try:
            if (now - hp.stat().st_mtime) < 3600:
                text_blob += hp.read_text(encoding="utf-8", errors="ignore")[:6000]
        except Exception:
            pass
    hits = sum(1 for kw in DHARMA_KEYWORDS if kw in text_blob)
    return hits >= 2


def _infer_mode_code(mp4_path: Path | None = None, bundle: dict | None = None) -> str:
    explicit = str(os.getenv("MODE_CODE", "") or "").strip()
    if explicit:
        return explicit.zfill(2) if explicit.isdigit() and len(explicit) == 1 else explicit
    if isinstance(bundle, dict) and str(bundle.get("mode") or "").strip():
        bm = str(bundle.get("mode")).strip()
        return bm.zfill(2) if bm.isdigit() and len(bm) == 1 else bm
    tgt = str(os.getenv("TELEGRAM_TARGET", TELEGRAM_TARGET) or "").strip().upper()
    ep_u = str(os.getenv("EP_NUMBER", EP_NUMBER) or "").strip().upper()
    fn_u = (mp4_path.name.upper() if mp4_path is not None else "") + " " + str(os.getenv("VIDEO_FILE", VIDEO_FILE_HINT) or "").upper()
    if tgt.startswith("PHYSICS") or "PHYSICS" in ep_u or "PHYSICS" in fn_u or "ARCADE" in fn_u:
        return "08"
    if ep_u.startswith("MV11") or "MV11" in fn_u or "THAI_MV" in fn_u:
        return "11"
    if tgt.startswith("YOUTUBE_DHARMA"):
        return "02"
    if tgt.startswith("ANIME") or ep_u.startswith("EP") or "ANIME" in fn_u:
        return "09"
    return "02" if detect_is_dharma() else "09"


def resolve_destination_route(mp4_path: Path | None = None, bundle: dict | None = None):
    """Resolve ``(bot_token, chat_id, group_label, message_thread_id)`` honoring ``TELEGRAM_ROUTES_JSON`` first."""
    import sys as _sys

    _sc_dir = str(Path(__file__).resolve().parent)
    if _sc_dir not in _sys.path:
        _sys.path.insert(0, _sc_dir)
    import shared_media_core as _smc

    mode_code = _infer_mode_code(mp4_path=mp4_path, bundle=bundle)
    base_tok = (
        str(os.getenv("TELEGRAM_BOT_TOKEN", "") or "").strip()
        or str(os.getenv("ANIME_BOT_TOKEN", "") or "").strip()
        or ANIME_BOT_TOKEN
    )
    base_chat = (
        str(os.getenv("TELEGRAM_CHAT_ID", "") or "").strip()
        or str(os.getenv("ANIME_CHAT_ID", "") or "").strip()
        or ANIME_CHAT_ID
    )
    r_tok, r_chat, r_thread, r_lbl, matched = _smc.resolve_telegram_route(
        mode_code,
        bot_token=base_tok,
        chat_id=base_chat,
        channel_label=f"Mode {mode_code}",
    )
    if matched and r_tok and r_chat:
        return r_tok, r_chat, r_lbl, r_thread

    bot_token, chat_id, group_label = resolve_destination()
    return bot_token, chat_id, group_label, None


def resolve_destination():
    tgt = str(os.getenv("TELEGRAM_TARGET", TELEGRAM_TARGET) or "AUTO").strip().upper()
    if tgt.startswith("PHYSICS"):
        route = "PHYSICS"
    elif tgt.startswith("YOUTUBE_DHARMA"):
        route = "YOUTUBE_DHARMA"
    elif tgt.startswith("ANIME"):
        route = "ANIME"
    else:
        route = "YOUTUBE_DHARMA" if detect_is_dharma() else "ANIME"

    phys_tok = str(os.getenv("PHYSICS_BOT_TOKEN", PHYSICS_BOT_TOKEN) or "").strip()
    phys_chat = str(os.getenv("PHYSICS_CHAT_ID", PHYSICS_CHAT_ID) or "").strip()
    yt_tok = str(os.getenv("YOUTUBE_BOT_TOKEN", YOUTUBE_BOT_TOKEN) or "").strip()
    yt_chat = str(os.getenv("YOUTUBE_CHAT_ID", YOUTUBE_CHAT_ID) or "").strip()
    an_tok = str(os.getenv("ANIME_BOT_TOKEN", ANIME_BOT_TOKEN) or os.getenv("TELEGRAM_BOT_TOKEN", "") or "").strip()
    an_chat = str(os.getenv("ANIME_CHAT_ID", ANIME_CHAT_ID) or os.getenv("TELEGRAM_CHAT_ID", "") or "").strip()

    if route == "PHYSICS":
        if phys_tok and phys_chat:
            return phys_tok, phys_chat, "เกมฟิสิกส์ (Physics Series)"
        print("⚠️ ยังไม่ได้ใส่ Secret TG_PHYSICS_BOT_TOKEN หรือ TG_PHYSICS_CHAT_ID -> ส่งสำรองเข้ากลุ่ม Animerender แทน", flush=True)

    if route == "YOUTUBE_DHARMA":
        if yt_tok and yt_chat:
            return yt_tok, yt_chat, "ซีรีย์ยาวลงยูทูป (พระพุทธเจ้า/ธรรมะ)"
        print("⚠️ ยังไม่ได้ใส่ Secret TG_YOUTUBE_BOT_TOKEN หรือ TG_YOUTUBE_CHAT_ID -> ส่งสำรองเข้ากลุ่ม Animerender แทน", flush=True)

    assert an_tok and an_chat, "❌ ไม่พบ Telegram Bot Token หรือ Chat ID สำหรับส่งวิดีโอ"
    return an_tok, an_chat, "Animerender (อนิเมะ/นิยาย)"


def main():
    mp4_path = find_latest_mp4()
    assert mp4_path is not None, "❌ ไม่พบไฟล์ MP4 ล่าสุดสำหรับส่งเข้า Telegram"

    bundle = None
    try:
        import sys as _pd_sys

        _sc_dir = str(Path(__file__).resolve().parent)
        if _sc_dir not in _pd_sys.path:
            _pd_sys.path.insert(0, _sc_dir)
        import production_delivery as _pd

        bundle = _pd.load_delivery_bundle()
    except Exception:
        bundle = None

    send_path = compress_if_over_limit(mp4_path)
    bot_token, chat_id, group_label, message_thread_id = resolve_destination_route(mp4_path=mp4_path, bundle=bundle)

    if CUSTOM_CAPTION:
        caption = CUSTOM_CAPTION
    else:
        short_tone = VOICE_TONE.split("(")[0].strip() if VOICE_TONE else "DEFAULT"
        ep_show = EP_NUMBER or mp4_path.stem
        caption = f"🎬 เรนเดอร์ {ep_show} ({ASPECT_RATIO} | {short_tone}) เสร็จแล้ว!\n📂 กลุ่ม: {group_label}"

    if "drive.google.com" not in caption and os.environ.get("DHARMA_GAS_URL", "").strip():
        try:
            import dharma_drive_sync as _dds

            _mc_drv = _infer_mode_code(mp4_path=mp4_path, bundle=bundle)
            _ep_drv = EP_NUMBER or mp4_path.stem
            _drv_url = _dds.upload_mp4_to_drive(_ep_drv, mp4_path, story_mode=_mc_drv)
            if _drv_url:
                caption = f"{caption}\n☁️ Drive MP4: {_drv_url}"[:1000]
        except Exception as _du_ex:
            print(f"ℹ️ [Drive Sync] skip optional Drive link in send_to_telegram: {str(_du_ex)[:90]}", flush=True)

    tg_host = ".".join(["api", "telegram", "org"])
    url = "https" + "://" + tg_host + f"/bot{bot_token}/sendVideo"
    print(f"📤 กำลังส่ง {send_path.name} ({send_path.stat().st_size / (1024*1024):.1f} MB) -> {group_label}...", flush=True)

    vw, vh, vdur = ffprobe_video_meta(send_path)
    if vw <= 0 or vh <= 0:
        vw, vh = (1920, 1080) if "16:9" in ASPECT_RATIO else (1080, 1920)
        print(f"⚠️ คำเตือน: ffprobe อ่านขนาดวิดีโอไม่ได้ -> ใช้ค่าตาม ASPECT_RATIO ({vw}x{vh})", flush=True)
    vdur = max(1, int(vdur))
    thumb_path = make_tg_thumbnail(send_path, vw, vh)
    print(f"📐 Video meta: {vw}x{vh} | {vdur}s | supports_streaming=true | thumb={'OK' if thumb_path else 'none'}", flush=True)
    retry_backoffs = (5, 15)
    max_attempts = 1 + len(retry_backoffs)
    resp = None
    post_data = {
        "chat_id": chat_id,
        "caption": caption,
        "supports_streaming": "true",
        "width": str(vw),
        "height": str(vh),
        "duration": str(vdur),
    }
    if message_thread_id is not None:
        post_data["message_thread_id"] = str(int(message_thread_id))
    try:
        for attempt in range(1, max_attempts + 1):
            try:
                with open(send_path, "rb") as vf:
                    files_dict = {"video": (mp4_path.name, vf, "video/mp4")}
                    tf_handle = None
                    try:
                        if thumb_path and thumb_path.exists():
                            tf_handle = open(thumb_path, "rb")
                            files_dict["thumbnail"] = (thumb_path.name, tf_handle, "image/jpeg")
                        resp = requests.post(
                            url,
                            data=post_data,
                            files=files_dict,
                            timeout=(25, 90),
                        )
                    finally:
                        if tf_handle:
                            tf_handle.close()
                break
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, TimeoutError, OSError) as ex:
                safe_err = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(ex)[:160])
                print(f"⚠️ sendVideo timeout/connection (รอบ {attempt}/{max_attempts}): {safe_err}", flush=True)
                if attempt < max_attempts:
                    wait_s = retry_backoffs[attempt - 1]
                    print(f"⏳ รอ {wait_s} วิ แล้วลองส่ง Telegram ใหม่...", flush=True)
                    time.sleep(wait_s)
                    continue
                raise
        if resp is not None and resp.status_code == 200 and resp.json().get("ok"):
            tg_body = resp.json()
            tg_video = ((tg_body.get("result") or {}).get("video") or {}) if isinstance(tg_body, dict) else {}
            tw = tg_video.get("width")
            th = tg_video.get("height")
            td = tg_video.get("duration")
            confirm_str = f" (TG confirmed: {tw}x{th}, {td}s)" if (tw and th) else ""
            print(f"✅ ส่งวิดีโอเข้ากลุ่ม [{group_label}] สำเร็จ!{confirm_str}", flush=True)
        else:
            st_code = resp.status_code if resp is not None else 0
            raw_txt = resp.text[:300] if resp is not None else "no response"
            safe_txt = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", raw_txt)
            raise RuntimeError(f"Telegram API error (HTTP {st_code}): {safe_txt}")
    finally:
        if thumb_path and thumb_path.exists():
            thumb_path.unlink(missing_ok=True)
        if send_path != mp4_path:
            send_path.unlink(missing_ok=True)

    try:
        if bundle:
            import production_delivery as _pd

            _pd.deliver_companions_to_telegram(
                EP_NUMBER or mp4_path.stem,
                bundle,
                bot_token=bot_token,
                chat_id=chat_id,
                channel_label=group_label,
                title=str(bundle.get("title") or EP_NUMBER or mp4_path.stem),
                message_thread_id=message_thread_id,
            )
    except Exception as _ce:
        print(f"⚠️ [Companion Telegram] ข้ามชั่วคราว: {str(_ce)[:100]}", flush=True)


if __name__ == "__main__":
    main()
