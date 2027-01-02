#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mode 11 — Thai 2D Aesthetic Lyric MV Shorts End-to-End Renderer.

Pipeline:
  1. Audio extraction (Fail-Fast: audio_url -> youtube_url via yt-dlp + optional YT_COOKIES_B64)
  2. Auto-hook or manual slicing (30-55s), optional subtle_sped_up (+3%), 48kHz stereo AAC mastering (-15 LUFS),
     and vocal-focus temp copy (highpass=180, lowpass=3800, afftdn)
  3. Gemini 2.5 Flash Thai lyric timestamping (<= 24 chars/line) & 6-8 scene storybook director
  4. Deterministic Playwright 1080x1920 @ 30fps JPEG(q=92)-pipe directly into FFmpeg (zero temp frames on disk)
  5. H.264 1080x1920 (SAR 1:1, DAR 9:16, yuv420p, bt709) + 48kHz stereo AAC mux
  6. Post-production suite (`qc_gate.py` + `production_delivery.py` Mode 11 profile) & Drive upload (`11_MVเพลงไทย_2D`)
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
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

_SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = _SCRIPTS_DIR.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

import shared_media_core  # noqa: E402
import thai_mv_audio  # noqa: E402
import thai_mv_director  # noqa: E402

MV_ENGINE_DIR = REPO_ROOT / "engine" / "thai_mv_2d"
MV_WIDTH = 1080
MV_HEIGHT = 1920
MV_FPS = 30
MV_JPEG_QUALITY = 92


def _write_gh_env_multiline(name: str, value: str) -> None:
    gh_env = os.environ.get("GITHUB_ENV", "").strip()
    if not gh_env:
        return
    delim = f"EOF_MV_{int(time.time() * 1000)}_{os.getpid()}"
    with open(gh_env, "a", encoding="utf-8") as f:
        f.write(f"{name}<<{delim}\n{value}\n{delim}\n")


def _slugify_episode_id(song_title: str) -> str:
    raw = re.sub(r"[^A-Za-z0-9]+", "_", str(song_title or "").strip()).strip("_")[:24]
    stamp = time.strftime("%Y%m%d_%H%M", time.gmtime())
    return f"MV11_{raw}_{stamp}" if raw else f"MV11_{stamp}"


