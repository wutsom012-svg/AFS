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


def _emotion_rel_path(info: Any) -> str:
    if isinstance(info, str):
        return info.strip()
    if isinstance(info, dict):
        return str(info.get("path") or "").strip()
    return ""


def _collect_chapter_asset_urls(chapter: Dict[str, Any], manifest: Dict[str, Any], asset_base_uri: str) -> List[str]:
    from .story_writer import normalize_bg_id

    bg_map: Dict[str, str] = {}
    for b in manifest.get("backgrounds", []):
        if isinstance(b, dict) and b.get("id") and b.get("path"):
            u = f"{asset_base_uri}/{b['path']}"
            bg_map[str(b["id"])] = u
            norm_b = normalize_bg_id(str(b["id"]))
            if norm_b:
                bg_map.setdefault(norm_b, u)
    prop_map = {p["id"]: f"{asset_base_uri}/{p['path']}" for p in manifest.get("props", [])}
    char_map = {
        c["id"]: {
            emo: f"{asset_base_uri}/{_emotion_rel_path(info)}"
            for emo, info in (c.get("emotions") or {}).items()
            if _emotion_rel_path(info)
        }
        for c in manifest.get("characters", [])
    }

    urls = set()
    missing_entries: List[Dict[str, Any]] = []
    for sh in chapter.get("shots", []):
        raw_bg = str(sh.get("bg") or "").strip()
        bg_id = normalize_bg_id(raw_bg) or raw_bg
        if bg_id:
            if raw_bg in bg_map:
                urls.add(bg_map[raw_bg])
            elif bg_id in bg_map:
                urls.add(bg_map[bg_id])
            else:
                missing_entries.append(
                    {
                        "mode": "12",
                        "asset_type": "bg",
                        "name": bg_id,
                        "target_path": f"assets/cutout_drama/backgrounds/{bg_id}.png",
                        "style_prompt": f"16:9 warm Korean webtoon / @lhoplay painterly background '{bg_id}', atmospheric cinema lighting, no people, no text",
                    }
                )
        for pr in sh.get("props", []):
            if pr in prop_map:
                urls.add(prop_map[pr])
        for c in sh.get("characters", []):
            cid = str(c.get("id") or "").strip()
            emo = str(c.get("emotion") or "neutral").strip()
            if cid in char_map:
                urls.add(char_map[cid].get(emo) or char_map[cid].get("neutral", ""))
            elif cid and cid != "narrator":
                missing_entries.append(
                    {
                        "mode": "12",
                        "asset_type": "sprite",
                        "name": f"{cid}_{emo}",
                        "target_path": f"assets/sprites/m12/{cid}/{emo}.png",
                        "style_prompt": f"Korean webtoon paper-cutout Thai drama character '{cid}' expression '{emo}', clean transparent PNG with thin 3px paper rim",
                    }
                )
        # Preload every mid-shot emotion sprite referenced by per-line dialogue/speaker cues
        for cue in list(sh.get("lines") or []) + list(sh.get("speaker_cues") or []):
            cid = str(cue.get("active_speaker") or cue.get("speaker") or "").strip()
            emo = str(cue.get("emotion") or "neutral").strip()
            if cid in char_map:
                urls.add(char_map[cid].get(emo) or char_map[cid].get("neutral", ""))
        if sh.get("template") == "paper_slam_montage" and "exam_score_sheet" in prop_map:
            urls.add(prop_map["exam_score_sheet"])
        if sh.get("template") == "hanging_profile_card" and "hanging_id_tag" in prop_map:
            urls.add(prop_map["hanging_id_tag"])

    if missing_entries:
        try:
            import sys as _sys
            from . import REPO_ROOT

            sc_dir = str(REPO_ROOT / "scripts")
            if sc_dir not in _sys.path:
                _sys.path.insert(0, sc_dir)
            import missing_assets_queue as _maq

            _maq.record_and_notify_missing_assets(missing_entries, mode="12")
        except Exception:
            pass
    return sorted(u for u in urls if u)


_EMOTION_POP_FX: Dict[str, str] = {
    "shock": "bang",
    "angry": "anger",
    "stern": "anger",
    "smirk": "spark",
    "happy": "spark",
    "laugh": "spark",
    "proud": "spark",
    "worried": "sweat",
    "tired": "sweat",
    "confused": "question",
}


