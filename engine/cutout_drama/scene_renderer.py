#!/usr/bin/env python3
"""
Mode 12 Scene Renderer (HTML5 + Playwright 1920x1080 24fps + Lossless Chapter Concat).

- Renders each chapter deterministically at exact t = frame / 24.0 timestamps (zero jitter).
- Preloads every referenced background/character/prop image before frame capture.
- Pipes JPEG frames directly into FFmpeg with unified H.264/AAC encoding parameters so
  multi-chapter long-form movies join cleanly via lossless `ffmpeg -f concat -safe 0 -c copy`.
- Renders 16:9 storybook cover thumbnail (`_thumb.jpg`) and YouTube chapter timestamps.
"""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None  # type: ignore[assignment]

from . import ENGINE_DIR

TEMPLATE_PATH = ENGINE_DIR / "template.html"
FPS = 24
WIDTH = 1920
HEIGHT = 1080


def format_youtube_timestamp(seconds: float) -> str:
    sec_i = max(0, int(round(seconds)))
    h, rem = divmod(sec_i, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def build_youtube_chapters(chapter_timelines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Compute cumulative YouTube chapter start timestamps from chapter durations."""
    out: List[Dict[str, Any]] = []
    cursor = 0.0
    for ch in chapter_timelines:
        out.append(
            {
                "chapter_id": int(ch["chapter_id"]),
                "title": str(ch["title"]),
                "start_sec": round(cursor, 3),
                "timestamp": format_youtube_timestamp(cursor),
                "duration_sec": round(float(ch["duration_sec"]), 3),
            }
        )
        cursor += float(ch["duration_sec"])
    return out


def plan_chapter_concat(chapter_mp4s: List[Path], final_mp4: Path, concat_list_path: Path) -> Dict[str, Any]:
    """
    Build a deterministic lossless FFmpeg concat plan (`ffmpeg -f concat -safe 0 -i ... -c copy`).
    Separated cleanly for unit testing without requiring FFmpeg execution.
    """
    if not chapter_mp4s:
        raise ValueError("chapter_mp4s must not be empty")
    lines = []
    for p in chapter_mp4s:
        escaped = str(Path(p).resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    concat_text = "\n".join(lines) + "\n"
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list_path),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(final_mp4),
    ]
    return {
        "concat_list_path": str(concat_list_path),
        "concat_list_content": concat_text,
        "ffmpeg_cmd": cmd,
        "final_mp4": str(final_mp4),
        "chapter_count": len(chapter_mp4s),
    }


def concat_chapters_lossless(chapter_mp4s: List[Path], final_mp4: Path, work_dir: Path) -> Path:
    """Write concat manifest and join chapter MP4s losslessly via `ffmpeg -c copy`."""
    concat_list = Path(work_dir) / "chapters_concat.txt"
    plan = plan_chapter_concat(chapter_mp4s, final_mp4, concat_list)
    concat_list.parent.mkdir(parents=True, exist_ok=True)
    final_mp4.parent.mkdir(parents=True, exist_ok=True)
    concat_list.write_text(plan["concat_list_content"], encoding="utf-8")
    subprocess.run(plan["ffmpeg_cmd"], check=True)
    return final_mp4


def _collect_chapter_asset_urls(chapter: Dict[str, Any], manifest: Dict[str, Any], asset_base_uri: str) -> List[str]:
    bg_map = {b["id"]: f"{asset_base_uri}/{b['path']}" for b in manifest.get("backgrounds", [])}
    prop_map = {p["id"]: f"{asset_base_uri}/{p['path']}" for p in manifest.get("props", [])}
    char_map = {
        c["id"]: {emo: f"{asset_base_uri}/{info['path']}" for emo, info in c.get("emotions", {}).items()}
        for c in manifest.get("characters", [])
    }

    urls = set()
    for sh in chapter.get("shots", []):
        if sh.get("bg") in bg_map:
            urls.add(bg_map[sh["bg"]])
        for pr in sh.get("props", []):
            if pr in prop_map:
                urls.add(prop_map[pr])
        for c in sh.get("characters", []):
            cid = c.get("id")
            emo = c.get("emotion", "neutral")
            if cid in char_map:
                urls.add(char_map[cid].get(emo) or char_map[cid].get("neutral", ""))
        if sh.get("template") == "paper_slam_montage" and "exam_score_sheet" in prop_map:
            urls.add(prop_map["exam_score_sheet"])
        if sh.get("template") == "hanging_profile_card" and "hanging_id_tag" in prop_map:
            urls.add(prop_map["hanging_id_tag"])
    return sorted(u for u in urls if u)


def _preload_urls_on_page(page, urls: List[str]) -> None:
    page.evaluate(
        """async (urls) => {
            await Promise.all(urls.map(u => new Promise((resolve) => {
                const img = new Image();
                img.onload = () => resolve(true);
                img.onerror = () => resolve(false);
                img.src = u;
            })));
            if (document.fonts && document.fonts.ready) {
                await document.fonts.ready;
            }
        }""",
        urls,
    )


def render_chapter_mp4(
    page,
    chapter_timeline: Dict[str, Any],
    manifest: Dict[str, Any],
    asset_root: Path,
    out_mp4: Path,
    watermark_handle: str = "@mititamnan",
    fps: int = FPS,
) -> Path:
    """Render one chapter deterministically at `fps` into a self-contained H.264/AAC MP4."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    asset_base_uri = asset_root.resolve().as_uri()
    duration_sec = float(chapter_timeline["duration_sec"])
    total_frames = max(1, int(math.ceil(duration_sec * fps)))
    audio_wav = Path(chapter_timeline["audio_wav"])

    page.goto(TEMPLATE_PATH.resolve().as_uri(), wait_until="load")
    urls = _collect_chapter_asset_urls(chapter_timeline, manifest, asset_base_uri)
    _preload_urls_on_page(page, urls)
    page.evaluate(
        "(cfg) => window.__CUTOUT_STAGE__.init(cfg)",
        {
            "assetBase": asset_base_uri,
            "manifest": manifest,
            "chapter": chapter_timeline,
            "watermark": watermark_handle,
        },
    )

    ffmpeg_cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-framerate",
        str(fps),
        "-i",
        "pipe:0",
        "-i",
        str(audio_wav),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "19",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-c:a",
        "aac",
        "-ar",
        "44100",
        "-ac",
        "2",
        "-b:a",
        "192k",
        "-shortest",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]

    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for frame_idx in range(total_frames):
            t_sec = frame_idx / float(fps)
            page.evaluate("(t) => window.__CUTOUT_STAGE__.seek(t)", t_sec)
            jpg_bytes = page.screenshot(type="jpeg", quality=92)
            proc.stdin.write(jpg_bytes)
        proc.stdin.close()
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"FFmpeg failed for chapter {chapter_timeline['chapter_id']} with exit code {rc}")
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        raise
    return out_mp4


