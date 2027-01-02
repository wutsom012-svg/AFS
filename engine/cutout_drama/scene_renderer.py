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

import concurrent.futures
import hashlib
import json
import math
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None  # type: ignore[assignment]

from . import ENGINE_DIR

TEMPLATE_PATH = ENGINE_DIR / "template.html"
FPS = 15
DEFAULT_X264_PRESET = "veryfast"
DEFAULT_JPEG_QUALITY = 86
MAX_RENDER_WORKERS = 4
WIDTH = 1920
HEIGHT = 1080


class ShotAssetCache:
    """
    Per-shot / per-episode resized background and sprite cache.
    Avoids redundant PIL disk load + resize on every frame and pre-scales oversized
    Drive PNG/JPG assets once into a fast local cache directory before Chromium preloading.
    """

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._mem_images: Dict[Tuple[str, int, int, str], Any] = {}
        self._disk_paths: Dict[Tuple[str, int, int, str], Path] = {}
        self.hits: int = 0
        self.misses: int = 0

    def get_resized_bg(
        self,
        src_path: Path,
        size: Tuple[int, int] = (WIDTH, HEIGHT),
    ) -> Any:
        """Load & cache an RGB background resized to `size` (no repeated PIL resize per frame)."""
        if Image is None:
            raise RuntimeError("Pillow is required for ShotAssetCache")
        sp = Path(src_path).resolve()
        key = (str(sp), int(size[0]), int(size[1]), "bg")
        cached = self._mem_images.get(key)
        if cached is not None:
            self.hits += 1
            return cached
        self.misses += 1
        with Image.open(sp) as im:
            rgb = im.convert("RGB")
            if rgb.size != (int(size[0]), int(size[1])):
                rgb = rgb.resize((int(size[0]), int(size[1])), Image.LANCZOS)
            else:
                rgb = rgb.copy()
        self._mem_images[key] = rgb
        return rgb

    def get_resized_sprite(
        self,
        src_path: Path,
        max_height: int = 1000,
    ) -> Any:
        """Load & cache an RGBA character/prop sprite scaled proportionally to `<= max_height`."""
        if Image is None:
            raise RuntimeError("Pillow is required for ShotAssetCache")
        sp = Path(src_path).resolve()
        key = (str(sp), 0, int(max_height), "sprite")
        cached = self._mem_images.get(key)
        if cached is not None:
            self.hits += 1
            return cached
        self.misses += 1
        with Image.open(sp) as im:
            rgba = im.convert("RGBA")
            w, h = rgba.size
            if h > int(max_height) and h > 0:
                new_w = max(1, int(round(w * (float(max_height) / float(h)))))
                rgba = rgba.resize((new_w, int(max_height)), Image.LANCZOS)
            else:
                rgba = rgba.copy()
        self._mem_images[key] = rgba
        return rgba

    def ensure_cached_disk_file(
        self,
        src_path: Path,
        *,
        kind: str = "bg",
        max_width: int = WIDTH,
        max_height: int = HEIGHT,
    ) -> Path:
        """
        If `src_path` exceeds target dimensions and `cache_dir` is set, write a pre-sized
        copy once to `cache_dir` and reuse it across all chapters/workers.
        """
        sp = Path(src_path).resolve()
        if self.cache_dir is None or Image is None or not sp.is_file():
            return sp
        key = (str(sp), int(max_width), int(max_height), kind)
        hit = self._disk_paths.get(key)
        if hit is not None and hit.is_file():
            self.hits += 1
            return hit
        self.misses += 1
        try:
            with Image.open(sp) as im:
                w, h = im.size
                if w <= max_width and h <= max_height:
                    self._disk_paths[key] = sp
                    return sp
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha1(f"{sp}|{w}x{h}|{max_width}x{max_height}|{kind}".encode("utf-8")).hexdigest()[:12]
                if kind == "bg":
                    out_p = self.cache_dir / f"bg_{sp.stem}_{digest}.jpg"
                    if not out_p.is_file():
                        rgb = im.convert("RGB").resize((max_width, max_height), Image.LANCZOS)
                        rgb.save(out_p, format="JPEG", quality=90, optimize=True)
                else:
                    scale = min(float(max_width) / float(max(1, w)), float(max_height) / float(max(1, h)))
                    nw = max(1, int(round(w * scale)))
                    nh = max(1, int(round(h * scale)))
                    out_p = self.cache_dir / f"sp_{sp.stem}_{digest}.png"
                    if not out_p.is_file():
                        rgba = im.convert("RGBA").resize((nw, nh), Image.LANCZOS)
                        rgba.save(out_p, format="PNG", optimize=True)
                self._disk_paths[key] = out_p
                return out_p
        except Exception:
            self._disk_paths[key] = sp
            return sp

    def prepare_manifest(self, manifest: Dict[str, Any], asset_root: Path) -> Dict[str, Any]:
        """Return a shallow-copied manifest whose oversized Drive BGs/sprites point to pre-sized cached files."""
        if self.cache_dir is None or Image is None:
            return manifest
        root = Path(asset_root).resolve()
        out = dict(manifest)

        new_bgs: List[Dict[str, Any]] = []
        for b in manifest.get("backgrounds", []) or []:
            if not isinstance(b, dict) or not b.get("path"):
                new_bgs.append(b)
                continue
            b_copy = dict(b)
            src = (root / str(b["path"])).resolve()
            cached = self.ensure_cached_disk_file(src, kind="bg", max_width=WIDTH, max_height=HEIGHT)
            if cached != src:
                b_copy["path"] = os.path.relpath(cached, root).replace("\\", "/")
            new_bgs.append(b_copy)
        out["backgrounds"] = new_bgs

        new_props: List[Dict[str, Any]] = []
        for p in manifest.get("props", []) or []:
            if not isinstance(p, dict) or not p.get("path"):
                new_props.append(p)
                continue
            p_copy = dict(p)
            src = (root / str(p["path"])).resolve()
            cached = self.ensure_cached_disk_file(src, kind="sprite", max_width=900, max_height=900)
            if cached != src:
                p_copy["path"] = os.path.relpath(cached, root).replace("\\", "/")
            new_props.append(p_copy)
        out["props"] = new_props

        new_chars: List[Dict[str, Any]] = []
        for c in manifest.get("characters", []) or []:
            if not isinstance(c, dict):
                new_chars.append(c)
                continue
            c_copy = dict(c)
            emos = dict(c.get("emotions") or {})
            for ek, einfo in list(emos.items()):
                rp = _emotion_rel_path(einfo)
                if not rp:
                    continue
                src = (root / rp).resolve()
                cached = self.ensure_cached_disk_file(src, kind="sprite", max_width=1000, max_height=1050)
                if cached != src:
                    rel_c = os.path.relpath(cached, root).replace("\\", "/")
                    if isinstance(einfo, dict):
                        emos[ek] = dict(einfo, path=rel_c)
                    else:
                        emos[ek] = rel_c
            c_copy["emotions"] = emos
            new_chars.append(c_copy)
        out["characters"] = new_chars
        return out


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
        # Preload every mid-shot emotion sprite, PiP portrait, emotion override, and dynamic per-line prop
        for cue in list(sh.get("lines") or []) + list(sh.get("speaker_cues") or []):
            if not isinstance(cue, dict):
                continue
            cid = str(cue.get("active_speaker") or cue.get("speaker") or "").strip()
            emo = str(cue.get("emotion") or "neutral").strip()
            if cid in char_map:
                urls.add(char_map[cid].get(emo) or char_map[cid].get("neutral", ""))
            ap = str(cue.get("active_prop") or "").strip()
            if ap and ap in prop_map:
                urls.add(prop_map[ap])
            pip_sp = cue.get("pip_speaker")
            if isinstance(pip_sp, dict) and pip_sp.get("id"):
                pid_c = str(pip_sp["id"]).strip()
                p_emo = str(pip_sp.get("emotion") or "neutral").strip()
                if pid_c in char_map:
                    urls.add(char_map[pid_c].get(p_emo) or char_map[pid_c].get("neutral", ""))
            if isinstance(cue.get("emotion_overrides"), dict):
                for ov_cid, ov_emo in cue["emotion_overrides"].items():
                    if ov_cid in char_map:
                        urls.add(char_map[ov_cid].get(str(ov_emo or "neutral")) or char_map[ov_cid].get("neutral", ""))
        prim_p = str(sh.get("primary_prop") or "").strip()
        if prim_p and prim_p in prop_map:
            urls.add(prop_map[prim_p])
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

    def _strip_card_markup(val: Any) -> str:
        s = _re.sub(r"\[[a-zA-Z0-9_]+\|[^\]\n]*\|[^\]\n]*\]\s*", "", str(val or ""))
        s = _re.sub(r"\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?", " ", s)
        return _re.sub(r"\s{2,}", " ", s).strip()

    existing = shot.get("prop_caption")
    if isinstance(existing, dict) and any(_strip_card_markup(existing.get(k)) for k in ("tag", "headline", "subline")):
        return {
            "tag": _strip_card_markup(existing.get("tag")),
            "headline": _strip_card_markup(existing.get("headline")),
            "subline": _strip_card_markup(existing.get("subline")),
        }

    props = [str(p or "").strip().lower() for p in (shot.get("props") or []) if str(p or "").strip()]
    if not props and shot.get("primary_prop"):
        props = [str(shot.get("primary_prop") or "").strip().lower()]
    if not props and shot.get("prop_id"):
        props = [str(shot.get("prop_id") or "").strip().lower()]
    primary_prop = props[0] if props else "exam_score_sheet"
    bg = str(shot.get("bg") or "").strip().lower()
    raw_lines = [
        _strip_card_markup(ln.get("display_text") or ln.get("text"))
        for ln in (shot.get("lines") or [])
        if isinstance(ln, dict) and _strip_card_markup(ln.get("display_text") or ln.get("text"))
    ]
    combined = " ".join(raw_lines).strip() or _strip_card_markup(shot.get("narration"))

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