_PROP_TAG_LABELS: Dict[str, Tuple[str, str]] = {
    "countdown_calendar": ("นับถอยหลังวันสอบ", "ทุกวันคือแต้มต่อ"),
    "exam_score_sheet": ("วิเคราะห์จุดอ่อนข้อสอบ", "เจาะจุดที่กินคะแนน"),
    "pencil_highlighter": ("แผนติวเข้มจุดอ่อน", "ขีดวงหัวข้อสำคัญ"),
    "alarm_clock": ("ติวเดือดกลางดึก", "แข่งกับเวลาทุกชั่วโมง"),
    "smartphone_tcas": ("เช็กเส้นตาย TCAS", "ทุกประกาศเปลี่ยนอนาคต"),
    "stack_books": ("คลังข้อสอบเก่า", "เก็บแต้มจากศูนย์ทีละบท"),
    "coffee_cup": ("คืนสู้ไม่ถอย", "ลุยต่อจนกว่าจะเข้าใจ"),
    "hanging_id_tag": ("ข้อมูลตัวละคร", "จุดเริ่มต้นของเส้นทาง"),
}


def derive_dynamic_prop_caption(
    shot: Dict[str, Any],
    *,
    chapter_title: str = "",
) -> Dict[str, str]:
    """
    Build a context-specific `prop_closeup` side-card (`tag`, `headline`, `subline`)
    from the shot's props, narration lines, and background — NEVER hardcoding
    `"เหลืออีก 30 วัน"` across unrelated shots (`ch01_s02`, `ch02_s04`, `ch03_s02`).
    """
    import re as _re

    existing = shot.get("prop_caption")
    if isinstance(existing, dict) and any(str(existing.get(k) or "").strip() for k in ("tag", "headline", "subline")):
        return {
            "tag": str(existing.get("tag") or "").strip(),
            "headline": str(existing.get("headline") or "").strip(),
            "subline": str(existing.get("subline") or "").strip(),
        }

    props = [str(p or "").strip().lower() for p in (shot.get("props") or []) if str(p or "").strip()]
    if not props and shot.get("prop_id"):
        props = [str(shot.get("prop_id") or "").strip().lower()]
    primary_prop = props[0] if props else "countdown_calendar"
    bg = str(shot.get("bg") or "").strip().lower()
    raw_lines = [str(ln.get("text") or "").strip() for ln in (shot.get("lines") or []) if isinstance(ln, dict) and ln.get("text")]
    combined = " ".join(raw_lines).strip() or str(shot.get("narration") or "").strip()

    default_tag, default_hl = _PROP_TAG_LABELS.get(primary_prop, ("จุดเปลี่ยนสำคัญ", "ช่วงเวลาชี้ชะตา"))
    tag = default_tag
    headline = default_hl

    # Extract specific high-signal headline from the actual shot narration & props
    m_days_num = _re.search(r"เหลือ(?:เวลา|อีก)?\s*(\d+)\s*วัน", combined)
    m_score = _re.search(r"(\d{1,3})\s*(?:/|เต็ม)\s*100", combined)
    if "แคลคูลัส" in combined and "ความน่าจะเป็น" in combined:
        tag = "แผนติวเข้มจุดอ่อน"
        headline = "แคลคูลัส & ความน่าจะเป็น"
    elif "แคลคูลัส" in combined:
        tag = "เจาะลึกบทหิน"
        headline = "ลุยแคลคูลัสเต็มระบบ"
    elif "สี่ทุ่ม" in combined and ("สามสิบแปด" in combined or "38" in combined):
        tag = "ติวเดือดกลางดึก"
        headline = "สี่ทุ่มตรง • 38/100"
    elif m_score:
        tag = "ผลสอบจำลองล่าสุด"
        headline = f"คะแนน {m_score.group(1)}/100"
    elif "สามสิบแปด" in combined and "คะแนน" in combined:
        tag = "ผลสอบจำลองล่าสุด"
        headline = "คะแนน 38/100"
    elif m_days_num:
        tag = "นับถอยหลังวันสอบ"
        headline = f"เหลืออีก {m_days_num.group(1)} วัน"
    elif "สามสิบวัน" in combined and primary_prop in ("countdown_calendar", "wall_calendar_30"):
        tag = "นับถอยหลังวันสอบ"
        headline = "นับถอยหลัง 30 วัน"
    elif "ยี่สิบเก้า" in combined or "29 วัน" in combined:
        tag = "นับถอยหลังวันสอบ"
        headline = "เหลืออีก 29 วัน"
    elif "ตารางอ่านหนังสือ" in combined or "planner" in primary_prop:
        tag = "วางแผนติวเข้ม"
        headline = "ตารางอ่านหนังสือใหม่"
    elif "คะแนนสอบ" in combined or "ข้อสอบเก่า" in combined or "exam_paper" in primary_prop:
        tag = "วิเคราะห์ข้อสอบเก่า"
        headline = "แกะจุดพลาดจากคะแนน"
    elif "สี่ทุ่ม" in combined or "เที่ยงคืน" in combined or bg == "bedroom_desk_night":
        tag = "คืนอ่านหนังสือเดือด"
        headline = "เก็บแต้มทีละข้อ"
    elif "exam_score_sheet" in props or "pencil_highlighter" in props:
        tag = "วิเคราะห์จุดอ่อนข้อสอบ"
        headline = "ขีดวงจุดกินคะแนน"
    elif chapter_title:
        clean_ch = _re.sub(r"^บทที่\s*\d+\s*[:：\-]?\s*", "", str(chapter_title)).strip()
        if clean_ch:
            headline = clean_ch[:24]

    # Build crisp subline directly from the shot's first narration sentence (unique per shot!)
    subline = ""
    if combined:
        first_part = _re.split(r"\s{2,}|(?<=[\u0E00-\u0E7F])\s+(?=(?:แต่|และ|เพราะ|ส่วน|รอบนี้|สามบทนี้))", combined)[0].strip()
        cand = first_part if len(first_part) >= 14 else combined
        if len(cand) > 56:
            # Trim cleanly at last space in cut[14:] if available, and strip dangling Thai combining/leading marks
            cut = cand[:56]
            if " " in cut[14:]:
                cut = cut.rsplit(" ", 1)[0]
            cut = _re.sub(r"[\u0E31\u0E34-\u0E3A\u0E47-\u0E4Eเแโใไ]+$", "", cut.rstrip()).strip()
            subline = (cut or cand[:56].strip()) + "…"
        else:
            subline = cand
    if not subline:
        subline = default_hl

    return {"tag": tag, "headline": headline, "subline": subline}


