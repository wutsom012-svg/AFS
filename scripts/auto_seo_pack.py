#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""3-platform SEO metadata and caption generator using Gemini Free keys (`gemini-2.5-flash`).

Generates:
  - `<episode>_meta.json`
  - `<episode>_caption.txt`

Platforms covered:
  - YouTube: 3 high-CTR titles (<=65 chars), description (2-line intro + timestamps + reference + 5 hashtags), pinned comment
  - TikTok: 1-2 line comment-inviting caption + 5 hashtags
  - Facebook: share-worthy caption + 5 hashtags

If no free Gemini API key is available or the API call fails, falls back gracefully to
title-based metadata without raising or breaking the pipeline.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from gemini_client import (  # noqa: E402
    generate_content_with_rotation,
    get_free_gemini_keys,
    parse_json_lenient,
)

SEO_GEMINI_MODEL = "gemini-3.8-flash"
SEO_GEMINI_MODELS: Tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
    "gemini-4-helium",
    "gemini-2.5-flash",
    "gemini-flash-latest",
)
YOUTUBE_TITLE_MAX_LEN = 65
HASHTAG_COUNT = 5

_DEFAULT_HASHTAGS: Tuple[str, ...] = (
    "#เรื่องเล่า",
    "#ความรู้",
    "#สารคดี",
    "#คลิปน่าดู",
    "#แชร์ต่อได้ความรู้",
)

_MODE_HASHTAGS: Dict[str, Tuple[str, ...]] = {
    "01": ("#ลูกถามแม่ตอบ", "#หนังสือเสียง", "#ธรรมะ", "#ข้อคิดชีวิต", "#พระไตรปิฎก"),
    "02": ("#พระไตรปิฎก", "#สารคดีธรรมะ", "#พุทธศาสนา", "#SuttaCentral", "#ธรรมะ"),
    "03": ("#ประวัติศาสตร์", "#สารคดีประวัติศาสตร์", "#เรื่องเล่าในอดีต", "#ความรู้", "#History"),
    "05": ("#จิตวิทยา", "#เรื่องรอบตัว", "#2Dแอนิเมชัน", "#ความรู้รอบตัว", "#Shorts"),
    "07": ("#นิทาน2D", "#Shadian", "#เล่าเรื่องสั้น", "#แอนิเมชัน", "#Shorts"),
    "08": ("#ASMR", "#เกมฟิสิกส์", "#Satisfying", "#คลิปเพลินๆ", "#Shorts"),
    "09": ("#อนิเมะ", "#ตำนานลึกลับ", "#เรื่องลึกลับ", "#เล่าเรื่อง", "#Anime"),
    "92": ("#รวมคลิป", "#ฟังยาวๆ", "#สารคดี", "#เรื่องเล่า", "#ความรู้"),
}


def _clean_thai_punctuation(text: Any) -> str:
    """Collapse stacked `?`/`!` marks per AGENTS.md and normalize inline spacing."""
    s = str(text or "").strip()
    s = re.sub(r"[?？]{2,}", "?", s)
    s = re.sub(r"[!！]{2,}", "!", s)
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def _format_ts(seconds: float) -> str:
    sec = max(0, int(round(float(seconds))))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _parse_srt_time(ts_str: str) -> float:
    m = re.match(r"^\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*$", str(ts_str or ""))
    if not m:
        return 0.0
    h, mi, s, ms = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4).ljust(3, "0")
    return h * 3600 + mi * 60 + s + int(ms) / 1000.0


def parse_srt(srt_text: str) -> List[Dict[str, Any]]:
    """Parse SRT subtitle text into a list of cue dictionaries."""
    blocks = re.split(r"\r?\n\s*\r?\n", str(srt_text or "").strip())
    entries: List[Dict[str, Any]] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_idx = -1
        for i, ln in enumerate(lines[:3]):
            if "-->" in ln:
                ts_idx = i
                break
        if ts_idx == -1:
            continue
        left, right = lines[ts_idx].split("-->", 1)
        start_sec = _parse_srt_time(left)
        end_sec = _parse_srt_time(right)
        idx_num = len(entries) + 1
        if ts_idx > 0 and lines[0].isdigit():
            idx_num = int(lines[0])
        text = " ".join(lines[ts_idx + 1 :]).strip()
        if not text:
            continue
        entries.append(
            {
                "index": idx_num,
                "start_sec": start_sec,
                "end_sec": end_sec,
                "start_ts": _format_ts(start_sec),
                "text": text,
            }
        )
    return entries