def _format_srt_ts(sec: float) -> str:
    ms_total = max(0, int(round(float(sec) * 1000)))
    h, rem = divmod(ms_total, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_lyrics_srt(lyrics: Sequence[Dict[str, Any]], srt_path: Union[str, Path]) -> Path:
    """Export validated Thai lyrics JSON to a standard UTF-8 `.srt` file."""
    sp = Path(srt_path)
    sp.parent.mkdir(parents=True, exist_ok=True)
    blocks: List[str] = []
    for idx, cue in enumerate(lyrics, start=1):
        txt = str(cue.get("text") or "").strip()
        if not txt:
            continue
        st = _format_srt_ts(float(cue.get("start", 0.0)))
        en = _format_srt_ts(float(cue.get("end", 0.0)))
        blocks.append(f"{idx}\n{st} --> {en}\n{txt}\n")
    sp.write_text("\n".join(blocks), encoding="utf-8")
    return sp


def load_mode11_watermark_payload(watermarks_dir: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """Load Mode 11 watermark config & auto-trimmed 11.png data URI from `assets/watermarks/`."""
    return shared_media_core.build_engine_watermark_payload(
        "11",
        watermarks_dir=watermarks_dir,
        include_opacity_in_png=False,
    )


def render_mv_video_frames(
    plan: Dict[str, Any],
    out_video_only_mp4: Union[str, Path],
    *,
    fps: int = MV_FPS,
    width: int = MV_WIDTH,
    height: int = MV_HEIGHT,
    jpeg_quality: int = MV_JPEG_QUALITY,
    max_frames_override: Optional[int] = None,
) -> Dict[str, Any]:
    """Render deterministic SVG/HTML MV frames via Playwright JPEG(q=92) piped directly into FFmpeg."""
    if sync_playwright is None:
        raise RuntimeError("playwright is not installed")

    html_file = MV_ENGINE_DIR / "index.html"
    if not html_file.is_file():
        raise FileNotFoundError(f"Missing Mode 11 engine HTML: {html_file}")

    dur_sec = max(1.0, float(plan.get("duration_sec") or 45.0))
    eff_fps = max(15, int(fps))
    total_frames = max(1, int(round(dur_sec * eff_fps)))
    if max_frames_override is not None and int(max_frames_override) > 0:
        total_frames = min(total_frames, int(max_frames_override))
    dt = 1.0 / float(eff_fps)

    out_mp4 = Path(out_video_only_mp4)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    ff_cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(eff_fps),
        "-i", "-",
        "-vf", f"scale={int(width)}:{int(height)}:in_range=full:out_range=tv,format=yuv420p,setsar=1,setdar=9/16",
        "-map_metadata", "-1",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-color_range", "tv", "-colorspace", "bt709",
        "-color_primaries", "bt709", "-color_trc", "bt709",
        "-maxrate", "8M", "-bufsize", "16M",
        "-pix_fmt", "yuv420p",
        str(out_mp4),
    ]

    render_plan = dict(plan)
    render_plan["fps"] = eff_fps

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(viewport={"width": int(width), "height": int(height)}, device_scale_factor=1)
        page.goto(html_file.resolve().as_uri(), wait_until="load")
        page.evaluate("() => (document.fonts && document.fonts.ready) ? document.fonts.ready.then(() => true) : true")
        boot = page.evaluate("(pl) => window.initMV(pl)", render_plan)
        if not boot or not boot.get("ok"):
            browser.close()
            raise RuntimeError(f"Mode 11 initMV failed: {boot}")
        if (render_plan.get("watermark") or {}).get("has_logo"):
            page.evaluate("() => window.waitWatermarkReady ? window.waitWatermarkReady() : false")

        proc = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)
        rendered = 0
        try:
            for fr in range(total_frames):
                page.evaluate("(d) => window.stepFrame(d)", dt)
                jpg_bytes = page.screenshot(type="jpeg", quality=int(jpeg_quality))
                assert proc.stdin is not None
                proc.stdin.write(jpg_bytes)
                rendered += 1
                if rendered % (eff_fps * 5) == 0 or rendered == total_frames:
                    print(f"🎞️ [Mode 11] Rendered {rendered}/{total_frames} frames ({rendered / eff_fps:.1f}s)...", flush=True)
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            rc = proc.wait()

        dbg = page.evaluate("() => window.getDebugState()")
        browser.close()

    if rc != 0 or not out_mp4.is_file() or out_mp4.stat().st_size <= 0:
        raise RuntimeError(f"Mode 11 FFmpeg JPEG-pipe encode failed (rc={rc})")

    return {
        "video_only_mp4": str(out_mp4),
        "frames": rendered,
        "fps": eff_fps,
        "width": int(width),
        "height": int(height),
        "debug_state": dbg,
    }


def mux_mv_video_audio(
    video_only_mp4: Union[str, Path],
    master_audio_path: Union[str, Path],
    out_mp4: Union[str, Path],
) -> Path:
    """Mux H.264 1080x1920 video with mastered 48kHz stereo AAC audio."""
    out_p = Path(out_mp4)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(video_only_mp4),
        "-i", str(master_audio_path),
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        "-shortest",
        "-movflags", "+faststart",
        str(out_p),
    ]
    subprocess.run(cmd, check=True)
    return out_p