def prepare_stage_chapter_payload(chapter_timeline: Dict[str, Any]) -> Dict[str, Any]:
    """
    Ensure every shot passed into `template.html` has an explicit per-line `speaker_cues`
    timeline (`active_speaker`, `type`, `emotion`, `framing`, `emotion_fx`, `start_sec`, `end_sec`)
    for dynamic Close-up / Two-shot / Wide camera cuts, subtle comic emotion pop-ins,
    and dynamic per-shot `prop_caption` metadata for `prop_closeup` shots.
    """
    out = dict(chapter_timeline)
    ch_title = str(chapter_timeline.get("title") or "").strip()
    norm_shots: List[Dict[str, Any]] = []
    for sh in chapter_timeline.get("shots", []):
        sh_copy = dict(sh)
        tpl = str(sh_copy.get("template") or "two_shot_dialogue").strip().lower()
        if tpl == "prop_closeup":
            sh_copy["prop_caption"] = derive_dynamic_prop_caption(sh_copy, chapter_title=ch_title)
        chars = sh_copy.get("characters") or []
        char_count = len(chars)
        cues = sh_copy.get("speaker_cues")
        if not cues:
            lines = sh_copy.get("lines") or []
            if lines:
                cues = [
                    {
                        "line_index": idx,
                        "active_speaker": ln.get("active_speaker") or ln.get("speaker") or "narrator",
                        "speaker": ln.get("speaker") or "narrator",
                        "type": ln.get("type") or ("narration" if (ln.get("speaker") or "narrator") == "narrator" else "dialogue"),
                        "emotion": ln.get("emotion") or "neutral",
                        "start_sec": ln.get("start_sec", sh_copy.get("voice_start_sec", sh_copy.get("start_sec", 0.0))),
                        "end_sec": ln.get("end_sec", sh_copy.get("voice_end_sec", sh_copy.get("end_sec", 0.0))),
                    }
                    for idx, ln in enumerate(lines)
                ]
            else:
                spk = sh_copy.get("speaker") or "narrator"
                cues = [
                    {
                        "line_index": 0,
                        "active_speaker": spk,
                        "speaker": spk,
                        "type": "narration" if spk == "narrator" else "dialogue",
                        "emotion": "neutral",
                        "start_sec": sh_copy.get("voice_start_sec", sh_copy.get("start_sec", 0.0)),
                        "end_sec": sh_copy.get("voice_end_sec", sh_copy.get("end_sec", 0.0)),
                    }
                ]

        # Assign dynamic camera framing (closeup / two_shot / wide) and emotion pop-in accents per turn
        enriched_cues: List[Dict[str, Any]] = []
        last_emo_by_spk: Dict[str, str] = {
            str(c.get("id") or ""): str(c.get("emotion") or "neutral").lower()
            for c in chars
            if isinstance(c, dict) and c.get("id")
        }
        dialogue_turn = 0
        for idx, raw_cue in enumerate(cues):
            c_copy = dict(raw_cue)
            spk = str(c_copy.get("active_speaker") or c_copy.get("speaker") or "narrator").strip().lower()
            c_type = str(c_copy.get("type") or ("narration" if spk == "narrator" else "dialogue")).strip().lower()
            emo = str(c_copy.get("emotion") or last_emo_by_spk.get(spk, "neutral")).strip().lower()

            # Dynamic framing: keep `two_shot_dialogue` with 2+ characters cleanly anchored in
            # `two_shot` throughout the exchange (never dropping the listener off-frame);
            # punch into Close-up on solo/spotlight/group beats.
            if not c_copy.get("framing"):
                if tpl == "two_shot_dialogue" and char_count >= 2:
                    c_copy["framing"] = "two_shot"
                elif c_type == "dialogue" and spk != "narrator":
                    dialogue_turn += 1
                    if tpl == "group_classroom_pan":
                        c_copy["framing"] = "two_shot" if (dialogue_turn % 3 == 0 and char_count >= 2) else "closeup"
                    else:
                        c_copy["framing"] = "closeup"
                else:
                    # Narration beats alternate wide establishing <-> medium two_shot so shots never stay frozen
                    c_copy["framing"] = "wide" if (idx == 0 or idx % 2 == 0 or char_count >= 3) else "two_shot"

            # Subtle comic emotion pop-in on expressive emotion transitions
            prev_emo = last_emo_by_spk.get(spk, "neutral")
            if not c_copy.get("emotion_fx"):
                if c_type == "dialogue" and spk != "narrator" and emo in _EMOTION_POP_FX:
                    if emo != prev_emo or emo in ("shock", "angry", "stern", "smirk", "happy", "laugh"):
                        c_copy["emotion_fx"] = _EMOTION_POP_FX[emo]
                    else:
                        c_copy["emotion_fx"] = ""
                else:
                    c_copy["emotion_fx"] = ""
            if tpl == "spotlight_monologue":
                c_copy["spotlight_target"] = spk if (c_type == "dialogue" and spk != "narrator") else ""

            if spk != "narrator":
                last_emo_by_spk[spk] = emo
            enriched_cues.append(c_copy)

        sh_copy["speaker_cues"] = enriched_cues
        norm_shots.append(sh_copy)
    out["shots"] = norm_shots
    return out