def build_timestamps_from_srt(
    entries: Sequence[Dict[str, Any]],
    max_points: int = 6,
) -> List[str]:
    """Generate evenly spaced chapter timestamps starting at `00:00` from parsed SRT entries."""
    if not entries:
        return []
    cap = max(1, int(max_points))
    n = len(entries)
    if n <= cap:
        chosen = list(range(n))
    else:
        chosen = sorted(
            {int(round(i * (n - 1) / float(cap - 1))) for i in range(cap)}
        )

    out: List[str] = []
    seen_ts = set()
    for pos, idx in enumerate(chosen):
        item = entries[idx]
        ts = "00:00" if pos == 0 else _format_ts(float(item.get("start_sec", 0.0)))
        if ts in seen_ts:
            continue
        seen_ts.add(ts)
        snippet = _clean_thai_punctuation(item.get("text", ""))
        snippet = snippet[:38].rstrip(" ,.;:-")
        if not snippet:
            snippet = "เปิดเรื่อง" if pos == 0 else f"ช่วงที่ {pos + 1}"
        out.append(f"{ts} {snippet}")
    return out


def load_episode_content(
    script_path: Optional[Union[str, Path]] = None,
    srt_path: Optional[Union[str, Path]] = None,
    script_text: str = "",
) -> Dict[str, Any]:
    """Read episode script/storyboard JSON and optional SRT into normalized context dict."""
    parts: List[str] = []
    title_hint = ""
    reference_hint = ""
    srt_entries: List[Dict[str, Any]] = []

    if script_text and str(script_text).strip():
        parts.append(str(script_text).strip())

    if script_path is not None and Path(script_path).is_file():
        sp = Path(script_path)
        raw = sp.read_text(encoding="utf-8")
        if sp.suffix.lower() == ".json":
            try:
                data = json.loads(raw)
            except Exception:
                data = None
            if isinstance(data, dict):
                title_hint = str(data.get("title") or data.get("episode_title") or "").strip()
                reference_hint = str(
                    data.get("sutta_ref") or data.get("reference") or data.get("source") or ""
                ).strip()
                for key in ("narration", "script", "summary", "body"):
                    val = data.get(key)
                    if isinstance(val, str) and val.strip():
                        parts.append(val.strip())
                scenes = data.get("scenes") or data.get("segments") or []
                if isinstance(scenes, list):
                    for sc in scenes:
                        if isinstance(sc, dict):
                            nar = str(sc.get("narration") or sc.get("text") or "").strip()
                            if nar:
                                parts.append(nar)
                        elif isinstance(sc, str) and sc.strip():
                            parts.append(sc.strip())
            elif raw.strip():
                parts.append(raw.strip())
        elif raw.strip():
            parts.append(raw.strip())

    if srt_path is not None and Path(srt_path).is_file():
        srt_raw = Path(srt_path).read_text(encoding="utf-8")
        srt_entries = parse_srt(srt_raw)
        if srt_entries:
            parts.append("\n".join(e["text"] for e in srt_entries))

    srt_timestamps = build_timestamps_from_srt(srt_entries, max_points=6)
    combined_text = "\n".join(p for p in parts if p.strip()).strip()
    return {
        "text": combined_text,
        "title_hint": title_hint,
        "reference_hint": reference_hint,
        "srt_entries": srt_entries,
        "srt_timestamps": srt_timestamps,
    }


def _mode_hashtag_pool(mode: str) -> Tuple[str, ...]:
    raw = str(mode or "").strip()
    if raw.isdigit() and len(raw) == 1:
        raw = raw.zfill(2)
    return _MODE_HASHTAGS.get(raw, _DEFAULT_HASHTAGS)


