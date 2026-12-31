#!/usr/bin/env python3
"""
Mode 12 Story Writer & Bidirectional Script Parser.

Supports:
- Generating Thai 1st-person narrative `story_bible.json` + editable multi-chapter `script.md`
  (either via Gemini Free Keys when configured, or rich built-in Thai drama builder).
- Scaling cleanly from `target_minutes=1` (compact 35-45s smoke test showcasing all 7 shot templates)
  to `target_minutes=25..45` (~8,000-12,000 Thai chars multi-chapter movie).
- Parsing human-edited `script.md` or `story_bible.json` back into validated structured chapters/shots.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import BGM_MOODS, DEFAULT_MANIFEST_PATH, SFX_CUES, SHOT_TEMPLATES

try:
    from pythainlp.tokenize import word_tokenize as _thai_tokenize
except Exception:  # pragma: no cover
    _thai_tokenize = None


DEFAULT_TOPIC = "ย้อนเวลา 30 วัน พิชิต TGAT/TPAT & A-Level"


def load_manifest(manifest_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(manifest_path) if manifest_path else DEFAULT_MANIFEST_PATH
    return json.loads(path.read_text(encoding="utf-8"))


def sanitize_thai_narration(text: str) -> str:
    """Clean narration per AGENTS.md: remove stacked ?/! and normalize spacing."""
    s = (text or "").strip()
    s = re.sub(r"[?!]{2,}", "", s)
    s = s.replace("?", "").replace("!", "")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def split_thai_subtitle_lines(text: str, max_chars: int = 44) -> List[str]:
    """Split Thai narration into clean 1-line subtitle chunks without breaking mid-word."""
    clean = sanitize_thai_narration(text)
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]

    if _thai_tokenize is not None:
        tokens = _thai_tokenize(clean, engine="newmm", keep_whitespace=True)
    else:
        tokens = re.findall(r"\S+\s*", clean)

    lines: List[str] = []
    cur = ""
    for tok in tokens:
        if cur and len(cur.strip() + tok) > max_chars:
            lines.append(cur.strip())
            cur = tok.lstrip()
        else:
            cur += tok
    if cur.strip():
        lines.append(cur.strip())

    # Merge a tiny orphan tail into the previous line if it fits comfortably
    if len(lines) >= 2 and len(lines[-1]) <= 10 and len(lines[-2]) + 1 + len(lines[-1]) <= max_chars + 6:
        lines[-2] = f"{lines[-2]} {lines[-1]}".strip()
        lines.pop()
    return lines


def validate_shot(shot: Dict[str, Any], manifest: Dict[str, Any]) -> List[str]:
    """Validate a single shot dictionary against manifest & Mode 12 schema."""
    errors: List[str] = []
    tpl = shot.get("template")
    if tpl not in SHOT_TEMPLATES:
        errors.append(f"Invalid shot template: {tpl!r}")

    valid_bgs = {b["id"] for b in manifest.get("backgrounds", [])}
    valid_props = {p["id"] for p in manifest.get("props", [])}
    valid_chars = {c["id"]: set(c.get("emotions", {}).keys()) for c in manifest.get("characters", [])}

    bg = shot.get("bg")
    if bg not in valid_bgs:
        errors.append(f"Unknown background id: {bg!r}")

    for ch in shot.get("characters", []):
        cid = ch.get("id")
        emo = ch.get("emotion", "neutral")
        if cid not in valid_chars:
            errors.append(f"Unknown character id: {cid!r}")
        elif emo not in valid_chars[cid]:
            errors.append(f"Unknown emotion {emo!r} for character {cid!r}")

    for prop_id in shot.get("props", []):
        if prop_id not in valid_props:
            errors.append(f"Unknown prop id: {prop_id!r}")

    narration = str(shot.get("narration", "")).strip()
    if not narration:
        errors.append("Shot narration cannot be empty")

    bgm = shot.get("bgm", "warm_nostalgic")
    if bgm not in BGM_MOODS:
        errors.append(f"Unknown bgm mood: {bgm!r}")

    sfx = shot.get("sfx", "none")
    if sfx not in SFX_CUES:
        errors.append(f"Unknown sfx cue: {sfx!r}")

    return errors


def validate_story_bible(bible: Dict[str, Any], manifest: Dict[str, Any]) -> List[str]:
    """Validate full story_bible.json structure."""
    errors: List[str] = []
    if not isinstance(bible, dict):
        return ["story_bible must be a dict"]
    if not bible.get("title"):
        errors.append("Missing story title")
    chapters = bible.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        errors.append("story_bible must contain at least one chapter")
        return errors

    for ci, ch in enumerate(chapters, start=1):
        if not ch.get("title"):
            errors.append(f"Chapter {ci} missing title")
        shots = ch.get("shots")
        if not isinstance(shots, list) or not shots:
            errors.append(f"Chapter {ci} has no shots")
            continue
        for si, sh in enumerate(shots, start=1):
            for err in validate_shot(sh, manifest):
                errors.append(f"Ch{ci} Shot{si}: {err}")
    return errors


def _build_smoke_preview_chapters(topic: str) -> List[Dict[str, Any]]:
    """
    Compact ~38-44 second 2-chapter preview showcasing ALL 7 shot templates cleanly.
    Ideal for `--target_minutes 1` smoke tests and visual QA!
    """
    return [
        {
            "chapter_id": 1,
            "title": "บทที่ 1 ตื่นขึ้นมาก่อนสอบ 30 วัน",
            "bgm": "tense_clock",
            "shots": [
                {
                    "shot_id": "ch01_s01",
                    "template": "eyelid_wakeup",
                    "bg": "classroom_day",
                    "speaker": "pete",
                    "characters": [{"id": "pete", "emotion": "shock", "slot": "center"}],
                    "props": ["alarm_clock"],
                    "bgm": "tense_clock",
                    "sfx": "school_bell",
                    "narration": "ผมสะดุ้งตื่นกลางห้องเรียน ม.6 แสงแดดบ่ายส่องผ่านหน้าต่างเหมือนวันเก่าเป๊ะ",
                },
                {
                    "shot_id": "ch01_s02",
                    "template": "hanging_profile_card",
                    "bg": "classroom_day",
                    "speaker": "pete",
                    "characters": [{"id": "pete", "emotion": "determined", "slot": "left"}],
                    "props": ["hanging_id_tag"],
                    "hanging_tag": {
                        "badge": "DAY 30",
                        "title": "พีท ม.6/2",
                        "subtitle": "เป้าหมาย TGAT / TPAT",
                        "footer": "โอกาสแก้ตัวครั้งสุดท้าย",
                    },
                    "bgm": "tense_clock",
                    "sfx": "tag_slide",
                    "narration": "ปฏิทินหน้าห้องบอกชัดเจน เหลืออีกแค่สามสิบวันก่อนสนามสอบทีแคส",
                },
                {
                    "shot_id": "ch01_s03",
                    "template": "spotlight_monologue",
                    "bg": "classroom_day",
                    "speaker": "pete",
                    "characters": [
                        {"id": "pete", "emotion": "smirk", "slot": "center"},
                        {"id": "ton", "emotion": "neutral", "slot": "bg_left"},
                        {"id": "may", "emotion": "neutral", "slot": "bg_right"},
                    ],
                    "props": [],
                    "bgm": "tense_clock",
                    "sfx": "heartbeat",
                    "narration": "ชาติก่อนผมพลาดเพราะอ่านสะเปะสะปะ แต่รอบนี้ผมจำจุดออกข้อสอบได้หมดแล้ว",
                },
                {
                    "shot_id": "ch01_s04",
                    "template": "paper_slam_montage",
                    "bg": "bedroom_desk_night",
                    "speaker": "pete",
                    "characters": [{"id": "pete", "emotion": "determined", "slot": "left"}],
                    "props": ["exam_score_sheet", "pencil_highlighter"],
                    "slam_papers": [
                        {"label": "TGAT1 อังกฤษ", "score": "42 → 88"},
                        {"label": "TPAT3 ความถนัด", "score": "38 → 84"},
                        {"label": "A-Level คณิต 1", "score": "31 → 79"},
                    ],
                    "bgm": "study_focus",
                    "sfx": "paper_slam",
                    "narration": "คืนแรกผมกางข้อสอบเก่าสามชุดรวด แยกจุดอ่อนทีละบทแบบไม่ยอมหลับ",
                },
            ],
        },
        {
            "chapter_id": 2,
            "title": "บทที่ 2 สัญญาณเปลี่ยนชะตาในห้องติว",
            "bgm": "warm_nostalgic",
            "shots": [
                {
                    "shot_id": "ch02_s01",
                    "template": "two_shot_dialogue",
                    "bg": "library_tutor",
                    "speaker": "may",
                    "characters": [
                        {"id": "pete", "emotion": "neutral", "slot": "left"},
                        {"id": "may", "emotion": "shock", "slot": "right"},
                    ],
                    "props": ["stack_books"],
                    "bgm": "study_focus",
                    "sfx": "pen_write",
                    "narration": "เมย์มองโจทย์ที่ผมทำเสร็จในสองนาที แล้วถามเสียงหลงว่านายไปซุ่มอ่านมาจากไหน",
                },
                {
                    "shot_id": "ch02_s02",
                    "template": "group_classroom_pan",
                    "bg": "classroom_day",
                    "speaker": "kru_somchai",
                    "characters": [
                        {"id": "ton", "emotion": "laugh", "slot": "pan_1"},
                        {"id": "pete", "emotion": "happy", "slot": "pan_2"},
                        {"id": "may", "emotion": "smirk", "slot": "pan_3"},
                        {"id": "kru_somchai", "emotion": "proud", "slot": "pan_4"},
                    ],
                    "props": [],
                    "bgm": "warm_nostalgic",
                    "sfx": "none",
                    "narration": "ทั้งห้องเริ่มฮึดตามกันหมด แม้แต่ครูสมชายยังแอบยิ้มมุมปากเมื่อเห็นคะแนนสอบย่อย",
                },
                {
                    "shot_id": "ch02_s03",
                    "template": "prop_closeup",
                    "bg": "bedroom_desk_night",
                    "speaker": "pete",
                    "characters": [],
                    "props": ["countdown_calendar"],
                    "prop_caption": {
                        "tag": "นับถอยหลังวันสอบ",
                        "headline": "เหลืออีก 29 วัน",
                        "subline": "ทุกชั่วโมงจากนี้คือตัวตัดสินอนาคต",
                    },
                    "bgm": "emotional_piano",
                    "sfx": "clock_tick",
                    "narration": "ผมขีดฆ่าวันแรกทิ้งอย่างมั่นใจ พรุ่งนี้สงครามสามสิบวันของจริงเพิ่งจะเริ่มต้น",
                },
            ],
        },
    ]


def _build_full_series_chapters(topic: str, target_minutes: int) -> List[Dict[str, Any]]:
    """
    Rich multi-chapter Thai 1st-person drama generator scaling cleanly to target_minutes (2..45 min).
    For 25+ minutes, generates 8 full dramatic chapters totaling ~8,500-11,500 Thai chars.
    """
    arc_templates = [
        (
            "บทที่ 1 เสียงกริ่งที่ย้อนเข็มนาฬิกากลับมา 30 วัน",
            "tense_clock",
            "classroom_day",
            [
                ("eyelid_wakeup", "pete", [{"id": "pete", "emotion": "shock", "slot": "center"}], ["alarm_clock"], "school_bell",
                 "เสียงพัดลมเพดานหมุนเอื่อยๆ ปลุกผมให้สะดุ้งตื่นกลางโต๊ะไม้ห้อง ม.6 ทั้งที่เมื่อกี้ผมยังนั่งเศร้าอยู่หน้าจอผลแอดมิชชันในอนาคต"),
                ("hanging_profile_card", "pete", [{"id": "pete", "emotion": "determined", "slot": "left"}], ["hanging_id_tag"], "tag_slide",
                 "ผมรีบหยิบมือถือขึ้นมาดูวันที่ ตัวเลขบนหน้าจอบอกชัดว่าวันนี้คือสามสิบวันก่อนสอบทีแคสรอบใหญ่แบบพอดิบพอดี"),
                ("spotlight_monologue", "pete", [{"id": "pete", "emotion": "smirk", "slot": "center"}, {"id": "ton", "emotion": "neutral", "slot": "bg_left"}, {"id": "may", "emotion": "neutral", "slot": "bg_right"}], [], "heartbeat",
                 "ทุกคนรอบห้องยังคุยเล่นเรื่องเกมกับซีรีส์เหมือนเดิม มีแค่ผมคนเดียวที่รู้ว่าอีกสามสิบวันข้างหน้ากระดาษคำตอบจะโหดแค่ไหน"),
                ("two_shot_dialogue", "ton", [{"id": "pete", "emotion": "neutral", "slot": "left"}, {"id": "ton", "emotion": "laugh", "slot": "right"}], [], "none",
                 "ไอ้ต้นหันมาสะกิดไหล่ผมแล้วหัวเราะบอกว่าเมื่อคืนมึงฝันร้ายเหรอวะ ทำไมจ้องกระดานดำเหมือนจะกินเลือดกินเนื้อขนาดนั้น"),
                ("two_shot_dialogue", "kru_somchai", [{"id": "pete", "emotion": "determined", "slot": "left"}, {"id": "kru_somchai", "emotion": "stern", "slot": "right"}], ["exam_score_sheet"], "paper_slam",
                 "ครูสมชายเดินเอาไม้บรรทัดเคาะโต๊ะดังปัง แล้วประกาศกลางห้องว่าคะแนนพรีเทสต์รอบนี้ใครยังไม่ถึงครึ่งเตรียมตัวเหนื่อยได้เลย"),
                ("prop_closeup", "pete", [], ["exam_score_sheet"], "clock_tick",
                 "ผมก้มมองกระดาษคะแนนสี่สิบสองเต็มร้อยในมือ คราวก่อนผมท้อจนทิ้งหนังสือไปดื้อๆ แต่คราวนี้ผมจะพลิกมันจากศูนย์ให้ดู"),
            ],
        ),
        (
            "บทที่ 2 แผนลับคืนแรกกับโต๊ะอ่านหนังสือตีสอง",
            "study_focus",
            "bedroom_desk_night",
            [
                ("paper_slam_montage", "pete", [{"id": "pete", "emotion": "determined", "slot": "left"}], ["exam_score_sheet", "pencil_highlighter"], "paper_slam",
                 "พอกลับถึงบ้านผมรื้อข้อสอบเก่าสามปีซ้อนมากางเต็มโต๊ะ แยกค่าน้ำหนักทีแกท ทีแพท และเอเลเวลออกมาเป็นตารางสามสิบวัน"),
                ("prop_closeup", "pete", [], ["stack_books"], "pen_write",
                 "ความผิดพลาดใหญ่สุดในชาติก่อนคือผมอ่านแบบเรียงหน้าแรกยันหน้าสุดท้าย ทั้งที่ข้อสอบจริงวนออกเรื่องเดิมซ้ำอยู่ไม่กี่บท"),
                ("spotlight_monologue", "pete", [{"id": "pete", "emotion": "tired", "slot": "center"}], ["coffee_cup"], "clock_tick",
                 "ตีสองแล้วตาผมเริ่มล้าจนตัวหนังสือเบลอ แต่พอคิดถึงสายตาผิดหวังของตัวเองวันประกาศผล ผมก็ยกกาแฟดำขึ้นจิบแล้วลุยต่อ"),
                ("two_shot_dialogue", "mom", [{"id": "mom", "emotion": "worried", "slot": "left"}, {"id": "pete", "emotion": "happy", "slot": "right"}], ["coffee_cup"], "none",
                 "แม่เปิดประตูห้องเบาๆ ถือแก้วนมอุ่นมาวางให้ข้างโคมไฟ แล้วบอกเสียงนุ่มว่าลูกตั้งใจขนาดนี้แม่ดีใจนะ แต่อย่าลืมนอนพักด้วย"),
                ("hanging_profile_card", "pete", [{"id": "pete", "emotion": "determined", "slot": "left"}], ["hanging_id_tag"], "tag_slide",
                 "คืนนั้นผมตั้งกฎเหล็กกับตัวเองวันละหกชั่วโมงคุณภาพ ฝึกจับเวลาทำโจทย์จริงทุกเย็น ไม่ท่องจำลอยๆ อีกต่อไป"),
            ],
        ),
        (
            "บทที่ 3 เดิมพันห้องสมุดกับตัวท็อปประจำรุ่น",
            "warm_nostalgic",
            "library_tutor",
            [
                ("two_shot_dialogue", "may", [{"id": "pete", "emotion": "neutral", "slot": "left"}, {"id": "may", "emotion": "serious", "slot": "right"}], ["stack_books"], "pen_write",
                 "บ่ายวันรุ่งขึ้นผมหอบโจทย์คณิตศาสตร์เข้าไปนั่งมุมในสุดของห้องสมุด ซึ่งเมย์ตัวท็อปของห้องนั่งสรุปโน้ตอยู่ก่อนแล้ว"),
                ("two_shot_dialogue", "may", [{"id": "pete", "emotion": "smirk", "slot": "left"}, {"id": "may", "emotion": "shock", "slot": "right"}], ["pencil_highlighter"], "tag_slide",
                 "ตอนผมเขียนวิธีลัดแก้โจทย์ความน่าจะเป็นให้เมย์ดู เธอถึงกับชะงักแล้วถามว่านายไปเรียนเทคนิคมองภาพรวมแบบนี้มาจากไหน"),
                ("group_classroom_pan", "pete", [{"id": "ton", "emotion": "tired", "slot": "pan_1"}, {"id": "pete", "emotion": "determined", "slot": "pan_2"}, {"id": "may", "emotion": "smirk", "slot": "pan_3"}], [], "none",
                 "เย็นวันนั้นโต๊ะห้องสมุดเลยกลายเป็นฐานทัพติวลับสามคน ผมดึงไอ้ต้นที่เกือบจะเทสอบมานั่งทำโจทย์จับเวลาไปด้วยกัน"),
                ("paper_slam_montage", "pete", [{"id": "pete", "emotion": "happy", "slot": "left"}], ["exam_score_sheet"], "paper_slam",
                 "ผ่านไปเจ็ดวันชุดฝึกพาร์ทเชื่อมโยงกับอังกฤษของผมพุ่งทะลุแปดสิบคะแนนเป็นครั้งแรก เสียงปากกาขีดถูกดังรัวจนใจพองโต"),
                ("two_shot_dialogue", "may", [{"id": "pete", "emotion": "happy", "slot": "left"}, {"id": "may", "emotion": "happy", "slot": "right"}], ["stack_books"], "none",
                 "เมย์ยิ้มบางๆ แล้วบอกว่าเพิ่งเคยเห็นคนเปลี่ยนตัวเองได้ไวขนาดนี้ ถ้าเราซ้อมแบบนี้ครบเดือน พวกเราติดคณะในฝันพร้อมกันแน่"),
            ],
        ),
        (
            "บทที่ 4 กำแพงวันที่สิบห้าและคืนที่เกือบถอดใจ",
            "emotional_piano",
            "school_corridor_sunset",
            [
                ("spotlight_monologue", "pete", [{"id": "pete", "emotion": "tired", "slot": "center"}], [], "heartbeat",
                 "แต่ชีวิตจริงไม่เคยง่ายเหมือนในนิยาย พอเข้าสู่วันที่สิบห้า คะแนนจำลองเอเลเวลคณิตผมกลับร่วงลงมาอยู่ห้าสิบห้าแบบไม่ทันตั้งตัว"),
                ("two_shot_dialogue", "ton", [{"id": "pete", "emotion": "tired", "slot": "left"}, {"id": "ton", "emotion": "shock", "slot": "right"}], ["smartphone_tcas"], "none",
                 "ผมยืนเกาะระเบียงอาคารตอนเย็นมองแสงอาทิตย์ตกดิน ไอ้ต้นเดินตามมาตบบ่าแล้วพูดตรงๆ ว่าพักหายใจบ้างเถอะมึง สมองคนไม่ใช่เครื่องจักร"),
                ("two_shot_dialogue", "kru_somchai", [{"id": "pete", "emotion": "neutral", "slot": "left"}, {"id": "kru_somchai", "emotion": "neutral", "slot": "right"}], ["exam_score_sheet"], "pen_write",
                 "ครูสมชายเดินผ่านมาเห็นกระดาษทดที่ขยำทิ้ง ท่านหยิบขึ้นมาดูแล้วชี้ให้เห็นว่าผมไม่ได้ทำไม่ได้ แต่ผมลนจนสะเพร่าเครื่องหมายเอง"),
                ("two_shot_dialogue", "mom", [{"id": "mom", "emotion": "happy", "slot": "left"}, {"id": "pete", "emotion": "determined", "slot": "right"}], ["coffee_cup"], "none",
                 "มื้อเย็นวันนั้นแม่ทำแกงจืดร้อนๆ รออยู่ที่โต๊ะกินข้าว แค่คำพูดธรรมดาว่าพรุ่งนี้ค่อยเริ่มใหม่ก็ทำให้ไฟในอกผมกลับมาลุกอีกครั้ง"),
                ("prop_closeup", "pete", [], ["countdown_calendar"], "clock_tick",
                 "ผมกลับขึ้นห้องแล้ววงสีแดงตัวใหญ่ลงบนวันที่สิบห้า จดสมุดรวมข้อผิดพลาดทุกข้อไว้ทวนก่อนนอนไม่ให้พลาดซ้ำสอง"),
            ],
        ),
        (
            "บทที่ 5 โค้งสุดท้ายเจ็ดวันอันตรายก่อนลงสนาม",
            "tense_clock",
            "bedroom_desk_night",
            [
                ("hanging_profile_card", "pete", [{"id": "pete", "emotion": "determined", "slot": "left"}], ["hanging_id_tag"], "tag_slide",
                 "เข้าสู่สัปดาห์สุดท้ายแล้ว ผมเลิกอัดเนื้อหาใหม่ทั้งหมด หันมาซ้อมจับเวลาสอบจริงวันละสองรอบตามตารางเวลาสนามสอบเป๊ะ"),
                ("paper_slam_montage", "pete", [{"id": "pete", "emotion": "smirk", "slot": "left"}], ["exam_score_sheet", "alarm_clock"], "paper_slam",
                 "เช้ารอบแรกทีแกท บ่ายรอบสองเอเลเวล ทุกครั้งที่นาฬิกาปลุกดังหมดเวลาผมวางดินสอทันทีเพื่อฝึกสติภายใต้แรงกดดัน"),
                ("group_classroom_pan", "kru_somchai", [{"id": "ton", "emotion": "neutral", "slot": "pan_1"}, {"id": "pete", "emotion": "determined", "slot": "pan_2"}, {"id": "may", "emotion": "serious", "slot": "pan_3"}, {"id": "kru_somchai", "emotion": "proud", "slot": "pan_4"}], [], "school_bell",
                 "วันสุดท้ายก่อนปิดอ่านหนังสือ ครูสมชายเรียกทั้งห้องมาคุยด้วยน้ำเสียงอบอุ่นอย่างที่ไม่เคยได้ยินมาก่อน ท่านบอกว่าภูมิใจในความพยายามของทุกคน"),
                ("two_shot_dialogue", "may", [{"id": "pete", "emotion": "determined", "slot": "left"}, {"id": "may", "emotion": "smirk", "slot": "right"}], ["pencil_highlighter"], "none",
                 "เมย์ยื่นดินสอสองบีแท่งใหม่ให้ผมพร้อมบอกว่าอย่าลืมเช็กกระดาษคำตอบทุกข้อ เจอกันหลังสอบเสร็จที่ประตูโรงเรียนนะ"),
                ("prop_closeup", "pete", [], ["alarm_clock"], "clock_tick",
                 "คืนก่อนวันสอบผมเข้านอนตอนสี่ทุ่มตรงเป็นครั้งแรกในรอบเดือน ใจนิ่งและพร้อมกว่าที่เคยเป็นมาทั้งชีวิต"),
            ],
        ),
        (
            "บทที่ 6 เสียงกระดาษคำตอบในห้องสอบจริง",
            "tense_clock",
            "exam_hall",
            [
                ("eyelid_wakeup", "pete", [{"id": "pete", "emotion": "determined", "slot": "center"}], ["pencil_highlighter"], "school_bell",
                 "เช้าวันสอบอากาศเย็นเฉียบ ผมสูดลมหายใจเข้าลึกกลางห้องสอบเงียบกริบที่มีเพียงเสียงนาฬิกาแขวนผนังเดินเป็นจังหวะ"),
                ("spotlight_monologue", "pete", [{"id": "pete", "emotion": "back", "slot": "center"}], [], "heartbeat",
                 "ทันทีที่กรรมการคุมสอบสั่งเปิดข้อสอบ มือผมไม่สั่นเหมือนชาติก่อนอีกแล้ว ทุกโจทย์ที่ซ้อมมาตลอดสามสิบวันค่อยๆ ชัดเจนในหัว"),
                ("paper_slam_montage", "pete", [{"id": "pete", "emotion": "smirk", "slot": "left"}], ["exam_score_sheet", "pencil_highlighter"], "pen_write",
                 "พาร์ทไหนยากผมข้ามไปเก็บข้อชัวร์ก่อนแล้วค่อยย้อนกลับมาเก็บทีหลัง เหมือนคนถือแผนที่เดินผ่านเขาวงกตที่เคยหลงทาง"),
                ("two_shot_dialogue", "ton", [{"id": "pete", "emotion": "happy", "slot": "left"}, {"id": "ton", "emotion": "laugh", "slot": "right"}], [], "school_bell",
                 "เสียงออดหมดเวลาดังขึ้น พอเดินออกนอกตึกสอบ ไอ้ต้นวิ่งมากอดคอผมตะโกนลั่นว่าข้อที่มึงติวให้เมื่อคืนออกตรงเกือบหมดเลยโว้ย"),
                ("prop_closeup", "pete", [], ["smartphone_tcas"], "tag_slide",
                 "หนึ่งเดือนต่อมาวันที่รอคอยก็มาถึง นิ้วผมแตะปุ่มดูผลประกาศคะแนนบนหน้าจอมือถือด้วยหัวใจที่เต้นแรงที่สุดในชีวิต"),
            ],
        ),
        (
            "บทที่ 7 วันประกาศผลและอนาคตที่เขียนขึ้นใหม่",
            "triumph",
            "home_dining",
            [
                ("prop_closeup", "pete", [], ["smartphone_tcas"], "tag_slide",
                 "แถบสีเขียวคำว่าผ่านการคัดเลือกอันดับหนึ่งปรากฏเต็มหน้าจอ คะแนนรวมของผมสูงกว่าชาติก่อนเกินสามสิบเปอร์เซ็นต์"),
                ("two_shot_dialogue", "mom", [{"id": "mom", "emotion": "happy", "slot": "left"}, {"id": "pete", "emotion": "happy", "slot": "right"}], ["smartphone_tcas"], "none",
                 "ผมรีบวิ่งลงไปกอดแม่ที่โต๊ะอาหาร น้ำตาคลอทั้งคู่เพราะแม่เห็นมาตลอดว่าลูกชายคนนี้สู้กับตัวเองหนักแค่ไหน"),
                ("group_classroom_pan", "pete", [{"id": "ton", "emotion": "laugh", "slot": "pan_1"}, {"id": "pete", "emotion": "happy", "slot": "pan_2"}, {"id": "may", "emotion": "happy", "slot": "pan_3"}, {"id": "kru_somchai", "emotion": "proud", "slot": "pan_4"}], [], "none",
                 "วันถ่ายรูปรวมรุ่น เมย์ ไอ้ต้น และครูสมชายยืนยิ้มอยู่ข้างๆ ผม ทุกคนต่างได้ก้าวเข้าสู่รั้วมหาวิทยาลัยที่ตั้งใจไว้"),
                ("spotlight_monologue", "pete", [{"id": "pete", "emotion": "happy", "slot": "center"}], ["countdown_calendar"], "none",
                 "สุดท้ายผมเพิ่งเข้าใจว่าปาฏิหาริย์ไม่ได้อยู่ที่การย้อนเวลา แต่อยู่ที่การลงมือเปลี่ยนวันนี้ให้ดีที่สุดก่อนจะสายเกินไป"),
            ],
        ),
    ]

    # Target ~360 Thai chars/min spoken calmly with cinematic pauses (~9,000 chars for 25 min)
    target_chars = max(550, int(target_minutes * 360))
    chapters: List[Dict[str, Any]] = []
    total_chars = 0
    ch_idx = 1

    # Expand cleanly if target_minutes demands longform length (e.g., 25-45 min)
    cycle = 0
    while total_chars < target_chars and cycle < 5:
        for base_title, bgm, bg_id, shot_defs in arc_templates:
            title = base_title if cycle == 0 else f"บทที่ {ch_idx} เจาะลึกบททดสอบรอบที่ {cycle + 1} — {base_title.split(' ', 2)[-1]}"
            shots: List[Dict[str, Any]] = []
            for s_idx, (tpl, speaker, chars, props, sfx, narr) in enumerate(shot_defs, start=1):
                text = narr
                if cycle > 0:
                    extra_reflections = [
                        "ทุกชั่วโมงที่ผ่านไปในห้องอ่านหนังสือสอนให้ผมรู้ว่าวินัยเล็กๆ สะสมกันกลายเป็นพลังมหาศาลได้จริง",
                        "ผมทบทวนสมุดจดความผิดพลาดซ้ำอีกรอบจนจำแพตเทิร์นของโจทย์หลอกได้แทบทุกแนวแบบไม่ต้องเดา",
                        "ยิ่งซ้อมจับเวลาบ่อยเท่าไร ความตื่นสนามในใจก็ยิ่งจางหาย เหลือเพียงสมาธิที่นิ่งและเฉียบคมขึ้นทุกวัน",
                        "มิตรภาพของเพื่อนที่คอยปลุกกันมาอ่านหนังสือตอนเช้ากลายเป็นแรงผลักดันที่ทำให้ไม่มีใครยอมแพ้กลางทาง",
                    ]
                    text = f"{narr} {extra_reflections[(ch_idx + s_idx) % len(extra_reflections)]}"

                shot_obj: Dict[str, Any] = {
                    "shot_id": f"ch{ch_idx:02d}_s{s_idx:02d}",
                    "template": tpl,
                    "bg": bg_id,
                    "speaker": speaker,
                    "characters": chars,
                    "props": props,
                    "bgm": bgm,
                    "sfx": sfx,
                    "narration": sanitize_thai_narration(text),
                }
                if tpl == "hanging_profile_card":
                    day_left = max(1, 30 - (ch_idx - 1) * 4)
                    shot_obj["hanging_tag"] = {
                        "badge": f"DAY {day_left}",
                        "title": "พีท ม.6/2",
                        "subtitle": topic[:28],
                        "footer": f"บทที่ {ch_idx} • เดินหน้าเต็มกำลัง",
                    }
                elif tpl == "paper_slam_montage":
                    shot_obj["slam_papers"] = [
                        {"label": "TGAT1 อังกฤษ", "score": f"{42 + ch_idx * 5} → 88"},
                        {"label": "TPAT3 ความถนัด", "score": f"{38 + ch_idx * 5} → 85"},
                        {"label": "A-Level คณิต", "score": f"{34 + ch_idx * 5} → 82"},
                    ]
                elif tpl == "prop_closeup":
                    shot_obj["prop_caption"] = {
                        "tag": "จุดเปลี่ยนสำคัญ",
                        "headline": f"เหลืออีก {max(1, 30 - ch_idx * 4)} วัน",
                        "subline": "ทุกชั่วโมงคือแต้มต่อของอนาคต",
                    }
                shots.append(shot_obj)
                total_chars += len(shot_obj["narration"])

            chapters.append(
                {
                    "chapter_id": ch_idx,
                    "title": title,
                    "bgm": bgm,
                    "shots": shots,
                }
            )
            ch_idx += 1
            if total_chars >= target_chars:
                break
        cycle += 1

    return chapters


def _try_gemini_generate_chapters(
    topic: str,
    target_minutes: int,
    manifest: Dict[str, Any],
) -> Optional[List[Dict[str, Any]]]:
    """
    Optional Gemini Free Key generation (STRICTLY FREE KEYS, zero paid image keys).
    Returns validated chapters list or None if unavailable/failed so caller falls back cleanly.
    """
    keys_raw = os.getenv("GEMINI_API_KEYS", "") or os.getenv("GEMINI_API_KEY", "")
    keys = [k.strip() for k in re.split(r"[,;\n]+", keys_raw) if k.strip()]
    if not keys or target_minutes <= 1:
        return None

    try:
        import requests
    except Exception:
        return None

    char_ids = [c["id"] for c in manifest.get("characters", [])]
    bg_ids = [b["id"] for b in manifest.get("backgrounds", [])]
    prop_ids = [p["id"] for p in manifest.get("props", [])]
    target_chars = max(1200, min(12000, int(target_minutes * 360)))
    n_chapters = max(3, min(10, round(target_minutes / 3.5)))

    prompt = (
        f"Write a Thai 1st-person dramatic storytelling script for a 2.5D paper-cutout long-form YouTube movie.\n"
        f"Topic: {topic}\n"
        f"Target total Thai narration length: ~{target_chars} Thai characters across {n_chapters} chapters.\n"
        f"Allowed shot templates: {list(SHOT_TEMPLATES)}\n"
        f"Allowed characters: {char_ids} (always use valid emotions from manifest, e.g. neutral/happy/shock/determined)\n"
        f"Allowed backgrounds: {bg_ids}\n"
        f"Allowed props: {prop_ids}\n"
        f"Allowed bgm moods: {list(BGM_MOODS)}\n"
        f"Allowed sfx cues: {list(SFX_CUES)}\n"
        f"Style rules: Natural spoken Thai (NO stiff translation, NO stacked ? or !, NO clickbait/subscribe prompts).\n"
        f"Return STRICT JSON ONLY with schema: "
        f'{{"chapters":[{{"chapter_id":1,"title":"...","bgm":"tense_clock","shots":[{{"shot_id":"ch01_s01","template":"eyelid_wakeup","bg":"classroom_day","speaker":"pete","characters":[{{"id":"pete","emotion":"shock","slot":"center"}}],"props":[],"bgm":"tense_clock","sfx":"school_bell","narration":"..."}}]}}]}}'
    )

    for key in keys[:3]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.75},
        }
        try:
            resp = requests.post(url, json=payload, timeout=45)
            if resp.status_code != 200:
                continue
            body = resp.json()
            parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            text = ""
            for pt in parts:
                if not pt.get("thought") and pt.get("text"):
                    text += pt["text"]
            data = json.loads(text)
            chapters = data.get("chapters")
            if not isinstance(chapters, list) or not chapters:
                continue
            # Sanitize & validate every shot against manifest
            valid_chars = {c["id"]: set(c["emotions"].keys()) for c in manifest["characters"]}
            valid_bgs = {b["id"] for b in manifest["backgrounds"]}
            valid_props = {p["id"] for p in manifest["props"]}
            for ci, ch in enumerate(chapters, start=1):
                ch["chapter_id"] = ci
                ch["bgm"] = ch.get("bgm") if ch.get("bgm") in BGM_MOODS else "warm_nostalgic"
                for si, sh in enumerate(ch.get("shots", []), start=1):
                    sh["shot_id"] = sh.get("shot_id") or f"ch{ci:02d}_s{si:02d}"
                    if sh.get("template") not in SHOT_TEMPLATES:
                        sh["template"] = "two_shot_dialogue"
                    if sh.get("bg") not in valid_bgs:
                        sh["bg"] = "classroom_day"
                    if sh.get("bgm") not in BGM_MOODS:
                        sh["bgm"] = ch["bgm"]
                    if sh.get("sfx") not in SFX_CUES:
                        sh["sfx"] = "none"
                    sh["props"] = [p for p in sh.get("props", []) if p in valid_props]
                    clean_chars = []
                    for c_item in sh.get("characters", []):
                        cid = c_item.get("id")
                        if cid in valid_chars:
                            emo = c_item.get("emotion", "neutral")
                            if emo not in valid_chars[cid]:
                                emo = "neutral"
                            clean_chars.append({"id": cid, "emotion": emo, "slot": c_item.get("slot", "center")})
                    sh["characters"] = clean_chars
                    sh["narration"] = sanitize_thai_narration(sh.get("narration", ""))
            return chapters
        except Exception:
            continue
    return None


def generate_story_bible(
    topic: str = DEFAULT_TOPIC,
    target_minutes: int = 25,
    manifest_path: Optional[Path] = None,
    use_llm: bool = True,
) -> Dict[str, Any]:
    """Generate a validated story_bible.json dictionary for Mode 12."""
    manifest = load_manifest(manifest_path)
    topic_clean = (topic or DEFAULT_TOPIC).strip()

    chapters: Optional[List[Dict[str, Any]]] = None
    source = "builtin_drama_template"
    if use_llm and target_minutes > 1:
        chapters = _try_gemini_generate_chapters(topic_clean, target_minutes, manifest)
        if chapters:
            source = "gemini_free_api"

    if not chapters:
        if target_minutes <= 1:
            chapters = _build_smoke_preview_chapters(topic_clean)
            source = "smoke_preview_7templates"
        else:
            chapters = _build_full_series_chapters(topic_clean, target_minutes)
            source = "builtin_longform_drama"

    total_chars = sum(len(sh["narration"]) for ch in chapters for sh in ch["shots"])
    total_shots = sum(len(ch["shots"]) for ch in chapters)

    bible = {
        "mode": "12_cutout_longform_drama",
        "series_id": manifest.get("series_id", "series_01_tcas_30days"),
        "title": topic_clean,
        "target_minutes": int(target_minutes),
        "generator_source": source,
        "total_chapters": len(chapters),
        "total_shots": total_shots,
        "total_thai_chars": total_chars,
        "chapters": chapters,
    }

    errs = validate_story_bible(bible, manifest)
    if errs:
        raise ValueError("Invalid generated story_bible:\n" + "\n".join(errs))
    return bible


def story_bible_to_markdown(bible: Dict[str, Any]) -> str:
    """Export story_bible.json to a clean human-editable multi-chapter script.md."""
    lines: List[str] = [
        f"# {bible['title']}",
        "",
        f"- mode: `{bible.get('mode', '12_cutout_longform_drama')}`",
        f"- series_id: `{bible.get('series_id', 'series_01_tcas_30days')}`",
        f"- target_minutes: `{bible.get('target_minutes', 25)}`",
        f"- total_thai_chars: `{bible.get('total_thai_chars', 0)}`",
        "",
    ]
    for ch in bible.get("chapters", []):
        lines.append(f"## Chapter {ch['chapter_id']}: {ch['title']} [bgm={ch.get('bgm', 'warm_nostalgic')}]")
        lines.append("")
        for sh in ch.get("shots", []):
            char_str = ",".join(
                f"{c['id']}:{c.get('emotion', 'neutral')}@{c.get('slot', 'center')}"
                for c in sh.get("characters", [])
            )
            prop_str = ",".join(sh.get("props", []))
            meta_parts = [
                f"id={sh['shot_id']}",
                f"template={sh['template']}",
                f"bg={sh['bg']}",
                f"speaker={sh.get('speaker', 'pete')}",
                f"chars={char_str}",
                f"props={prop_str}",
                f"bgm={sh.get('bgm', ch.get('bgm', 'warm_nostalgic'))}",
                f"sfx={sh.get('sfx', 'none')}",
            ]
            lines.append(f"### SHOT [{' | '.join(meta_parts)}]")
            if sh.get("hanging_tag"):
                lines.append(f"> TAG: {json.dumps(sh['hanging_tag'], ensure_ascii=False)}")
            if sh.get("slam_papers"):
                lines.append(f"> SLAM: {json.dumps(sh['slam_papers'], ensure_ascii=False)}")
            if sh.get("prop_caption"):
                lines.append(f"> PROP_CAPTION: {json.dumps(sh['prop_caption'], ensure_ascii=False)}")
            lines.append(sh["narration"])
            lines.append("")
    return "\n".join(lines).strip() + "\n"


def parse_script_markdown(md_text: str, manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Parse an edited script.md back into a validated story_bible dictionary."""
    manifest = manifest or load_manifest()
    title = DEFAULT_TOPIC
    target_minutes = 25
    series_id = manifest.get("series_id", "series_01_tcas_30days")

    chapters: List[Dict[str, Any]] = []
    cur_ch: Optional[Dict[str, Any]] = None
    cur_shot: Optional[Dict[str, Any]] = None
    narr_buf: List[str] = []

    def flush_shot() -> None:
        nonlocal cur_shot, narr_buf
        if cur_shot is not None and cur_ch is not None:
            cur_shot["narration"] = sanitize_thai_narration(" ".join(narr_buf))
            if cur_shot["narration"]:
                cur_ch["shots"].append(cur_shot)
        cur_shot = None
        narr_buf = []

    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# ") and not line.startswith("## "):
            title = line[2:].strip()
            continue
        if line.startswith("- target_minutes:"):
            m = re.search(r"(\d+)", line)
            if m:
                target_minutes = int(m.group(1))
            continue
        if line.startswith("- series_id:"):
            m = re.search(r"`([^`]+)`", line)
            if m:
                series_id = m.group(1).strip()
            continue

        ch_match = re.match(r"^##\s+Chapter\s+(\d+)\s*:\s*(.+?)(?:\s*\[bgm=([^\]]+)\])?$", line)
        if ch_match:
            flush_shot()
            ch_id = int(ch_match.group(1))
            ch_title = ch_match.group(2).strip()
            ch_bgm = (ch_match.group(3) or "warm_nostalgic").strip()
            cur_ch = {"chapter_id": ch_id, "title": ch_title, "bgm": ch_bgm, "shots": []}
            chapters.append(cur_ch)
            continue

        sh_match = re.match(r"^###\s+SHOT\s+\[(.+)\]$", line)
        if sh_match:
            flush_shot()
            if cur_ch is None:
                cur_ch = {"chapter_id": 1, "title": "บทที่ 1", "bgm": "warm_nostalgic", "shots": []}
                chapters.append(cur_ch)
            kv: Dict[str, str] = {}
            for chunk in sh_match.group(1).split("|"):
                if "=" in chunk:
                    k, v = chunk.split("=", 1)
                    kv[k.strip()] = v.strip()
            chars: List[Dict[str, str]] = []
            for item in [x.strip() for x in kv.get("chars", "").split(",") if x.strip()]:
                slot = "center"
                if "@" in item:
                    item, slot = item.split("@", 1)
                if ":" in item:
                    cid, emo = item.split(":", 1)
                else:
                    cid, emo = item, "neutral"
                chars.append({"id": cid.strip(), "emotion": emo.strip(), "slot": slot.strip()})
            props = [p.strip() for p in kv.get("props", "").split(",") if p.strip()]
            cur_shot = {
                "shot_id": kv.get("id") or f"ch{cur_ch['chapter_id']:02d}_s{len(cur_ch['shots']) + 1:02d}",
                "template": kv.get("template", "two_shot_dialogue"),
                "bg": kv.get("bg", "classroom_day"),
                "speaker": kv.get("speaker", "pete"),
                "characters": chars,
                "props": props,
                "bgm": kv.get("bgm", cur_ch["bgm"]),
                "sfx": kv.get("sfx", "none"),
                "narration": "",
            }
            continue

        if cur_shot is not None:
            if line.startswith("> TAG:"):
                cur_shot["hanging_tag"] = json.loads(line[len("> TAG:") :].strip())
            elif line.startswith("> SLAM:"):
                cur_shot["slam_papers"] = json.loads(line[len("> SLAM:") :].strip())
            elif line.startswith("> PROP_CAPTION:"):
                cur_shot["prop_caption"] = json.loads(line[len("> PROP_CAPTION:") :].strip())
            elif not line.startswith("- "):
                narr_buf.append(line)

    flush_shot()

    total_chars = sum(len(sh["narration"]) for ch in chapters for sh in ch["shots"])
    total_shots = sum(len(ch["shots"]) for ch in chapters)
    bible = {
        "mode": "12_cutout_longform_drama",
        "series_id": series_id,
        "title": title,
        "target_minutes": target_minutes,
        "generator_source": "parsed_script_md",
        "total_chapters": len(chapters),
        "total_shots": total_shots,
        "total_thai_chars": total_chars,
        "chapters": chapters,
    }
    errs = validate_story_bible(bible, manifest)
    if errs:
        raise ValueError("Invalid parsed script.md:\n" + "\n".join(errs))
    return bible


def load_script_or_bible(path: Path, manifest_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load and validate an existing story_bible.json or editable script.md."""
    manifest = load_manifest(manifest_path)
    p = Path(path)
    if p.suffix.lower() == ".json":
        bible = json.loads(p.read_text(encoding="utf-8"))
        errs = validate_story_bible(bible, manifest)
        if errs:
            raise ValueError("Invalid story_bible.json:\n" + "\n".join(errs))
        return bible
    return parse_script_markdown(p.read_text(encoding="utf-8"), manifest=manifest)


def write_story_artifacts(bible: Dict[str, Any], output_dir: Path) -> Tuple[Path, Path]:
    """Write story_bible.json and editable script.md into output_dir."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    bible_path = out / "story_bible.json"
    md_path = out / "script.md"
    bible_path.write_text(json.dumps(bible, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(story_bible_to_markdown(bible), encoding="utf-8")
    return bible_path, md_path