def _preload_urls_on_page(page, urls: List[str], *, strict: bool = True) -> List[str]:
    results = page.evaluate(
        """async (urls) => {
            const out = await Promise.all(urls.map(u => new Promise((resolve) => {
                const img = new Image();
                img.onload = () => resolve({ url: u, ok: img.naturalWidth > 0 && img.naturalHeight > 0, w: img.naturalWidth, h: img.naturalHeight });
                img.onerror = () => resolve({ url: u, ok: false, w: 0, h: 0 });
                img.src = u;
            })));
            if (document.fonts && document.fonts.ready) {
                await document.fonts.ready;
            }
            return out;
        }""",
        urls,
    )
    failed = [str(r.get("url") or "") for r in (results or []) if not r.get("ok")]
    if strict and failed:
        raise RuntimeError(
            f"❌ [Mode 12 Anti-Blank Guard] Failed to load {len(failed)} image asset(s) (naturalWidth===0): "
            + ", ".join(failed[:6])
        )
    return failed


def build_chapter_ffmpeg_cmd(
    audio_wav: Path,
    out_mp4: Path,
    *,
    fps: int = FPS,
) -> List[str]:
    """
    Build the optimized Mode 12 2.5D animation H.264/AAC FFmpeg encode command:
    `-c:v libx264 -crf 24 -preset medium -maxrate 1400k -bufsize 2800k -pix_fmt yuv420p -movflags +faststart`
    keeps a 3–4 min 1080p 24fps episode crisp at ~22–34 MB (fitting cleanly under both
    the 38 MB GAS upload limit and the 50 MB Telegram video limit).
    """
    return [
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
        "-crf",
        "24",
        "-preset",
        "medium",
        "-maxrate",
        "1400k",
        "-bufsize",
        "2800k",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-b:a",
        "128k",
        "-shortest",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]