def _normalize_hashtags(raw_tags: Any, mode: str = "", count: int = HASHTAG_COUNT) -> List[str]:
    if isinstance(raw_tags, str):
        tokens = re.findall(r"#[^\s#,;]+|[^\s#,;]+", raw_tags)
    elif isinstance(raw_tags, list):
        tokens = [str(t or "") for t in raw_tags]
    else:
        tokens = []

    out: List[str] = []
    seen = set()
    for tok in tokens:
        tag = re.sub(r"\s+", "", _clean_thai_punctuation(tok)).strip(",.;")
        tag = re.sub(r"^#+", "", tag)
        if not tag:
            continue
        formatted = f"#{tag}"
        low = formatted.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(formatted)
        if len(out) >= count:
            return out

    for fallback_tag in (*_mode_hashtag_pool(mode), *_DEFAULT_HASHTAGS):
        low = fallback_tag.lower()
        if low not in seen:
            seen.add(low)
            out.append(fallback_tag)
            if len(out) >= count:
                break
    return out[:count]


def _clamp_title(text: str, max_len: int = YOUTUBE_TITLE_MAX_LEN) -> str:
    clean = _clean_thai_punctuation(text)
    if len(clean) <= max_len:
        return clean
    trimmed = clean[:max_len].rstrip()
    if " " in trimmed and trimmed.rfind(" ") >= max_len // 2:
        trimmed = trimmed.rsplit(" ", 1)[0].rstrip()
    return trimmed[:max_len].rstrip(" ,.;:-")


def _normalize_yt_titles(raw_titles: Any, episode: str, title: str) -> List[str]:
    items = raw_titles if isinstance(raw_titles, list) else ([raw_titles] if raw_titles else [])
    base_title = _clean_thai_punctuation(title or episode)
    ep_tag = _clean_thai_punctuation(episode)

    out: List[str] = []
    seen = set()
    for cand in items:
        clamped = _clamp_title(str(cand or ""), YOUTUBE_TITLE_MAX_LEN)
        if clamped and clamped.lower() not in seen:
            seen.add(clamped.lower())
            out.append(clamped)
            if len(out) >= 3:
                return out

    fallback_variants = [
        f"{ep_tag} | {base_title}" if ep_tag and ep_tag.lower() not in base_title.lower() else base_title,
        f"สรุปประเด็นสำคัญ {base_title}",
        f"{base_title} (ฉบับเข้าใจง่าย)",
        f"{ep_tag} สรุปเรื่องราวที่น่าสนใจ" if ep_tag else f"เรื่องราวของ {base_title}",
    ]
    for cand in fallback_variants:
        clamped = _clamp_title(cand, YOUTUBE_TITLE_MAX_LEN)
        if clamped and clamped.lower() not in seen:
            seen.add(clamped.lower())
            out.append(clamped)
            if len(out) >= 3:
                break
    while len(out) < 3:
        pad = _clamp_title(f"{base_title} #{len(out) + 1}", YOUTUBE_TITLE_MAX_LEN)
        out.append(pad)
    return out[:3]


def _normalize_two_lines(raw_intro: Any, episode: str, title: str) -> str:
    if isinstance(raw_intro, list):
        lines = [_clean_thai_punctuation(x) for x in raw_intro if _clean_thai_punctuation(x)]
    else:
        lines = [_clean_thai_punctuation(x) for x in str(raw_intro or "").splitlines() if _clean_thai_punctuation(x)]

    base_title = _clean_thai_punctuation(title or episode)
    ep_tag = _clean_thai_punctuation(episode)
    default_line1 = f"สรุปเนื้อหาสำคัญตอน {ep_tag}: {base_title}" if ep_tag and ep_tag not in base_title else f"เจาะลึกเรื่องราว: {base_title}"
    default_line2 = "ฟังจบแล้วได้มุมมองใหม่ พร้อมแชร์และชวนพูดคุยในคอมเมนต์"

    if not lines:
        return f"{default_line1}\n{default_line2}"
    if len(lines) == 1:
        return f"{lines[0]}\n{default_line2}"
    return "\n".join(lines[:2])


def _normalize_timestamps(
    raw_ts: Any,
    srt_timestamps: Sequence[str] = (),
) -> List[str]:
    if isinstance(raw_ts, list):
        items = [_clean_thai_punctuation(x) for x in raw_ts if _clean_thai_punctuation(x)]
    elif isinstance(raw_ts, str):
        items = [_clean_thai_punctuation(x) for x in raw_ts.splitlines() if _clean_thai_punctuation(x)]
    else:
        items = []

    if not items and srt_timestamps:
        items = [_clean_thai_punctuation(x) for x in srt_timestamps if _clean_thai_punctuation(x)]

    if not items:
        return ["00:00 เปิดเรื่อง", "01:00 เนื้อหาหลัก", "02:30 บทสรุป"]

    has_zero = any(re.match(r"^(?:00:)?00:00\b", ln) for ln in items)
    if not has_zero:
        items.insert(0, "00:00 เปิดเรื่อง")
    return items