def render_thumbnail_jpg(
    page,
    title: str,
    manifest: Dict[str, Any],
    asset_root: Path,
    out_jpg: Path,
    watermark_handle: str = "@mititamnan",
    badge: str = "ละคร 2.5D • ย้อนเวลา 30 วัน",
    subtitle: str = "ศึกชี้ชะตา TGAT/TPAT & A-Level",
    bg: str = "classroom_day",
) -> Path:
    """Render a crisp 16:9 paper-cutout storybook thumbnail (_thumb.jpg)."""
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    asset_base_uri = asset_root.resolve().as_uri()
    page.goto(TEMPLATE_PATH.resolve().as_uri(), wait_until="load")

    preload = [
        f"{asset_base_uri}/backgrounds/{bg}.png",
        f"{asset_base_uri}/characters/pete/determined.png",
        f"{asset_base_uri}/props/countdown_calendar.png",
    ]
    _preload_urls_on_page(page, preload)
    page.evaluate(
        "(cfg) => window.__CUTOUT_STAGE__.init(cfg)",
        {
            "assetBase": asset_base_uri,
            "manifest": manifest,
            "chapter": {"title": "", "shots": []},
            "watermark": watermark_handle,
        },
    )
    page.evaluate(
        "(meta) => window.__CUTOUT_STAGE__.renderThumbnail(meta)",
        {
            "title": title,
            "badge": badge,
            "subtitle": subtitle,
            "bg": bg,
            "watermark": watermark_handle,
        },
    )
    page.screenshot(path=str(out_jpg), type="jpeg", quality=93)
    return out_jpg