def _load_mode12_watermark_payload() -> Dict[str, Any]:
    """Load Mode 12 broadcast PNG wordmark (`assets/watermarks/12.png`) data URI via shared_media_core."""
    try:
        import sys as _sys

        scripts_dir = str((Path(__file__).resolve().parent.parent.parent / "scripts").resolve())
        if scripts_dir not in _sys.path:
            _sys.path.insert(0, scripts_dir)
        import shared_media_core as smc

        return smc.build_engine_watermark_payload("12", include_opacity_in_png=False)
    except Exception:
        return {"handle": "@mititamnan", "has_logo": False, "logo_data_uri": "", "scale_width": 260, "opacity": 0.72}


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
    stage_chapter = prepare_stage_chapter_payload(chapter_timeline)
    duration_sec = float(stage_chapter["duration_sec"])
    total_frames = max(1, int(math.ceil(duration_sec * fps)))
    audio_wav = Path(stage_chapter["audio_wav"])

    wm_payload = _load_mode12_watermark_payload()
    page.goto(TEMPLATE_PATH.resolve().as_uri(), wait_until="load")
    urls = _collect_chapter_asset_urls(stage_chapter, manifest, asset_base_uri)
    _preload_urls_on_page(page, urls)
    page.evaluate(
        "(cfg) => window.__CUTOUT_STAGE__.init(cfg)",
        {
            "assetBase": asset_base_uri,
            "manifest": manifest,
            "chapter": stage_chapter,
            "watermark": watermark_handle,
            "watermarkPayload": wm_payload,
        },
    )

    ffmpeg_cmd = build_chapter_ffmpeg_cmd(audio_wav=audio_wav, out_mp4=out_mp4, fps=fps)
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


def derive_thumbnail_headline(title: str) -> Tuple[str, str]:
    """
    Extract a punchy 2-4 word mobile-readable Thai primary headline and short accent kicker
    from a Mode 12 story title for the @lhoplay high-CTR thumbnail layout.
    Always preserves `/` intact (e.g. `Day 1/30` instead of `Day 1 30`).
    """
    raw = str(title or "").strip()
    if not raw:
        return ("30 วันก่อนสอบ", "ย้อนเวลาพลิกชีวิต")

    import re as _re

    # Preserve `Day N/M` titles intact with `/` (e.g. "Day 1/30: ตื่นมาในห้องสอบจำลองที่เวลาเริ่มนับถอยหลัง")
    m_day_slash = _re.search(r"\b(Day\s*\d+\s*/\s*\d+)\b", raw, flags=_re.IGNORECASE)
    if m_day_slash:
        day_label = _re.sub(r"\s*/\s*", "/", _re.sub(r"\s+", " ", m_day_slash.group(1))).strip()
        # Normalize capitalization to clean `Day 1/30`
        day_label = _re.sub(r"^day\b", "Day", day_label, flags=_re.IGNORECASE)
        after = raw[m_day_slash.end() :].lstrip(" :：|-–—•").strip()
        kicker = after if after else "ย้อนเวลาพลิกชีวิต!"
        return (day_label, kicker)

    # Fast high-CTR match for countdown / exam comeback topics (e.g. "ย้อนเวลา 30 วัน พิชิต TGAT/TPAT & A-Level")
    m_days = _re.search(r"(\d+\s*วัน)", raw)
    if m_days:
        days_tok = _re.sub(r"\s+", " ", m_days.group(1)).strip()
        if any(k in raw for k in ("สอบ", "TGAT", "TPAT", "A-Level", "TCAS", "พิชิต")):
            kicker = "ย้อนเวลาพลิกชีวิต!" if "ย้อนเวลา" in raw else "ศึกชี้ชะตา ม.6!"
            return (f"{days_tok}ก่อนสอบ", kicker)
        return (f"{days_tok}เปลี่ยนชีวิต", "ห้ามพลาดตอนจบ!")

    # General fallback: split into clean short Thai phrases while preserving `/` intact
    cleaned = _re.sub(r"[|•\-–—:&]+", " ", raw)
    tokens = [tok.strip() for tok in cleaned.split() if tok.strip()]
    if not tokens:
        return ("30 วันก่อนสอบ", "ย้อนเวลาพลิกชีวิต")

    primary_parts: List[str] = []
    for tok in tokens:
        candidate = " ".join(primary_parts + [tok])
        if primary_parts and (len(candidate) > 16 or len(primary_parts) >= 3):
            break
        primary_parts.append(tok)
    primary = " ".join(primary_parts) or tokens[0][:16]

    rest = tokens[len(primary_parts) :]
    kicker_parts: List[str] = []
    for tok in rest:
        cand = " ".join(kicker_parts + [tok])
        if kicker_parts and (len(cand) > 18 or len(kicker_parts) >= 3):
            break
        kicker_parts.append(tok)
    kicker = " ".join(kicker_parts) if kicker_parts else "เรื่องราวสุดเข้มข้น"
    return (primary, kicker)