def _clamp_max_lines(raw_text: Any, fallback_text: str, max_lines: int = 2) -> str:
    lines = [_clean_thai_punctuation(x) for x in str(raw_text or "").splitlines() if _clean_thai_punctuation(x)]
    if not lines:
        lines = [_clean_thai_punctuation(x) for x in fallback_text.splitlines() if _clean_thai_punctuation(x)]
    return "\n".join(lines[: max(1, max_lines)])


def normalize_seo_pack(
    raw: Any,
    *,
    episode: str,
    title: str,
    mode: str = "",
    srt_timestamps: Sequence[str] = (),
    reference: str = "",
    source: str = f"gemini:{SEO_GEMINI_MODEL}",
    model: str = SEO_GEMINI_MODEL,
) -> Dict[str, Any]:
    """Validate and coerce raw SEO JSON into the strict 3-platform contract."""
    data = raw if isinstance(raw, dict) else {}
    yt_raw = data.get("youtube") if isinstance(data.get("youtube"), dict) else {}
    tt_raw = data.get("tiktok") if isinstance(data.get("tiktok"), dict) else {}
    fb_raw = data.get("facebook") if isinstance(data.get("facebook"), dict) else {}

    clean_title = _clean_thai_punctuation(title or episode)
    clean_ep = _clean_thai_punctuation(episode)

    yt_titles = _normalize_yt_titles(yt_raw.get("titles"), clean_ep, clean_title)
    yt_intro = _normalize_two_lines(yt_raw.get("description_intro"), clean_ep, clean_title)
    yt_timestamps = _normalize_timestamps(yt_raw.get("timestamps"), srt_timestamps=srt_timestamps)
    yt_ref = _clean_thai_punctuation(
        yt_raw.get("reference") or reference or f"บันทึกเนื้อหาตอน {clean_ep or clean_title}"
    )
    yt_hashtags = _normalize_hashtags(yt_raw.get("hashtags"), mode=mode, count=HASHTAG_COUNT)
    yt_description = (
        f"{yt_intro}\n\n"
        f"Timestamps:\n" + "\n".join(yt_timestamps) + "\n\n"
        f"แหล่งอ้างอิง:\n{yt_ref}\n\n"
        + " ".join(yt_hashtags)
    )
    yt_pinned = _clean_thai_punctuation(
        yt_raw.get("pinned_comment")
        or f"ฟังตอน {clean_title} จบแล้ว ชอบช่วงไหนที่สุด หรืออยากให้เจาะลึกตอนต่อไปเรื่องอะไร คอมเมนต์คุยกันได้เลยครับ"
    )

    def _strip_inline_hashtags(raw_txt: Any) -> str:
        lines: List[str] = []
        for ln in str(raw_txt or "").splitlines():
            cleaned_ln = re.sub(r"#[^\s#]+", "", ln)
            cleaned_ln = re.sub(r"[ \t]{2,}", " ", cleaned_ln).strip()
            if cleaned_ln:
                lines.append(cleaned_ln)
        return "\n".join(lines).strip()

    tt_default = (
        f"{clean_title} สรุปสั้นๆ ฟังแล้วสะดุดใจไหม\n"
        "คุณคิดอย่างไรกับเรื่องนี้ พิมพ์บอกกันในคอมเมนต์"
    )
    tt_caption = _clamp_max_lines(_strip_inline_hashtags(tt_raw.get("caption")), tt_default, max_lines=2)
    tt_hashtags = _normalize_hashtags(tt_raw.get("hashtags"), mode=mode, count=HASHTAG_COUNT)
    tt_full_text = f"{tt_caption}\n\n" + " ".join(tt_hashtags)

    fb_default = (
        f"ชวนดูและอ่านสรุปตอน {clean_ep}: {clean_title}\n"
        "ถ้ามองว่าเรื่องนี้มีประโยชน์ กดแชร์เก็บไว้ดูหรือส่งต่อให้คนที่คุณห่วงใยได้เลยครับ"
    )
    fb_caption = _clamp_max_lines(_strip_inline_hashtags(fb_raw.get("caption")), fb_default, max_lines=4)
    fb_hashtags = _normalize_hashtags(fb_raw.get("hashtags"), mode=mode, count=HASHTAG_COUNT)
    fb_full_text = f"{fb_caption}\n\n" + " ".join(fb_hashtags)

    return {
        "episode": clean_ep,
        "title": clean_title,
        "mode": str(mode or "").strip(),
        "source": source,
        "model": model,
        "thumbnail_hook": _clean_thai_punctuation(data.get("thumbnail_hook") or yt_raw.get("thumbnail_hook") or ""),
        "youtube": {
            "titles": yt_titles,
            "description_intro": yt_intro,
            "timestamps": yt_timestamps,
            "reference": yt_ref,
            "hashtags": yt_hashtags,
            "description": yt_description,
            "pinned_comment": yt_pinned,
        },
        "tiktok": {
            "caption": tt_caption,
            "hashtags": tt_hashtags,
            "full_text": tt_full_text,
        },
        "facebook": {
            "caption": fb_caption,
            "hashtags": fb_hashtags,
            "full_text": fb_full_text,
        },
    }