def prepare_stage_chapter_payload(
    chapter_timeline: Dict[str, Any],
    *,
    visual_plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Ensure every shot passed into `template.html` has an explicit per-line `speaker_cues`
    timeline (`active_speaker`, `type`, `emotion`, `framing`, `emotion_fx`, `start_sec`, `end_sec`)
    plus optional AI Visual Director choreography (`active_prop`, `character_events`, `exited_chars`,
    `pip_speaker`, `emotion_overrides`, `camera_motion`, `suppress_calendar_svg`), and dynamic
    per-shot `prop_caption` metadata for `prop_closeup` shots.
    """
    if visual_plan:
        from .visual_director import apply_visual_plan_to_chapter

        chapter_timeline = apply_visual_plan_to_chapter(chapter_timeline, visual_plan)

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
    preset: str = DEFAULT_X264_PRESET,
) -> List[str]:
    """
    Build the optimized Mode 12 2.5D animation H.264/AAC FFmpeg encode command:
    `-c:v libx264 -crf 24 -preset veryfast -maxrate 1400k -bufsize 2800k -pix_fmt yuv420p -movflags +faststart`
    achieves 3-5x faster renders at 15fps while keeping a 3–4 min 1080p episode crisp under ~22–34 MB
    (cleanly passing `qc_gate.py`, 38 MB GAS upload limit, and 50 MB Telegram video limit).
    """
    eff_preset = str(preset or DEFAULT_X264_PRESET).strip() or DEFAULT_X264_PRESET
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
        eff_preset,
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


def build_video_chunk_ffmpeg_cmd(
    out_mp4: Path,
    *,
    fps: int = FPS,
    preset: str = DEFAULT_X264_PRESET,
) -> List[str]:
    """Build video-only H.264 FFmpeg command for parallel frame-range chunk workers."""
    eff_preset = str(preset or DEFAULT_X264_PRESET).strip() or DEFAULT_X264_PRESET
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
        "-an",
        "-c:v",
        "libx264",
        "-crf",
        "24",
        "-preset",
        eff_preset,
        "-maxrate",
        "1400k",
        "-bufsize",
        "2800k",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]


def resolve_render_workers(
    chapter_count: int,
    shot_count: int = 0,
    requested_workers: Optional[int] = None,
    *,
    max_cap: int = MAX_RENDER_WORKERS,
) -> int:
    """
    Resolve safe parallel worker count (1..4 vCPUs) with automatic single-process
    fallback when `requested_workers == 1` or when shot/chapter work is tiny.
    """
    cap = max(1, min(int(max_cap), os.cpu_count() or 1))
    if requested_workers is not None:
        try:
            req = int(requested_workers)
        except (TypeError, ValueError):
            req = cap
        if req <= 1:
            return 1
        cap = min(cap, req)
    else:
        env_w = str(os.getenv("MODE12_RENDER_WORKERS", "")).strip()
        if env_w:
            try:
                req = int(env_w)
                if req <= 1:
                    return 1
                cap = min(cap, req)
            except ValueError:
                pass

    if chapter_count >= 2:
        return max(1, min(cap, chapter_count))
    if chapter_count == 1 and shot_count >= 3:
        return max(1, min(cap, shot_count))
    return 1


def split_chapter_frame_ranges(total_frames: int, workers: int) -> List[Tuple[int, int]]:
    """Split `[0, total_frames)` into contiguous non-empty `(start_frame, end_frame)` ranges."""
    n = max(1, int(total_frames))
    w = max(1, min(int(workers), n))
    if w == 1 or n < 30:
        return [(0, n)]
    base, rem = divmod(n, w)
    ranges: List[Tuple[int, int]] = []
    cur = 0
    for i in range(w):
        sz = base + (1 if i < rem else 0)
        if sz > 0:
            ranges.append((cur, cur + sz))
            cur += sz
    return ranges


def _format_srt_timestamp(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000.0)))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_episode_srt(chapter_timelines: List[Dict[str, Any]], out_srt: Path) -> Path:
    """
    Emit a valid, non-overlapping episode `.srt` file strictly using clean `display_text`
    (preserving `38/100`, `TGAT`, `A-Level` — never phonetic TTS strings) aligned to each
    synthesized line's real cumulative timestamp.
    """
    blocks: List[str] = []
    cue_no = 0
    ch_offset = 0.0
    last_end = 0.0

    for ch in chapter_timelines or []:
        for sh in ch.get("shots") or []:
            for sub in sh.get("subtitles") or []:
                if not isinstance(sub, dict):
                    continue
                txt = str(sub.get("display_text") or sub.get("text") or "").strip()
                if not txt:
                    continue
                st = max(last_end, ch_offset + float(sub.get("start_sec", 0.0)))
                en = ch_offset + float(sub.get("end_sec", st + 0.5))
                if en <= st:
                    en = st + 0.25
                cue_no += 1
                blocks.append(
                    f"{cue_no}\n"
                    f"{_format_srt_timestamp(st)} --> {_format_srt_timestamp(en)}\n"
                    f"{txt}\n"
                )
                last_end = en
        ch_offset += float(ch.get("duration_sec", 0.0))

    out_srt.parent.mkdir(parents=True, exist_ok=True)
    out_srt.write_text("\n".join(blocks), encoding="utf-8")
    return out_srt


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
    *,
    visual_plan: Optional[Dict[str, Any]] = None,
    preset: str = DEFAULT_X264_PRESET,
    jpeg_quality: int = DEFAULT_JPEG_QUALITY,
    reuse_page: bool = False,
) -> Path:
    """Render one chapter deterministically at `fps` into a self-contained H.264/AAC MP4."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    asset_base_uri = asset_root.resolve().as_uri()
    stage_chapter = prepare_stage_chapter_payload(chapter_timeline, visual_plan=visual_plan)
    duration_sec = float(stage_chapter["duration_sec"])
    total_frames = max(1, int(math.ceil(duration_sec * fps)))
    audio_wav = Path(stage_chapter["audio_wav"])

    wm_payload = _load_mode12_watermark_payload()
    if not reuse_page:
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

    ffmpeg_cmd = build_chapter_ffmpeg_cmd(audio_wav=audio_wav, out_mp4=out_mp4, fps=fps, preset=preset)
    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for frame_idx in range(total_frames):
            t_sec = frame_idx / float(fps)
            page.evaluate("(t) => window.__CUTOUT_STAGE__.seek(t)", t_sec)
            jpg_bytes = page.screenshot(type="jpeg", quality=int(jpeg_quality))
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


def _render_chapter_worker(task: Dict[str, Any]) -> str:
    """Top-level picklable worker rendering 1 chapter MP4 inside its own Playwright Chromium instance."""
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
        try:
            out_p = render_chapter_mp4(
                page=page,
                chapter_timeline=task["chapter_timeline"],
                manifest=task["manifest"],
                asset_root=Path(task["asset_root"]),
                out_mp4=Path(task["out_mp4"]),
                watermark_handle=str(task["watermark_handle"]),
                fps=int(task["fps"]),
                visual_plan=task.get("visual_plan"),
                preset=str(task.get("preset") or DEFAULT_X264_PRESET),
                jpeg_quality=int(task.get("jpeg_quality") or DEFAULT_JPEG_QUALITY),
            )
            return str(out_p)
        finally:
            browser.close()


def _render_frame_chunk_worker(task: Dict[str, Any]) -> str:
    """Top-level picklable worker rendering a contiguous `[start_frame, end_frame)` video chunk."""
    stage_chapter = task["stage_chapter"]
    manifest = task["manifest"]
    asset_root = Path(task["asset_root"])
    out_mp4 = Path(task["out_mp4"])
    fps = int(task["fps"])
    preset = str(task.get("preset") or DEFAULT_X264_PRESET)
    jpeg_quality = int(task.get("jpeg_quality") or DEFAULT_JPEG_QUALITY)
    start_frame = int(task["start_frame"])
    end_frame = int(task["end_frame"])
    watermark_handle = str(task["watermark_handle"])

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    asset_base_uri = asset_root.resolve().as_uri()
    wm_payload = _load_mode12_watermark_payload()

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
        try:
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
            ffmpeg_cmd = build_video_chunk_ffmpeg_cmd(out_mp4=out_mp4, fps=fps, preset=preset)
            proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)
            assert proc.stdin is not None
            try:
                for frame_idx in range(start_frame, end_frame):
                    t_sec = frame_idx / float(fps)
                    page.evaluate("(t) => window.__CUTOUT_STAGE__.seek(t)", t_sec)
                    jpg_bytes = page.screenshot(type="jpeg", quality=jpeg_quality)
                    proc.stdin.write(jpg_bytes)
                proc.stdin.close()
                rc = proc.wait()
                if rc != 0:
                    raise RuntimeError(f"FFmpeg chunk [{start_frame}:{end_frame}) failed with exit code {rc}")
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                raise
            return str(out_mp4)
        finally:
            browser.close()


