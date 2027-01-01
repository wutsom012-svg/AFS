#!/usr/bin/env python3
"""
CLI Entry Point for Mode 12 (`12_cutout_longform_drama`).

Usage examples:
  python -m engine.cutout_drama.run_mode12 --mode script_only --topic "ย้อนเวลา 30 วัน พิชิต TGAT/TPAT & A-Level" --target_minutes 25
  python -m engine.cutout_drama.run_mode12 --mode auto_full --target_minutes 1 --output_dir output/mode12_preview
  python -m engine.cutout_drama.run_mode12 --mode render_from_script --script_path output/mode12_preview/script.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

# Allow running both as `python -m engine.cutout_drama.run_mode12` and `python engine/cutout_drama/run_mode12.py`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.cutout_drama import DEFAULT_MANIFEST_PATH
from engine.cutout_drama.audio_mixer import mix_chapter_audio
from engine.cutout_drama.delivery import DRIVE_SUBFOLDER_DEFAULT, deliver_mode12_outputs
from engine.cutout_drama.scene_renderer import FPS, render_all_chapters
from engine.cutout_drama.story_writer import (
    DEFAULT_TOPIC,
    generate_story_bible,
    load_manifest,
    load_script_or_bible,
    write_story_artifacts,
)


def make_safe_slug(topic: str) -> str:
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "_", topic).strip("_").lower()
    if len(ascii_part) < 4:
        return "mode12_cutout_drama"
    return f"mode12_{ascii_part[:42]}"


def run_pipeline(
    mode: str = "auto_full",
    topic: str = DEFAULT_TOPIC,
    target_minutes: int = 25,
    watermark_handle: str = "@mititamnan",
    output_dir: str = "output/mode12_cutout_drama",
    script_path: str = "",
    manifest_path: str = str(DEFAULT_MANIFEST_PATH),
    deliver: bool = False,
    drive_subfolder: str = DRIVE_SUBFOLDER_DEFAULT,
    fps: int = FPS,
) -> Dict[str, Any]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    m_path = Path(manifest_path)
    manifest = load_manifest(m_path)
    asset_root = m_path.parent

    if mode == "render_from_script":
        candidate = Path(script_path) if script_path else (out / "script.md")
        if not candidate.exists():
            alt = out / "story_bible.json"
            if alt.exists():
                candidate = alt
            else:
                raise FileNotFoundError(f"Script or story bible not found: {candidate}")
        bible = load_script_or_bible(candidate, manifest_path=m_path)
        bible_path, md_path = write_story_artifacts(bible, out)
    else:
        bible = generate_story_bible(topic=topic, target_minutes=target_minutes, manifest_path=m_path)
        bible_path, md_path = write_story_artifacts(bible, out)

    slug = make_safe_slug(bible["title"])
    summary: Dict[str, Any] = {
        "mode": mode,
        "title": bible["title"],
        "slug": slug,
        "target_minutes": int(target_minutes),
        "watermark_handle": watermark_handle,
        "story_bible_json": str(bible_path),
        "script_md": str(md_path),
        "total_chapters": bible["total_chapters"],
        "total_shots": bible["total_shots"],
        "total_thai_chars": bible["total_thai_chars"],
    }

    if mode == "script_only":
        print(
            f"📝 [Mode 12] script_only complete: {bible['total_chapters']} chapters, "
            f"{bible['total_shots']} shots, {bible['total_thai_chars']} Thai chars -> {md_path}",
            flush=True,
        )
        if deliver:
            summary["delivery"] = deliver_mode12_outputs(summary, drive_subfolder=drive_subfolder)
        (out / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return summary

    # Auto-resolve / auto-cutout any custom `> CAST:` characters and register their gender-locked voices
    if bible.get("cast"):
        try:
            _sc_dir = str(Path(__file__).resolve().parents[2] / "scripts")
            if _sc_dir not in sys.path:
                sys.path.insert(0, _sc_dir)
            import auto_cast_builder as _acb

            cast_res = _acb.ensure_script_cast_assets(
                bible["cast"],
                mode="12",
                manifest=manifest,
                asset_root=asset_root,
                upload_to_bank=deliver,
            )
            summary["custom_cast"] = sorted(cast_res.keys())
            print(f"🎭 [Mode 12 AutoCast] Resolved {len(cast_res)} custom character(s): {', '.join(summary['custom_cast'])}", flush=True)
        except Exception as _ex:
            print(f"⚠️ [Mode 12 AutoCast] skipped: {_ex}", flush=True)

    # Audio synthesis + chapter mixing (hard QC block when delivering live)
    audio_work = out / "_audio_work"
    chapter_timelines: List[Dict[str, Any]] = []
    for ch in bible["chapters"]:
        print(f"🎙️ [Mode 12] Mixing Chapter {ch['chapter_id']}/{len(bible['chapters'])}: {ch['title']}", flush=True)
        ch_tl = mix_chapter_audio(ch, work_dir=audio_work, allow_offline_fallback=(not deliver))
        chapter_timelines.append(ch_tl)

    timelines_path = out / "chapter_timelines.json"
    timelines_path.write_text(json.dumps(chapter_timelines, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary["chapter_timelines_json"] = str(timelines_path)
    all_tts_engines = sorted({e for ch in chapter_timelines for e in (ch.get("tts_engines") or [])})
    summary["tts_engines"] = all_tts_engines
    print(f"🔊 [Mode 12] TTS engines verified: {', '.join(all_tts_engines) or 'none'}", flush=True)

    # Playwright 24fps 1920x1080 render + lossless chapter concat + 16:9 thumbnail + YouTube meta
    render_res = render_all_chapters(
        chapter_timelines=chapter_timelines,
        manifest=manifest,
        asset_root=asset_root,
        output_dir=out,
        slug=slug,
        title=bible["title"],
        watermark_handle=watermark_handle,
        fps=fps,
        target_minutes=int(target_minutes),
    )
    summary.update(render_res)

    if deliver:
        summary["delivery"] = deliver_mode12_outputs(summary, drive_subfolder=drive_subfolder)

    (out / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"✅ [Mode 12] Finished: {summary['final_mp4']} ({summary['duration_sec']:.1f}s)", flush=True)
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Mode 12 — 2.5D Paper-Cutout Long-form 16:9 Thai Drama Engine")
    p.add_argument(
        "--mode",
        choices=("script_only", "render_from_script", "auto_full"),
        default="auto_full",
        help="Execution mode (script_only | render_from_script | auto_full)",
    )
    p.add_argument("--topic", default=DEFAULT_TOPIC, help="Drama story topic in Thai")
    p.add_argument("--target_minutes", type=int, default=25, help="Target movie duration in minutes (default 25; use 1 for smoke test)")
    p.add_argument("--watermark_handle", default="@mititamnan", help="Subtle top-right watermark handle")
    p.add_argument("--output_dir", default="output/mode12_cutout_drama", help="Output directory")
    p.add_argument("--script_path", default="", help="Path to existing/edited script.md or story_bible.json (for render_from_script)")
    p.add_argument("--manifest_path", default=str(DEFAULT_MANIFEST_PATH), help="Path to assets/cutout_drama/manifest.json")
    p.add_argument("--deliver", action="store_true", help="Upload outputs to Google Drive & notify Telegram Topic 12")
    p.add_argument("--drive_subfolder", default=DRIVE_SUBFOLDER_DEFAULT, help="Google Drive destination subfolder")
    p.add_argument("--fps", type=int, default=FPS, help="Render FPS (default 24)")
    return p


def main(argv: List[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    run_pipeline(
        mode=args.mode,
        topic=args.topic,
        target_minutes=args.target_minutes,
        watermark_handle=args.watermark_handle,
        output_dir=args.output_dir,
        script_path=args.script_path,
        manifest_path=args.manifest_path,
        deliver=args.deliver,
        drive_subfolder=args.drive_subfolder,
        fps=args.fps,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