def run_mode11_pipeline(
    *,
    youtube_url: str = "",
    audio_url: str = "",
    song_title: str = "",
    artist: str = "",
    clip_mode: str = "auto_hook",
    start_sec: float = 0.0,
    duration_sec: float = thai_mv_audio.DEFAULT_CLIP_DURATION_SEC,
    audio_style: str = "original",
    custom_lyrics: str = "",
    mood_override: str = "auto",
    output_dir: Optional[Union[str, Path]] = None,
    watermarks_dir: Optional[Union[str, Path]] = None,
    run_delivery_suite: bool = True,
    upload_drive: bool = True,
    fps: int = MV_FPS,
) -> Dict[str, Any]:
    """Run full Mode 11 pipeline with Fail-Fast audio extraction, Gemini direction, 2D render, QC & delivery."""
    work_root = Path(output_dir) if output_dir is not None else (REPO_ROOT / "_delivery_out")
    work_root.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mv11_work_") as td:
        td_p = Path(td)

        # 1) Fail-Fast audio acquisition (audio_url -> youtube_url)
        print("🎵 [Mode 11] Step 1/5: กำลังโหลดไฟล์เสียงต้นทาง...", flush=True)
        src_audio, src_meta = thai_mv_audio.acquire_source_audio(
            audio_url=audio_url,
            youtube_url=youtube_url,
            dest_dir=td_p / "src",
        )
        eff_title = str(song_title or src_meta.get("title") or "เพลงไทย").strip()
        eff_artist = str(artist or src_meta.get("artist") or "").strip()

        # 2) Slice hook/manual + optional subtle_sped_up + music mastering + vocal-focus temp copy
        print(f"🎚️ [Mode 11] Step 2/5: ตัดท่อน ({clip_mode}) + มาสเตอร์เพลง ({audio_style})...", flush=True)
        master_m4a = td_p / "master_48k.m4a"
        vocal_mp3 = td_p / "vocal_focus.mp3"
        audio_info = thai_mv_audio.slice_and_master_music(
            src_audio,
            master_m4a,
            clip_mode=clip_mode,
            start_sec=start_sec,
            duration_sec=duration_sec,
            audio_style=audio_style,
            vocal_focus_out=vocal_mp3,
        )
        print(
            f"✅ [Mode 11 Audio] dur={audio_info['duration_sec']}s | "
            f"LUFS={audio_info['integrated_lufs']} | TP={audio_info['true_peak_dbtp']} dBTP",
            flush=True,
        )

        # 3) Gemini 2.5 Flash lyrics timestamping & 6-8 scene storybook director
        print("🎬 [Mode 11] Step 3/5: ส่ง Vocal-Focus ให้ Gemini 2.5 Flash แกะเนื้อร้อง & วางสตอรีบอร์ด...", flush=True)
        plan = thai_mv_director.direct_thai_mv(
            vocal_mp3,
            duration_sec=audio_info["duration_sec"],
            song_title=eff_title,
            artist=eff_artist,
            custom_lyrics=custom_lyrics,
            mood_override=mood_override,
        )
        plan["watermark"] = load_mode11_watermark_payload(watermarks_dir=watermarks_dir)
        plan["audio_style"] = audio_info["audio_style"]
        print(
            f"✅ [Mode 11 Director] mood={plan['detected_mood']} | scenes={len(plan['storyboard'])} | "
            f"lyrics={len(plan['lyrics'])} | source={plan['source']}",
            flush=True,
        )

        ep_id = _slugify_episode_id(plan["song_title"])
        out_mp4 = REPO_ROOT / f"{ep_id}.mp4" if output_dir is None else (work_root / f"{ep_id}.mp4")
        srt_path = work_root / f"{ep_id}.srt"
        ctx_path = work_root / f"{ep_id}_context.txt"
        plan_path = work_root / f"{ep_id}_plan.json"

        write_lyrics_srt(plan["lyrics"], srt_path)
        plan_save = {k: v for k, v in plan.items() if k != "watermark"}
        plan_path.write_text(json.dumps(plan_save, ensure_ascii=False, indent=2), encoding="utf-8")

        credit_line = (
            f"เพลง: {plan['song_title']} — {plan['artist']}"
            if plan.get("artist")
            else f"เพลง: {plan['song_title']}"
        )
        lyrics_preview = "\n".join(str(c.get("text") or "").replace("\n", " ") for c in plan["lyrics"][:6])
        ctx_path.write_text(
            f"Mode: 11 (Thai 2D Aesthetic Lyric MV Shorts)\n"
            f"{credit_line}\n"
            f"Mood: {plan['detected_mood']}\n"
            f"Audio Style: {audio_info['audio_style']}\n"
            f"Duration: {audio_info['duration_sec']:.2f}s\n"
            f"Lyrics:\n{lyrics_preview}\n",
            encoding="utf-8",
        )

        # 4) Playwright 1080x1920 @ 30fps JPEG(q=92)-pipe -> FFmpeg -> Mux audio
        print(f"🎨 [Mode 11] Step 4/5: เรนเดอร์ 2D Flat-Vector SVG ({MV_WIDTH}x{MV_HEIGHT}@{fps}fps JPEG-pipe)...", flush=True)
        video_only_mp4 = td_p / "video_only.mp4"
        render_info = render_mv_video_frames(plan, video_only_mp4, fps=fps)
        mux_mv_video_audio(video_only_mp4, master_m4a, out_mp4)
        print(
            f"✅ [Mode 11 Render] {out_mp4.name} ({out_mp4.stat().st_size / 1048576:.2f} MB)",
            flush=True,
        )

    # 5) Production Delivery Suite (QC Gate + Thai Shorts/TikTok/Reels SEO pack; no double-watermark, no thumb, no _SHORT)
    prod_bundle: Dict[str, Any] = {}
    if run_delivery_suite:
        print("📦 [Mode 11] Step 5/5: รัน QC Gate & สร้างแคปชั่น YouTube Shorts / TikTok / Reels...", flush=True)
        import production_delivery as _pd

        prod_bundle = _pd.run_delivery_production_suite(
            out_mp4,
            mode="11",
            episode_id=ep_id,
            title=credit_line,
            aspect_ratio="9:16",
            srt_path=srt_path,
            script_path=ctx_path,
            reference=credit_line,
            output_dir=work_root,
            already_has_bgm=True,
            has_burned_subtitles=True,
            watermarks_dir=watermarks_dir,
            watermark_already_applied=True,
        )

    # Optional Google Drive delivery (11_MVเพลงไทย_2D)
    drive_url = ""
    if upload_drive and os.environ.get("DHARMA_GAS_URL", "").strip():
        try:
            import dharma_drive_sync as _dds
            import production_delivery as _pd

            drive_url = _dds.upload_mp4_to_drive(ep_id, out_mp4, story_mode="THAI_MV_2D")
            if prod_bundle:
                _pd.deliver_companions_to_drive(ep_id, prod_bundle, story_mode="THAI_MV_2D")
        except Exception as ex:
            print(f"⚠️ [Mode 11 Drive] ข้ามชั่วคราว: {str(ex)[:120]}", flush=True)

    tg_caption_lines = [
        f"🎵 {credit_line}",
        f"🎨 Mood: {plan['detected_mood']} | ⏱️ {audio_info['duration_sec']:.1f}s ({audio_info['audio_style']})",
    ]
    if prod_bundle.get("qc_passed") is True:
        tg_caption_lines.append("✅ QC Gate: PASS")
    if drive_url:
        tg_caption_lines.append(f"☁️ Drive (11_MVเพลงไทย_2D): {drive_url}")
    tg_caption_lines.append("#เพลงไทย #เนื้อเพลง #LyricMV #2DAnimation #Shorts")
    tg_caption = "\n".join(tg_caption_lines)[:980]

    _write_gh_env_multiline("MV_MP4", str(out_mp4))
    _write_gh_env_multiline("MV_EPISODE_ID", ep_id)
    _write_gh_env_multiline("MV_TITLE", credit_line)
    _write_gh_env_multiline("MV_CAPTION", tg_caption)
    _write_gh_env_multiline("MV_CAPTION_FILE", str(prod_bundle.get("caption_path") or ""))

    return {
        "episode_id": ep_id,
        "video_path": str(out_mp4),
        "srt_path": str(srt_path),
        "plan_path": str(plan_path),
        "audio_info": audio_info,
        "plan": plan_save,
        "render_info": render_info,
        "delivery_bundle": prod_bundle,
        "drive_url": drive_url,
        "telegram_caption": tg_caption,
    }