def _concat_video_chunks_with_audio(
    chunk_mp4s: List[Path],
    audio_wav: Path,
    out_mp4: Path,
    work_dir: Path,
) -> Path:
    """Losslessly join video-only H.264 chunks and mux the continuous chapter WAV audio."""
    concat_list = Path(work_dir) / f"{out_mp4.stem}_chunks.txt"
    lines = []
    for p in chunk_mp4s:
        escaped = str(Path(p).resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")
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
        str(concat_list),
        "-i",
        str(audio_wav),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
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
    subprocess.run(cmd, check=True)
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
    *,
    visual_plan: Optional[Dict[str, Any]] = None,
    max_workers: Optional[int] = None,
    preset: str = DEFAULT_X264_PRESET,
) -> Dict[str, Any]:
    """
    Render all chapters (parallelized across up to 4 vCPUs via `ProcessPoolExecutor` with
    cached resized assets & safe single-process fallback), concatenate losslessly via
    `ffmpeg -c copy`, render 16:9 thumbnail, and emit `.srt`, YouTube chapters & metadata.
    """
    out = Path(output_dir)
    chapters_dir = out / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    # Pre-scale & cache any oversized backgrounds/sprites ONCE before launching Chromium workers
    asset_cache = ShotAssetCache(cache_dir=out / "_asset_cache")
    cached_manifest = asset_cache.prepare_manifest(manifest, asset_root)

    total_shots = sum(len(ch.get("shots") or []) for ch in chapter_timelines)
    workers = resolve_render_workers(
        chapter_count=len(chapter_timelines),
        shot_count=total_shots,
        requested_workers=max_workers,
    )

    chapter_mp4s: List[Path] = []
    thumb_path = out / f"{slug}_thumb.jpg"
    thumb_badge = resolve_thumbnail_badge(target_minutes=target_minutes, episode_tag=episode_tag)
    used_parallel = False

    if workers > 1 and len(chapter_timelines) >= 2:
        try:
            print(
                f"⚡ [Mode 12 Parallel Render] Rendering {len(chapter_timelines)} chapters across {workers} vCPUs "
                f"(@ {fps}fps, preset={preset})",
                flush=True,
            )
            tasks = [
                {
                    "chapter_timeline": ch,
                    "manifest": cached_manifest,
                    "asset_root": str(asset_root),
                    "out_mp4": str(chapters_dir / f"ch{int(ch['chapter_id']):02d}.mp4"),
                    "watermark_handle": watermark_handle,
                    "fps": fps,
                    "visual_plan": visual_plan,
                    "preset": preset,
                    "jpeg_quality": DEFAULT_JPEG_QUALITY,
                }
                for ch in chapter_timelines
            ]
            with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
                rendered_paths = list(pool.map(_render_chapter_worker, tasks))
            chapter_mp4s = [Path(p) for p in rendered_paths]
            used_parallel = True
        except Exception as ex:
            print(f"⚠️ [Mode 12 Parallel Render] Falling back to single-process: {str(ex)[:90]}", flush=True)
            chapter_mp4s = []
            used_parallel = False
    elif workers > 1 and len(chapter_timelines) == 1:
        ch = chapter_timelines[0]
        stage_chapter = prepare_stage_chapter_payload(ch, visual_plan=visual_plan)
        total_frames = max(1, int(math.ceil(float(stage_chapter["duration_sec"]) * fps)))
        ranges = split_chapter_frame_ranges(total_frames, workers)
        if len(ranges) > 1:
            try:
                ch_id = int(ch["chapter_id"])
                ch_mp4 = chapters_dir / f"ch{ch_id:02d}.mp4"
                print(
                    f"⚡ [Mode 12 Parallel Render] Rendering Chapter {ch_id} ({total_frames} frames @ {fps}fps, "
                    f"preset={preset}) across {len(ranges)} vCPUs",
                    flush=True,
                )
                chunk_tasks = [
                    {
                        "stage_chapter": stage_chapter,
                        "manifest": cached_manifest,
                        "asset_root": str(asset_root),
                        "out_mp4": str(chapters_dir / f"ch{ch_id:02d}_part{idx:02d}.mp4"),
                        "watermark_handle": watermark_handle,
                        "fps": fps,
                        "preset": preset,
                        "jpeg_quality": DEFAULT_JPEG_QUALITY,
                        "start_frame": s_f,
                        "end_frame": e_f,
                    }
                    for idx, (s_f, e_f) in enumerate(ranges)
                ]
                with concurrent.futures.ProcessPoolExecutor(max_workers=len(ranges)) as pool:
                    chunk_paths = [Path(p) for p in pool.map(_render_frame_chunk_worker, chunk_tasks)]
                _concat_video_chunks_with_audio(chunk_paths, Path(stage_chapter["audio_wav"]), ch_mp4, chapters_dir)
                chapter_mp4s = [ch_mp4]
                used_parallel = True
            except Exception as ex:
                print(f"⚠️ [Mode 12 Parallel Chunk Render] Falling back to single-process: {str(ex)[:90]}", flush=True)
                chapter_mp4s = []
                used_parallel = False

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

        if not used_parallel:
            page_loaded = False
            for ch in chapter_timelines:
                ch_id = int(ch["chapter_id"])
                ch_mp4 = chapters_dir / f"ch{ch_id:02d}.mp4"
                print(
                    f"🎬 [Mode 12] Rendering Chapter {ch_id}/{len(chapter_timelines)} "
                    f"({ch['duration_sec']:.1f}s @ {fps}fps, preset={preset}) -> {ch_mp4.name}",
                    flush=True,
                )
                render_chapter_mp4(
                    page=page,
                    chapter_timeline=ch,
                    manifest=cached_manifest,
                    asset_root=asset_root,
                    out_mp4=ch_mp4,
                    watermark_handle=watermark_handle,
                    fps=fps,
                    visual_plan=visual_plan,
                    preset=preset,
                    reuse_page=page_loaded,
                )
                page_loaded = True
                chapter_mp4s.append(ch_mp4)

        print(f"🖼️ [Mode 12] Rendering 16:9 Thumbnail (badge={thumb_badge}) -> {thumb_path.name}", flush=True)
        render_thumbnail_jpg(
            page=page,
            title=title,
            manifest=cached_manifest,
            asset_root=asset_root,
            out_jpg=thumb_path,
            watermark_handle=watermark_handle,
            badge=thumb_badge,
        )
        browser.close()

    final_mp4 = out / f"{slug}.mp4"
    print(f"🔗 [Mode 12] Lossless concat ({len(chapter_mp4s)} chapters) -> {final_mp4.name}", flush=True)
    concat_chapters_lossless(chapter_mp4s, final_mp4, chapters_dir)

    srt_path = out / f"{slug}.srt"
    write_episode_srt(chapter_timelines, srt_path)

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
        "srt_path": str(srt_path),
        "duration_sec": total_dur,
        "resolution": f"{WIDTH}x{HEIGHT}",
        "fps": fps,
        "x264_preset": preset,
        "render_workers": workers if used_parallel else 1,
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
        "srt_path": str(srt_path),
        "chapters_txt": str(chapters_txt),
        "youtube_meta_json": str(meta_path),
        "chapter_mp4s": [str(p) for p in chapter_mp4s],
        "duration_sec": total_dur,
        "fps": fps,
        "x264_preset": preset,
        "render_workers": workers if used_parallel else 1,
        "asset_cache_stats": {"hits": asset_cache.hits, "misses": asset_cache.misses},
    }