def render_all_chapters(
    chapter_timelines: List[Dict[str, Any]],
    manifest: Dict[str, Any],
    asset_root: Path,
    output_dir: Path,
    slug: str,
    title: str,
    watermark_handle: str = "@mititamnan",
    fps: int = FPS,
) -> Dict[str, Any]:
    """
    Render all chapters via a single Playwright Chromium session, concatenate losslessly via
    `ffmpeg -c copy`, render 16:9 thumbnail, and emit YouTube chapter timestamps & metadata.
    """
    out = Path(output_dir)
    chapters_dir = out / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    chapter_mp4s: List[Path] = []
    thumb_path = out / f"{slug}_thumb.jpg"

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=[
                "--disable-gpu-sandbox",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ]
        )
        context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
        page = context.new_page()

        for ch in chapter_timelines:
            ch_id = int(ch["chapter_id"])
            ch_mp4 = chapters_dir / f"ch{ch_id:02d}.mp4"
            print(
                f"🎬 [Mode 12] Rendering Chapter {ch_id}/{len(chapter_timelines)} "
                f"({ch['duration_sec']:.1f}s @ {fps}fps) -> {ch_mp4.name}",
                flush=True,
            )
            render_chapter_mp4(
                page=page,
                chapter_timeline=ch,
                manifest=manifest,
                asset_root=asset_root,
                out_mp4=ch_mp4,
                watermark_handle=watermark_handle,
                fps=fps,
            )
            chapter_mp4s.append(ch_mp4)

        print(f"🖼️ [Mode 12] Rendering 16:9 Thumbnail -> {thumb_path.name}", flush=True)
        render_thumbnail_jpg(
            page=page,
            title=title,
            manifest=manifest,
            asset_root=asset_root,
            out_jpg=thumb_path,
            watermark_handle=watermark_handle,
        )
        browser.close()

    final_mp4 = out / f"{slug}.mp4"
    print(f"🔗 [Mode 12] Lossless concat ({len(chapter_mp4s)} chapters) -> {final_mp4.name}", flush=True)
    concat_chapters_lossless(chapter_mp4s, final_mp4, chapters_dir)

    yt_chapters = build_youtube_chapters(chapter_timelines)
    chapters_txt = out / f"{slug}_chapters.txt"
    chapters_txt.write_text(
        "\n".join(f"{c['timestamp']} {c['title']}" for c in yt_chapters) + "\n",
        encoding="utf-8",
    )

    total_dur = round(sum(float(ch["duration_sec"]) for ch in chapter_timelines), 2)
    yt_meta = {
        "mode": "12_cutout_longform_drama",
        "title": title,
        "watermark_handle": watermark_handle,
        "video_path": str(final_mp4),
        "thumbnail_path": str(thumb_path),
        "duration_sec": total_dur,
        "resolution": f"{WIDTH}x{HEIGHT}",
        "fps": fps,
        "chapters": yt_chapters,
        "youtube_description": (
            f"{title}\n\n"
            f"ละครเล่าเรื่อง 2.5D สไตล์ Paper-Cutout โดย {watermark_handle}\n\n"
            f"⏱️ สารบัญตอน (Chapters):\n"
            + "\n".join(f"{c['timestamp']} {c['title']}" for c in yt_chapters)
            + "\n\n#ละครเสียง #นิทานภาพ #TGAT #TPAT #ALevel #TCAS #CutoutDrama"
        ),
    }
    meta_path = out / f"{slug}_youtube_meta.json"
    meta_path.write_text(json.dumps(yt_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "final_mp4": str(final_mp4),
        "thumbnail_jpg": str(thumb_path),
        "chapters_txt": str(chapters_txt),
        "youtube_meta_json": str(meta_path),
        "chapter_mp4s": [str(p) for p in chapter_mp4s],
        "duration_sec": total_dur,
    }
