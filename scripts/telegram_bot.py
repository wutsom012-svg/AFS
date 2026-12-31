import os
import sys
import json
import subprocess
from pathlib import Path
import requests

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

def get_video_meta(video_path: str):
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,duration:stream_tags=rotate:stream_side_data=rotation:format=duration",
            "-of", "json",
            video_path,
        ]
        out = subprocess.check_output(cmd, text=True)
        info = json.loads(out)
        stream = (info.get("streams") or [{}])[0]
        w = int(stream.get("width") or 0)
        h = int(stream.get("height") or 0)
        if w > 0 and h > 0:
            rot = 0
            tags = stream.get("tags") or {}
            if isinstance(tags, dict) and tags.get("rotate") is not None:
                try:
                    rot = int(round(float(tags["rotate"])))
                except (ValueError, TypeError):
                    rot = 0
            else:
                for sd in stream.get("side_data_list") or []:
                    if isinstance(sd, dict) and sd.get("rotation") is not None:
                        try:
                            rot = int(round(float(sd["rotation"])))
                            break
                        except (ValueError, TypeError):
                            pass
            if abs(rot) % 180 == 90:
                w, h = h, w
        raw_dur = (info.get("format") or {}).get("duration") or stream.get("duration") or 0
        dur = max(1, int(round(float(raw_dur)))) if float(raw_dur or 0) > 0 else 1
        return w, h, dur
    except Exception:
        return 0, 0, 1

def send_video(video_path: str, caption: str):
    tok = os.getenv("TELEGRAM_BOT_TOKEN", TOKEN).strip()
    cid = os.getenv("TELEGRAM_CHAT_ID", CHAT_ID).strip()
    if not tok or not cid:
        print("⚠️ Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
        return
    import shared_media_core as smc

    w, h, dur = get_video_meta(video_path)
    meta = {"total_duration": dur}
    if w > 0 and h > 0:
        meta["width"] = w
        meta["height"] = h
    ok = smc.send_telegram_video(
        Path(video_path),
        caption,
        tok,
        cid,
        meta=meta,
        channel_label="TelegramBot",
    )
    if not ok:
        raise RuntimeError(f"Telegram sendVideo failed for {video_path}")
    print("✅ Sent video to Telegram!", flush=True)

def send_message(text: str):
    tok = os.getenv("TELEGRAM_BOT_TOKEN", TOKEN).strip()
    cid = os.getenv("TELEGRAM_CHAT_ID", CHAT_ID).strip()
    if not tok or not cid:
        return
    url = f"https://api.telegram.org/bot{tok}/sendMessage"
    requests.post(url, data={"chat_id": cid, "text": text[:4000]}, timeout=30)

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "text"
    if mode == "video":
        send_video(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    else:
        send_message(" ".join(sys.argv[2:]))