def build_fallback_seo_pack(
    episode: str,
    title: str,
    *,
    mode: str = "",
    srt_timestamps: Sequence[str] = (),
    reference: str = "",
    reason: str = "",
) -> Dict[str, Any]:
    """Build deterministic title-based 3-platform metadata when Gemini is unavailable or fails."""
    pack = normalize_seo_pack(
        {},
        episode=episode,
        title=title,
        mode=mode,
        srt_timestamps=srt_timestamps,
        reference=reference,
        source="fallback",
        model="",
    )
    if reason:
        pack["fallback_reason"] = str(reason)[:160]
    return pack


def build_seo_prompt(
    episode: str,
    title: str,
    content_text: str,
    *,
    mode: str = "",
    srt_timestamps: Sequence[str] = (),
    reference: str = "",
) -> str:
    """Build a strict JSON prompt for `gemini-2.5-flash` to generate 3-platform Thai SEO copy."""
    ts_block = "\n".join(srt_timestamps) if srt_timestamps else "(ไม่มี SRT — สร้าง Timestamps คร่าวๆ เริ่มที่ 00:00)"
    ref_line = reference or "(สรุปจากเนื้อหาตอน)"
    snippet = str(content_text or "").strip()[:12000]
    return (
        "คุณคือผู้เชี่ยวชาญด้าน YouTube/TikTok/Facebook SEO ภาษาไทย\n"
        "จงอ่านสคริปต์และข้อมูลตอนต่อไปนี้ แล้วสร้างชุดแคปชันและ SEO ครบ 3 แพลตฟอร์มเป็น JSON เท่านั้น\n"
        "กฎสำคัญ:\n"
        "- ห้ามใส่เครื่องหมาย ? หรือ ! ซ้อนกัน (เช่น ?? หรือ !!)\n"
        "- ใช้ภาษาพูดไทยธรรมชาติ อ่านง่าย น่าเชื่อถือ ไม่คลิกเบตเกินจริง\n"
        "- youtube.titles ต้องมี 3 ตัวเลือก และแต่ละชื่อต้องยาวไม่เกิน 65 ตัวอักษร\n"
        "- youtube.description_intro ต้องมี 2 บรรทัดกระชับ\n"
        "- youtube.timestamps ต้องเริ่มที่ 00:00\n"
        "- hashtags ของทั้ง YouTube, TikTok, Facebook ต้องมีแพลตฟอร์มละ 5 แฮชแท็ก (ขึ้นต้นด้วย # ไม่มีเว้นวรรค)\n"
        "- tiktok.caption สั้น 1-2 บรรทัด ชวนคอมเมนต์\n"
        "- facebook.caption ชวนแชร์อย่างเป็นธรรมชาติ\n\n"
        f"โหมดช่อง: {mode or '-'}\n"
        f"รหัสตอน: {episode}\n"
        f"ชื่อตอน: {title}\n"
        f"แหล่งอ้างอิงเบื้องต้น: {ref_line}\n"
        f"Timestamps จาก SRT:\n{ts_block}\n\n"
        f"เนื้อหาสคริปต์/SRT:\n{snippet}\n\n"
        "ตอบกลับเป็น JSON รูปแบบนี้เท่านั้น:\n"
        "{\n"
        '  "thumbnail_hook": "พาดหัวปกคลิปภาษาไทยสั้นทรงพลัง 2-3 คำ ไม่เกิน 16 ตัวอักษร เช่น แรกตรัสรู้, ต้นตอความทุกข์",\n'
        '  "youtube": {\n'
        '    "titles": ["ชื่อ 1", "ชื่อ 2", "ชื่อ 3"],\n'
        '    "description_intro": "บรรทัดที่ 1\\nบรรทัดที่ 2",\n'
        '    "timestamps": ["00:00 เปิดเรื่อง", "01:00 ประเด็นหลัก"],\n'
        '    "reference": "แหล่งอ้างอิง",\n'
        '    "hashtags": ["#แท็ก1", "#แท็ก2", "#แท็ก3", "#แท็ก4", "#แท็ก5"],\n'
        '    "pinned_comment": "คอมเมนต์ปักหมุด"\n'
        "  },\n"
        '  "tiktok": {\n'
        '    "caption": "บรรทัดที่ 1\\nบรรทัดที่ 2",\n'
        '    "hashtags": ["#แท็ก1", "#แท็ก2", "#แท็ก3", "#แท็ก4", "#แท็ก5"]\n'
        "  },\n"
        '  "facebook": {\n'
        '    "caption": "แคปชันชวนแชร์",\n'
        '    "hashtags": ["#แท็ก1", "#แท็ก2", "#แท็ก3", "#แท็ก4", "#แท็ก5"]\n'
        "  }\n"
        "}"
    )