def _parse_sec_value(raw: Any, default: float) -> float:
    """Parse seconds safely from float, unit-suffixed string ('45s', '45 วิ'), or 'MM:SS'."""
    s = str(raw if raw is not None else "").strip()
    if not s:
        return float(default)
    if ":" in s:
        parts = s.split(":")
        try:
            if len(parts) == 2:
                return max(0.0, float(parts[0]) * 60.0 + float(parts[1]))
            if len(parts) == 3:
                return max(0.0, float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2]))
        except Exception:
            return float(default)
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    if not m:
        return float(default)
    try:
        return max(0.0, float(m.group(0)))
    except Exception:
        return float(default)


def _parse_int_safe(raw: Any, default: int) -> int:
    s = str(raw if raw is not None else "").strip()
    m = re.search(r"\d+", s)
    if not m:
        return int(default)
    try:
        return max(1, int(m.group(0)))
    except Exception:
        return int(default)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Mode 11 — Thai 2D Aesthetic Lyric MV Shorts Renderer")
    parser.add_argument("--youtube-url", default=os.environ.get("YOUTUBE_URL", ""))
    parser.add_argument("--audio-url", default=os.environ.get("AUDIO_URL", ""))
    parser.add_argument("--song-title", default=os.environ.get("SONG_TITLE", ""))
    parser.add_argument("--artist", default=os.environ.get("SONG_ARTIST", ""))
    parser.add_argument("--clip-mode", default=os.environ.get("CLIP_MODE", "auto_hook"))
    parser.add_argument("--start-sec", default=os.environ.get("START_SEC", "0"))
    parser.add_argument("--duration-sec", default=os.environ.get("DURATION_SEC", "45"))
    parser.add_argument("--audio-style", default=os.environ.get("AUDIO_STYLE", "original"))
    parser.add_argument("--custom-lyrics", default=os.environ.get("CUSTOM_LYRICS", ""))
    parser.add_argument("--mood-override", default=os.environ.get("MOOD_OVERRIDE", "auto"))
    parser.add_argument("--fps", default=os.environ.get("MV_FPS", str(MV_FPS)))
    parser.add_argument("--no-delivery", action="store_true")
    parser.add_argument("--no-drive", action="store_true")
    args = parser.parse_args(argv)

    start_sec_val = _parse_sec_value(args.start_sec, 0.0)
    duration_sec_val = _parse_sec_value(args.duration_sec, thai_mv_audio.DEFAULT_CLIP_DURATION_SEC)
    fps_val = max(15, min(60, _parse_int_safe(args.fps, MV_FPS)))

    try:
        res = run_mode11_pipeline(
            youtube_url=args.youtube_url,
            audio_url=args.audio_url,
            song_title=args.song_title,
            artist=args.artist,
            clip_mode=args.clip_mode,
            start_sec=start_sec_val,
            duration_sec=duration_sec_val,
            audio_style=args.audio_style,
            custom_lyrics=args.custom_lyrics,
            mood_override=args.mood_override,
            run_delivery_suite=(not args.no_delivery),
            upload_drive=(not args.no_drive),
            fps=fps_val,
        )
    except thai_mv_audio.AudioExtractionError as ex:
        print(str(ex), file=sys.stderr, flush=True)
        return 2

    print(f"🎉 [Mode 11 Complete] {res['video_path']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
