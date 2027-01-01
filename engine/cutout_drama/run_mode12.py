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
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# Allow running both as `python -m engine.cutout_drama.run_mode12` and `python engine/cutout_drama/run_mode12.py`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.cutout_drama import DEFAULT_MANIFEST_PATH
from engine.cutout_drama.audio_mixer import assert_episode_voice_consistency, mix_chapter_audio
from engine.cutout_drama.delivery import DRIVE_SUBFOLDER_DEFAULT, deliver_mode12_outputs
from engine.cutout_drama.scene_renderer import FPS, _emotion_rel_path, render_all_chapters
from engine.cutout_drama.story_queue import fetch_next_ready_story, mark_story_rendered
from engine.cutout_drama.story_writer import (
    DEFAULT_TOPIC,
    generate_story_bible,
    load_manifest,
    load_script_or_bible,
    parse_script_markdown,
    write_story_artifacts,
)


def make_safe_slug(topic: str) -> str:
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "_", topic).strip("_").lower()
    if len(ascii_part) < 4:
        return "mode12_cutout_drama"
    return f"mode12_{ascii_part[:42]}"


def _ensure_missing_cast_sprites(
    bible: Dict[str, Any],
    manifest: Dict[str, Any],
    asset_root: Path,
    *,
    upload_to_bank: bool = False,
) -> List[str]:
    """Ensure every character referenced by the bible (including `mom` & `> CAST:`) exists on disk with female/male voice binding."""
    female_hints = ("mom", "may", "mother", "girl", "woman", "sister", "aunt", "female")
    manifest_chars = {c["id"]: c for c in manifest.get("characters", []) if isinstance(c, dict) and c.get("id")}
    needed_specs: Dict[str, Dict[str, Any]] = {}

    for c_spec in bible.get("cast") or []:
        if isinstance(c_spec, dict) and c_spec.get("id"):
            needed_specs[str(c_spec["id"]).strip().lower()] = dict(c_spec)

    for ch in bible.get("chapters") or []:
        for sh in ch.get("shots") or []:
            for c_ref in sh.get("characters") or []:
                cid = str(c_ref.get("id") or "").strip().lower()
                emo = str(c_ref.get("emotion") or "neutral").strip().lower() or "neutral"
                if not cid or cid == "narrator":
                    continue
                c_entry = manifest_chars.get(cid)
                emo_info = (c_entry.get("emotions") or {}).get(emo) if c_entry else None
                rel_p = _emotion_rel_path(emo_info)
                disk_ok = bool(rel_p and (asset_root / rel_p).is_file() and (asset_root / rel_p).stat().st_size > 1000)
                if not disk_ok:
                    # Also check neutral fallback on canonical assets/sprites/m12/<cid>/neutral.png
                    alt_p = asset_root.parent / "sprites" / "m12" / cid / f"{emo}.png"
                    if not (alt_p.is_file() and alt_p.stat().st_size > 1000):
                        spec = needed_specs.setdefault(
                            cid,
                            {
                                "id": cid,
                                "name": str((c_entry or {}).get("name_th") or cid),
                                "gender": str((c_entry or {}).get("gender") or ("female" if any(h in cid for h in female_hints) else "male")),
                                "visual_prompt": (
                                    "warm kind Thai mother in casual home apron, gentle smile, Korean webtoon 2D paper cutout"
                                    if cid == "mom"
                                    else f"Thai high school webtoon character named {cid}, modern casual outfit"
                                ),
                                "emotions": ["neutral"],
                            },
                        )
                        if emo not in spec["emotions"]:
                            spec["emotions"].append(emo)

    if not needed_specs:
        return []

    try:
        _sc_dir = str(Path(__file__).resolve().parents[2] / "scripts")
        if _sc_dir not in sys.path:
            sys.path.insert(0, _sc_dir)
        import auto_cast_builder as _acb

        cast_res = _acb.ensure_script_cast_assets(
            list(needed_specs.values()),
            mode="12",
            manifest=manifest,
            asset_root=asset_root,
            upload_to_bank=upload_to_bank,
        )
        return sorted(cast_res.keys())
    except Exception as _ex:
        print(f"⚠️ [Mode 12 AutoCast] skipped: {_ex}", flush=True)
        return []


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
    use_queue: bool = True,
    episode_id: str = "",
) -> Dict[str, Any]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    m_path = Path(manifest_path)
    manifest = load_manifest(m_path)
    asset_root = m_path.parent
    queue_entry: Optional[Dict[str, Any]] = None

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
        eff_episode_id = str(episode_id or os.getenv("MODE12_EPISODE_ID", "")).strip()
        if mode == "auto_full" and use_queue and not str(script_path or "").strip():
            queue_entry = fetch_next_ready_story(episode_id=eff_episode_id)
        if queue_entry and queue_entry.get("script_md"):
            bible = parse_script_markdown(queue_entry["script_md"], manifest=manifest)
            if queue_entry.get("ep_id"):
                bible["episode_id"] = queue_entry["ep_id"]
            if queue_entry.get("target_minutes"):
                target_minutes = int(queue_entry["target_minutes"])
                bible["target_minutes"] = target_minutes
            bible_path, md_path = write_story_artifacts(bible, out)
            print(
                f"🎬 [Mode 12 Queue Render] Using REAL Drive script {queue_entry['ep_id']} "
                f"({bible['title']} | {bible['total_chapters']} ch | {bible['total_shots']} shots | {bible['total_thai_chars']} chars)",
                flush=True,
            )
        elif eff_episode_id and mode == "auto_full" and use_queue and not str(script_path or "").strip():
            raise RuntimeError(
                f"❌ [Mode 12 Story Queue] Requested episode_id='{eff_episode_id}' could not be loaded from Google Drive/Sheet "
                f"(check `AFS_Visual_Bank/01_mode12_scripts/{eff_episode_id}_script.md`, `story_queue.json`, or `Mode12_Story_Queue`). "
                f"Refusing to fall back to StoryWriter."
            )
        else:
            bible = generate_story_bible(topic=topic, target_minutes=target_minutes, manifest_path=m_path)
            bible_path, md_path = write_story_artifacts(bible, out)

    slug_seed = f"{queue_entry['ep_id']}_{bible['title']}" if (queue_entry and queue_entry.get("ep_id")) else bible["title"]
    slug = make_safe_slug(slug_seed)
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
    if queue_entry:
        summary["queue_entry"] = {
            "ep_id": queue_entry.get("ep_id", ""),
            "source": queue_entry.get("source", ""),
            "row_index": queue_entry.get("row_index", 2),
            "script_link": queue_entry.get("script_link", ""),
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

    # Auto-resolve / auto-cutout any custom `> CAST:` or missing characters (incl. `mom`) and register gender-locked voices
    resolved_cast = _ensure_missing_cast_sprites(bible, manifest, asset_root, upload_to_bank=deliver)
    if resolved_cast:
        summary["custom_cast"] = resolved_cast
        print(f"🎭 [Mode 12 AutoCast] Resolved {len(resolved_cast)} character(s): {', '.join(resolved_cast)}", flush=True)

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
    voice_report = assert_episode_voice_consistency(chapter_timelines)
    summary["voice_consistency"] = voice_report
    all_sfx = [ev["sfx"] for ch in chapter_timelines for ev in (ch.get("sfx_events") or []) if isinstance(ev, dict) and ev.get("sfx")]
    summary["sfx_fired"] = all_sfx
    print(f"🔊 [Mode 12] TTS engines verified (single-engine OK): {', '.join(all_tts_engines) or 'none'} | SFX fired: {len(all_sfx)}", flush=True)

    # Playwright 24fps 1920x1080 render + lossless chapter concat + 16:9 thumbnail + YouTube meta
    ep_tag = (
        f"DAY {queue_entry['day_no']}"
        if (queue_entry and queue_entry.get("day_no"))
        else "EP.1"
    )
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
        episode_tag=ep_tag,
    )
    summary.update(render_res)

    if deliver:
        summary["delivery"] = deliver_mode12_outputs(summary, drive_subfolder=drive_subfolder)

    if queue_entry:
        drive_video_url = str(((summary.get("delivery") or {}).get("drive_links") or {}).get("video") or "")
        q_ok = mark_story_rendered(queue_entry, drive_url=drive_video_url, status="RENDERED")
        summary["queue_status_updated"] = q_ok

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
    p.add_argument("--no_queue", action="store_true", help="Skip Mode12_Story_Queue lookup in auto_full mode")
    p.add_argument("--episode_id", default="", help="Optional Episode ID (e.g. S01_DAY01) to re-render from Drive Visual Bank")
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
        use_queue=(not args.no_queue),
        episode_id=args.episode_id,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