def format_caption_txt(meta: Dict[str, Any]) -> str:
    """Render `_meta.json` into a copy-paste-ready 3-platform UTF-8 text pack."""
    yt = meta.get("youtube") or {}
    tt = meta.get("tiktok") or {}
    fb = meta.get("facebook") or {}
    titles = yt.get("titles") or []

    lines: List[str] = [
        f"EPISODE: {meta.get('episode', '')}",
        f"TITLE: {meta.get('title', '')}",
        f"SOURCE: {meta.get('source', '')}",
        "",
        "=== YOUTUBE ===",
        "Titles (3 Options, <=65 chars):",
    ]
    for i, t in enumerate(titles, start=1):
        lines.append(f"{i}. {t}")
    lines.extend(
        [
            "",
            "Description:",
            str(yt.get("description") or "").strip(),
            "",
            "Pinned Comment:",
            str(yt.get("pinned_comment") or "").strip(),
            "",
            "=== TIKTOK ===",
            str(tt.get("full_text") or "").strip(),
            "",
            "=== FACEBOOK ===",
            str(fb.get("full_text") or "").strip(),
            "",
        ]
    )
    return "\n".join(lines)


def generate_seo_pack(
    episode: str,
    title: str,
    output_dir: Union[str, Path],
    *,
    script_path: Optional[Union[str, Path]] = None,
    srt_path: Optional[Union[str, Path]] = None,
    script_text: str = "",
    mode: str = "",
    reference: str = "",
    keys: Optional[Sequence[str]] = None,
    model: str = SEO_GEMINI_MODEL,
    timeout: int = 45,
) -> Dict[str, Any]:
    """Generate and persist `<episode>_meta.json` and `<episode>_caption.txt` with guaranteed fallback."""
    loaded = load_episode_content(
        script_path=script_path,
        srt_path=srt_path,
        script_text=script_text,
    )
    eff_title = str(title or loaded["title_hint"] or episode).strip()
    eff_ref = str(reference or loaded["reference_hint"] or "").strip()
    srt_timestamps = loaded["srt_timestamps"]

    pool = (
        list(keys)
        if keys is not None
        else get_free_gemini_keys(shuffle=True, exclude_paid_env=True)
    )
    used_fallback = False
    meta: Dict[str, Any]

    if not pool:
        used_fallback = True
        print("⚠️ [AutoSEO] no free Gemini API keys found -> using fallback metadata", flush=True)
        meta = build_fallback_seo_pack(
            episode,
            eff_title,
            mode=mode,
            srt_timestamps=srt_timestamps,
            reference=eff_ref,
            reason="no_keys",
        )
    else:
        prompt = build_seo_prompt(
            episode,
            eff_title,
            loaded["text"],
            mode=mode,
            srt_timestamps=srt_timestamps,
            reference=eff_ref,
        )

        def _validate_seo_json(raw_t: str) -> Tuple[bool, Any, str]:
            obj, ok = parse_json_lenient(raw_t, expect="any")
            if ok and isinstance(obj, list) and len(obj) == 1 and isinstance(obj[0], dict):
                obj = obj[0]
            if ok and isinstance(obj, dict) and any(k in obj for k in ("youtube", "tiktok", "facebook")):
                return True, obj, ""
            return False, None, "bad_json"

        models_chain = tuple(dict.fromkeys([m for m in (model, *SEO_GEMINI_MODELS) if m]))
        try:
            _, call_meta = generate_content_with_rotation(
                prompt,
                models=models_chain,
                keys=pool,
                temperature=0.5,
                response_mime_type="application/json",
                timeout=timeout,
                quota_sleep_sec=0.0,
                transient_sleep_sec=0.0,
                validator=_validate_seo_json,
            )
            if call_meta.get("ok") and isinstance(call_meta.get("value"), dict):
                meta = normalize_seo_pack(
                    call_meta["value"],
                    episode=episode,
                    title=eff_title,
                    mode=mode,
                    srt_timestamps=srt_timestamps,
                    reference=eff_ref,
                    source=f"gemini:{call_meta.get('model') or model}",
                    model=str(call_meta.get("model") or model),
                )
            else:
                used_fallback = True
                err = str(call_meta.get("error") or "api_failed")
                print(f"⚠️ [AutoSEO] Gemini failed ({err}) -> using fallback metadata", flush=True)
                meta = build_fallback_seo_pack(
                    episode,
                    eff_title,
                    mode=mode,
                    srt_timestamps=srt_timestamps,
                    reference=eff_ref,
                    reason=err,
                )
        except Exception as ex:
            used_fallback = True
            err = f"{type(ex).__name__}: {str(ex)[:120]}"
            print(f"⚠️ [AutoSEO] Gemini exception ({err}) -> using fallback metadata", flush=True)
            meta = build_fallback_seo_pack(
                episode,
                eff_title,
                mode=mode,
                srt_timestamps=srt_timestamps,
                reference=eff_ref,
                reason=err,
            )

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", str(episode or "episode")).strip("_") or "episode"
    meta_path = out_dir / f"{safe_ep}_meta.json"
    caption_path = out_dir / f"{safe_ep}_caption.txt"

    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    caption_path.write_text(format_caption_txt(meta), encoding="utf-8")

    return {
        "meta": meta,
        "meta_path": meta_path,
        "caption_path": caption_path,
        "used_fallback": used_fallback,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate 3-platform Thai SEO metadata JSON and caption TXT via Gemini Free keys."
    )
    parser.add_argument("--episode", required=True, help="Episode identifier (e.g. EP01).")
    parser.add_argument("--title", default="", help="Episode title.")
    parser.add_argument("--script", default="", help="Optional path to script text or storyboard JSON.")
    parser.add_argument("--srt", default="", help="Optional path to episode SRT file.")
    parser.add_argument("--mode", default="", help="Optional channel mode code (e.g. 01, 02, 03, 09, 92).")
    parser.add_argument("--reference", default="", help="Optional source reference citation.")
    parser.add_argument("--output-dir", default=".", help="Output directory.")
    parser.add_argument("--model", default=SEO_GEMINI_MODEL, help="Gemini model name.")
    args = parser.parse_args(argv)

    res = generate_seo_pack(
        args.episode,
        args.title,
        args.output_dir,
        script_path=args.script or None,
        srt_path=args.srt or None,
        mode=args.mode,
        reference=args.reference,
        model=args.model,
    )
    status = "fallback" if res["used_fallback"] else str(res["meta"].get("source") or f"gemini:{args.model}")
    print(f"✅ SEO Pack ({status}): {res['meta_path']} | {res['caption_path']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