def resolve_thumbnail_badge(target_minutes: int = 25, episode_tag: str = "EP.1") -> str:
    """Only use 'เต็มเรื่อง' badge when target_minutes >= 5; otherwise use episode tag (e.g. 'EP.1')."""
    try:
        mins = int(target_minutes)
    except (TypeError, ValueError):
        mins = 1
    if mins >= 5:
        return "เต็มเรื่อง"
    return str(episode_tag or "EP.1").strip() or "EP.1"


def render_thumbnail_jpg(
    page,
    title: str,
    manifest: Dict[str, Any],
    asset_root: Path,
    out_jpg: Path,
    watermark_handle: str = "@mititamnan",
    badge: str = "เต็มเรื่อง",
    subtitle: str = "",
    bg: str = "classroom_day",
    headline: str = "",
) -> Path:
    """Render a high-CTR @lhoplay-style 16:9 thumbnail (_thumb.jpg) with pete + may close-up cutouts."""
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    asset_base_uri = asset_root.resolve().as_uri()
    page.goto(TEMPLATE_PATH.resolve().as_uri(), wait_until="load")

    auto_headline, auto_kicker = derive_thumbnail_headline(title)
    eff_headline = str(headline or "").strip() or auto_headline
    eff_kicker = str(subtitle or "").strip() or auto_kicker
    eff_badge = str(badge or "").strip() or "EP.1"

    def _fallback_bg_rel(bg_id: str) -> str:
        for ext in (".jpg", ".png"):
            if (asset_root / "backgrounds" / f"{bg_id}{ext}").is_file():
                return f"backgrounds/{bg_id}{ext}"
        return f"backgrounds/{bg_id}.jpg"

    bg_rel = next((b["path"] for b in manifest.get("backgrounds", []) if b.get("id") == bg), _fallback_bg_rel(bg))
    char_lookup = {
        c["id"]: {emo: _emotion_rel_path(info) for emo, info in (c.get("emotions") or {}).items()}
        for c in manifest.get("characters", [])
    }
    pete_rel = (char_lookup.get("pete") or {}).get("determined") or "../sprites/m12/pete/determined.png"
    may_rel = (char_lookup.get("may") or {}).get("happy") or "../sprites/m12/may/happy.png"
    preload = [
        f"{asset_base_uri}/{bg_rel}",
        f"{asset_base_uri}/{pete_rel}",
        f"{asset_base_uri}/{may_rel}",
    ]
    _preload_urls_on_page(page, preload)
    wm_payload = _load_mode12_watermark_payload()
    page.evaluate(
        "(cfg) => window.__CUTOUT_STAGE__.init(cfg)",
        {
            "assetBase": asset_base_uri,
            "manifest": manifest,
            "chapter": {"title": "", "shots": []},
            "watermark": watermark_handle,
            "watermarkPayload": wm_payload,
        },
    )
    page.evaluate(
        "(meta) => window.__CUTOUT_STAGE__.renderThumbnail(meta)",
        {
            "title": eff_headline,
            "badge": eff_badge,
            "subtitle": eff_kicker,
            "bg": bg,
            "watermark": watermark_handle,
            "watermarkPayload": wm_payload,
            "hero_primary": {"id": "pete", "emotion": "determined"},
            "hero_secondary": {"id": "may", "emotion": "happy"},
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
    target_minutes: int = 25,
    episode_tag: str = "EP.1",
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
    thumb_badge = resolve_thumbnail_badge(target_minutes=target_minutes, episode_tag=episode_tag)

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

        print(f"🖼️ [Mode 12] Rendering 16:9 Thumbnail (badge={thumb_badge}) -> {thumb_path.name}", flush=True)
        render_thumbnail_jpg(
            page=page,
            title=title,
            manifest=manifest,
            asset_root=asset_root,
            out_jpg=thumb_path,
            watermark_handle=watermark_handle,
            badge=thumb_badge,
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
