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

from . import ALL_SHOT_TEMPLATES, BGM_MOODS, DEFAULT_MANIFEST_PATH, SFX_CUES, SHOT_TEMPLATES

try:
    from pythainlp.tokenize import word_tokenize as _thai_tokenize
except Exception:  # pragma: no cover
    _thai_tokenize = None


DEFAULT_TOPIC = "ย้อนเวลา 30 วัน พิชิต TGAT/TPAT & A-Level"

VALID_SPEAKERS = ("narrator", "pete", "may", "ton", "kru_somchai", "mom")
CHARACTER_SPEAKERS = ("pete", "may", "ton", "kru_somchai", "mom")
VALID_LINE_TYPES = ("narration", "dialogue")

_THIRD_PERSON_NARRATION_RE = re.compile(
    r"^(?:เมย์|ไอ้ต้น|ต้น|ครูสมชาย|แม่|ทั้งห้อง|ทุกคน|พีท|เพื่อนๆ?)\s*"
    r"(?:มอง|เบิกตา|จ้อง|หันมา|เดิน|เปิดประตู|ยิ้ม|ชะงัก|วิ่ง|หยิบ|ยื่น|เรียก|เริ่ม|ยืน|ก้ม|เงย|ขมวดคิ้ว|ตบบ่า|สะกิด|เคาะ|ทำ|วาง|ถอนหายใจ|หัวเราะ|พยักหน้า)"
)
_REPORTED_SPEECH_RE = re.compile(
    r"(?:แล้วถาม|แล้วพูด|แล้วบอก|แล้วหัวเราะ|แล้วประกาศ|พร้อมบอกว่า|ตะโกนลั่นว่า|ถามเสียงหลงว่า|กระซิบบอกว่า|พูดตรงๆ\s*ว่า|บอกเสียงนุ่มว่า)"
)
_FIRST_PERSON_PHOM_RE = re.compile(
    r"(?:^ผม(?!ยุ่ง|ยาว|สั้น|ฟู|เปีย|ม้า)|"
    r"(?:ที่|ของ|ให้|กับ|จน|ว่า|แต่|แล้ว|พอ|ตอน|เมื่อ|แม้แต่)\s*ผม(?!ยุ่ง|ยาว|สั้น|ฟู|เปีย|ม้า)|"
    r"ผม(?:สะดุ้ง|รีบ|คว้า|กาง|ขีด|ก้ม|ยืน|เดิน|นั่ง|เพิ่ง|จะ|ไม่|ก็|รู้|จำ|พลาด|พัง|ได้|ต้อง|เคย|อยาก|กำลัง|เริ่ม))"
)
_PROTAGONIST_NARRATION_START_RE = re.compile(
    r"^(?:เสียงกริ่ง|เสียงพัดลม|เสียงออด|คืนนั้น|คืนแรก|คืนก่อน|บ่ายวัน|เช้าวัน|วันต่อมา|วันสุดท้าย|วันถ่ายรูป|"
    r"ชาติก่อน|ผ่านไป|หนึ่งเดือน|สุดท้ายผม|พอเข้าสู่|พอกลับถึง|ปฏิทินหน้าห้อง|แถบสีเขียว|"
    r"ผมสะดุ้ง|ผมรีบ|ผมคว้า|ผมกาง|ผมก้ม|ผมขีดฆ่า|ผมยืน|ผมกลับขึ้นห้อง|ผมเพิ่ง)"
)


def load_manifest(manifest_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(manifest_path) if manifest_path else DEFAULT_MANIFEST_PATH
    return json.loads(path.read_text(encoding="utf-8"))


VISUAL_BANK_BACKGROUND_IDS: Tuple[str, ...] = (
    "cafe_day",
    "bedroom_night",
    "living_room_night",
    "classroom_day",
    "library_warm",
    "temple_morning",
    "street_day",
    "convenience_store_night",
    "office_day",
)

CANONICAL_CHARACTER_EMOTIONS: Tuple[str, ...] = (
    "neutral",
    "happy",
    "shock",
    "determined",
    "smirk",
    "serious",
    "worried",
    "tired",
    "angry",
    "sad",
    "laugh",
    "proud",
    "stern",
    "thinking",
    "talk",
    "back",
)

_SEMANTIC_BG_FALLBACK_RULES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("cafe", "coffee", "bistro", "bakery", "canteen", "cafeteria", "food_court", "tea_shop"), "cafe_day"),
    (("exam", "test_room", "auditorium", "assembly", "quiz_hall"), "exam_hall"),
    (("library", "bookstore", "reading_room", "tutor_room", "tutor", "study_hall"), "library_tutor"),
    (("corridor", "hallway", "balcony", "rooftop", "sunset", "stairs", "staircase", "locker", "courtyard", "field", "playground", "gym"), "school_corridor_sunset"),
    (("bedroom", "bed", "dorm", "study_desk", "desk_night", "midnight"), "bedroom_desk_night"),
    (("dining", "kitchen", "breakfast", "dinner", "lunch", "home_table"), "home_dining"),
    (("living", "sofa", "lounge", "condo", "apartment", "home_night", "house_night"), "living_room_night"),
    (("convenience", "7eleven", "minimart", "mart", "store_night", "shop_night"), "convenience_store_night"),
    (("temple", "wat", "shrine", "monk", "sala"), "temple_morning"),
    (("office", "meeting", "conference", "staff_room", "teacher_room", "principal"), "office_day"),
    (("street", "road", "gate", "bus", "bts", "mrt", "train", "station", "park", "market", "sidewalk", "outside", "outdoor", "alley"), "street_day"),
    (("classroom", "class", "school", "lab", "science", "computer_room", "board"), "classroom_day"),
)

_DRIVE_BG_TO_LOCAL_FALLBACK: Dict[str, str] = {
    "cafe_day": "home_dining",
    "bedroom_night": "bedroom_desk_night",
    "living_room_night": "home_dining",
    "classroom_day": "classroom_day",
    "library_warm": "library_tutor",
    "temple_morning": "school_corridor_sunset",
    "street_day": "street_day",
    "convenience_store_night": "street_day",
    "office_day": "classroom_day",
}

_RECURRING_CAST_DEFAULTS: Dict[str, Dict[str, str]] = {
    "jet": {
        "name": "เจ็ต",
        "gender": "male",
        "visual_prompt": "sharp confident Thai high school king-class rival boy in neat white school shirt and dark tie, cool anime webtoon style",
    },
    "tutor_nat": {
        "name": "ติวเตอร์นัท",
        "gender": "male",
        "visual_prompt": "smart friendly young Thai tutor man wearing thin glasses and neat casual polo shirt, warm mentor vibe, anime webtoon style",
    },
    "bank": {
        "name": "แบงค์",
        "gender": "male",
        "visual_prompt": "friendly Thai M.6 high school classmate boy in white Thai school uniform shirt and shorts, lively expression, anime webtoon style",
    },
    "shadow_extra_m": {
        "name": "นักเรียนชาย",
        "gender": "male",
        "visual_prompt": "stylized minimal Thai high school male background classmate silhouette in muted cool grey-blue school uniform, clean 2D webtoon paper cutout",
    },
    "shadow_extra_f": {
        "name": "นักเรียนหญิง",
        "gender": "female",
        "visual_prompt": "stylized minimal Thai high school female background classmate silhouette in muted cool grey-blue school uniform, clean 2D webtoon paper cutout",
    },
    "shadow_crowd": {
        "name": "กลุ่มนักเรียน",
        "gender": "male",
        "visual_prompt": "stylized minimal Thai high school student classmate extra in muted grey-blue school uniform, clean 2D webtoon paper cutout",
    },
}

_FEMALE_CHAR_ID_HINTS: Tuple[str, ...] = (
    "mom",
    "may",
    "mother",
    "girl",
    "woman",
    "sister",
    "aunt",
    "female",
    "extra_f",
    "ploy",
    "fern",
    "pim",
    "mind",
    "mint",
    "fah",
    "nan",
    "praew",
    "cream",
    "kru_female",
    "news_anchor",
    "anchor",
    "je_nuch",
    "je_",
    "mint",
)


def normalize_bg_id(raw_bg: str) -> str:
    """Normalize a background ID: lowercase, strip extension, optional `_16x9`/`-16x9` suffix, and optional `bg_` prefix."""
    s = str(raw_bg or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"\.(?:png|jpe?g|webp)$", "", s)
    s = re.sub(r"[^a-z0-9_]+", "_", s).strip("_")
    s = re.sub(r"_16x9$", "", s)
    if s.startswith("bg_") and len(s) > 3:
        s = s[3:]
    return s


def normalize_prop_id(raw_id: str) -> str:
    """Normalize a prop ID: strip extension and optional leading `prop_` prefix to lowercase snake_case."""
    s = str(raw_id or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"\.(?:png|jpe?g|webp)$", "", s)
    s = re.sub(r"[^a-z0-9_]+", "_", s).strip("_")
    if s.startswith("prop_") and len(s) > 5:
        s = s[5:]
    return s


def resolve_background_id(
    raw_bg: str,
    manifest: Optional[Dict[str, Any]] = None,
    *,
    warn: bool = True,
) -> Tuple[str, bool]:
    """
    Resolve a script background ID against manifest backgrounds + `AFS_Visual_Bank/02_backgrounds`.
    - Strips optional `bg_` prefix, `_16x9` suffix, and image extensions (`bg_penthouse_spotlight_16x9.jpg` <-> `penthouse_spotlight`).
    - Matches full filename, stem, `bg_`-stripped stem, and `_16x9`-stripped stem from manifest entries & aliases.
    - Never raises on unlisted/new background IDs: deterministically maps to closest valid ID and logs warning.
    Returns `(resolved_id, was_fallback)`.
    """
    raw_clean = str(raw_bg or "").strip()
    raw_low = raw_clean.lower()
    norm = normalize_bg_id(raw_clean)
    exact_map: Dict[str, str] = {}
    for b in (manifest or {}).get("backgrounds", []) or []:
        if not isinstance(b, dict) or not b.get("id"):
            continue
        bid = str(b["id"]).strip()
        canon_norm = normalize_bg_id(bid)
        if canon_norm:
            exact_map[canon_norm] = bid
        exact_map[bid.lower()] = bid
        for alias in (b.get("aliases") or []):
            a_str = str(alias or "").strip().lower()
            if a_str:
                exact_map[a_str] = bid
                a_norm = normalize_bg_id(a_str)
                if a_norm:
                    exact_map.setdefault(a_norm, bid)
        d_name = str(b.get("drive_name") or "").strip().lower()
        if d_name:
            exact_map[d_name] = bid
            d_stem = Path(d_name).stem.lower()
            if d_stem:
                exact_map[d_stem] = bid
            d_norm = normalize_bg_id(d_name)
            if d_norm:
                exact_map.setdefault(d_norm, bid)
    known_bgs = set(exact_map.keys()) | set(VISUAL_BANK_BACKGROUND_IDS)

    if not norm and not raw_low:
        return exact_map.get("classroom_day", "classroom_day"), True

    if raw_low in exact_map:
        return exact_map[raw_low], False

    if norm in known_bgs:
        return exact_map.get(norm, norm), False

    try:
        from .skill_reuse_registry import parse_3d_room_bg_spec as _parse_3d_bg

        if _parse_3d_bg(norm) is not None:
            return norm, False
    except Exception:
        pass

    mapped = ""
    for keywords, target in _SEMANTIC_BG_FALLBACK_RULES:
        if any(kw in norm for kw in keywords):
            mapped = target
            break
    if not mapped:
        if any(tok in norm for tok in ("night", "evening", "dark", "late", "midnight")):
            mapped = "bedroom_desk_night"
        else:
            mapped = "classroom_day"

    if mapped not in known_bgs:
        mapped = exact_map.get("classroom_day") or next(iter(sorted(known_bgs)), "classroom_day")
    else:
        mapped = exact_map.get(mapped, mapped)

    if warn:
        print(f"⚠️ [Mode 12 Parser] Unknown background id '{raw_bg}' -> mapped to '{mapped}'", flush=True)
    return mapped, True


def resolve_local_fallback_bg(bg_id: str, local_bg_ids: Optional[List[str]] = None) -> str:
    """Map any Drive/visual-bank or unlisted bg_id deterministically to an existing local manifest background."""
    norm = normalize_bg_id(bg_id)
    avail = [str(x).strip() for x in (local_bg_ids or []) if str(x).strip()]
    avail_by_norm = {normalize_bg_id(x): x for x in avail}
    if norm in avail_by_norm:
        return avail_by_norm[norm]
    direct = _DRIVE_BG_TO_LOCAL_FALLBACK.get(norm)
    if direct and normalize_bg_id(direct) in avail_by_norm:
        return avail_by_norm[normalize_bg_id(direct)]
    for keywords, target in _SEMANTIC_BG_FALLBACK_RULES:
        if any(kw in norm for kw in keywords):
            cand = _DRIVE_BG_TO_LOCAL_FALLBACK.get(target, target)
            if normalize_bg_id(cand) in avail_by_norm:
                return avail_by_norm[normalize_bg_id(cand)]
    if any(tok in norm for tok in ("night", "evening", "dark", "late", "midnight")) and "bedroom_desk_night" in avail_by_norm:
        return avail_by_norm["bedroom_desk_night"]
    return avail_by_norm.get("classroom_day") or (avail[0] if avail else "classroom_day")


def _infer_dynamic_cast_spec(cid: str, emotions: Optional[List[str]] = None) -> Dict[str, Any]:
    """Build a normalized auto-cast spec for recurring/extra characters not yet in manifest.json."""
    clean_id = re.sub(r"[^a-z0-9_]+", "_", str(cid or "").strip().lower()).strip("_")
    preset = _RECURRING_CAST_DEFAULTS.get(clean_id)
    if preset:
        name = preset["name"]
        gender = preset["gender"]
        visual_prompt = preset["visual_prompt"]
    else:
        is_female = clean_id.endswith("_f") or any(h in clean_id for h in _FEMALE_CHAR_ID_HINTS)
        gender = "female" if is_female else "male"
        name = clean_id
        visual_prompt = (
            f"Thai high school webtoon female character named {clean_id}, modern casual or school uniform outfit"
            if is_female
            else f"Thai high school webtoon male character named {clean_id}, modern casual or school uniform outfit"
        )
    emo_list: List[str] = ["neutral"]
    for e in emotions or []:
        ec = re.sub(r"[^a-z0-9_]+", "_", str(e or "").strip().lower()).strip("_")
        if ec and ec not in emo_list:
            emo_list.append(ec)
    return {
        "id": clean_id,
        "name": name,
        "gender": gender,
        "visual_prompt": visual_prompt,
        "emotions": emo_list,
    }


_STRAY_SPEAKER_TAG_RE = re.compile(r"\[[a-zA-Z0-9_]+\|[^\]\n]*\|[^\]\n]*\]\s*")
_MD_TABLE_SEP_INLINE_RE = re.compile(r"\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?")


def sanitize_thai_narration(text: str) -> str:
    """Clean narration per AGENTS.md: strip stray bracket tags/markdown table rules, stacked ?/!, and normalize spacing."""
    s = (text or "").strip()
    s = _STRAY_SPEAKER_TAG_RE.sub("", s)
    s = _MD_TABLE_SEP_INLINE_RE.sub(" ", s)
    s = re.sub(r"[?!]{2,}", "", s)
    s = s.replace("?", "").replace("!", "")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def looks_like_narration(text: str, speaker: str = "") -> bool:
    """
    Detect 1st-person inner monologue or 3rd-person action/reported-speech narration
    that MUST always be spoken by `speaker: "narrator"` and NEVER by character voices.
    """
    s = sanitize_thai_narration(text)
    if not s:
        return False
    spk = str(speaker or "").strip().lower()
    if _THIRD_PERSON_NARRATION_RE.search(s):
        return True
    if _REPORTED_SPEECH_RE.search(s):
        return True
    if spk in ("may", "mom", "ton", "kru_somchai") and _FIRST_PERSON_PHOM_RE.search(s):
        return True
    if spk == "pete" and _PROTAGONIST_NARRATION_START_RE.search(s):
        return True
    return False


_INLINE_SFX_RE = re.compile(r"\[sfx\s*=\s*([a-zA-Z0-9_-]+)\]", re.IGNORECASE)


def extract_inline_sfx_from_text(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Strip `[sfx=<sfx_id>]` tags from line text and return `(clean_text, [{sfx, position_ratio}])`."""
    raw = str(text or "")
    if "[sfx" not in raw.lower():
        return raw, []
    events: List[Dict[str, Any]] = []
    parts: List[str] = []
    last = 0
    for m in _INLINE_SFX_RE.finditer(raw):
        parts.append(raw[last : m.start()])
        before_len = len(re.sub(r"\s+", "", "".join(parts)))
        sfx_id = re.sub(r"[^a-z0-9_]+", "_", m.group(1).strip().lower()).strip("_")
        if sfx_id and sfx_id != "none":
            events.append({"sfx": sfx_id, "_pos": before_len})
        last = m.end()
    parts.append(raw[last:])
    clean = re.sub(r"\s{2,}", " ", "".join(parts)).strip()
    total_chars = max(1, len(re.sub(r"\s+", "", clean)))
    for ev in events:
        pos = int(ev.pop("_pos", 0))
        ev["position_ratio"] = round(max(0.0, min(1.0, pos / float(total_chars))), 3)
    return clean, events


def enforce_narrator_speaker_rule(
    line: Dict[str, Any],
    valid_chars: Optional[Dict[str, set]] = None,
) -> Dict[str, Any]:
    """
    Enforce the HARD RULE:
    - ALL narration / 1st-person inner monologue / 3rd-person action descriptions MUST be `speaker: "narrator"`.
    - Character voices (`pete`, `may`, `ton`, `kru_somchai`, `mom`, plus any `> CAST:` custom characters)
      are ONLY used for spoken `dialogue`.
    - Inline `[sfx=<sfx_id>]` tags are stripped cleanly from spoken/subtitle text and stored in `inline_sfx`.
    """
    raw_text_no_sfx, extracted_sfx = extract_inline_sfx_from_text(str(line.get("text") or ""))
    existing_sfx = list(line.get("inline_sfx") or [])
    inline_sfx = existing_sfx + [ev for ev in extracted_sfx if ev not in existing_sfx]

    clean_text = sanitize_thai_narration(raw_text_no_sfx)
    raw_speaker = str(line.get("speaker") or "narrator").strip().lower()
    raw_type = str(line.get("type") or "").strip().lower()

    allowed_speakers = set(VALID_SPEAKERS)
    if valid_chars:
        allowed_speakers.update(str(k).strip().lower() for k in valid_chars.keys() if k)

    if raw_type not in VALID_LINE_TYPES:
        raw_type = "narration" if raw_speaker == "narrator" else "dialogue"

    if raw_type == "narration" or raw_speaker == "narrator" or raw_speaker not in allowed_speakers:
        speaker = "narrator"
        line_type = "narration"
    elif looks_like_narration(clean_text, raw_speaker):
        speaker = "narrator"
        line_type = "narration"
    else:
        speaker = raw_speaker
        line_type = "dialogue"

    emotion = str(line.get("emotion") or "neutral").strip().lower() or "neutral"
    if valid_chars and speaker in valid_chars and emotion not in valid_chars[speaker]:
        emotion = "neutral"

    out_line: Dict[str, Any] = {
        "speaker": speaker,
        "type": line_type,
        "text": clean_text,
        "emotion": emotion,
    }
    if inline_sfx:
        out_line["inline_sfx"] = inline_sfx
    return out_line


def normalize_shot_lines(
    shot: Dict[str, Any],
    manifest: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Return a validated, strictly speaker-separated ordered `lines` list for a shot.
    Supports both the upgraded multi-line `lines` schema and legacy single-narration shots.
    """
    valid_chars = (
        {c["id"]: set(c.get("emotions", {}).keys()) for c in manifest.get("characters", [])}
        if manifest
        else None
    )
    raw_lines = shot.get("lines")
    out: List[Dict[str, Any]] = []
    if isinstance(raw_lines, list) and raw_lines:
        for item in raw_lines:
            if not isinstance(item, dict):
                continue
            norm = enforce_narrator_speaker_rule(item, valid_chars=valid_chars)
            if norm["text"]:
                out.append(norm)
    if out:
        return out

    # Legacy fallback: synthesize a single normalized line from `shot["narration"]`
    legacy_text = sanitize_thai_narration(str(shot.get("narration") or ""))
    if not legacy_text:
        return []
    legacy_speaker = str(shot.get("speaker") or "narrator").strip().lower()
    default_emo = "neutral"
    for ch in shot.get("characters") or []:
        if ch.get("id") == legacy_speaker and ch.get("emotion"):
            default_emo = str(ch["emotion"])
            break
    # Legacy shots without explicit `lines` are treated as narration unless clearly non-narrative character speech
    legacy_type = (
        "narration"
        if (legacy_speaker == "narrator" or looks_like_narration(legacy_text, legacy_speaker) or _FIRST_PERSON_PHOM_RE.search(legacy_text))
        else "dialogue"
    )
    return [
        enforce_narrator_speaker_rule(
            {
                "speaker": legacy_speaker,
                "type": legacy_type,
                "text": legacy_text,
                "emotion": default_emo,
            },
            valid_chars=valid_chars,
        )
    ]


def join_lines_text(lines: List[Dict[str, Any]]) -> str:
    """Join a shot's ordered lines into a clean combined Thai string."""
    return sanitize_thai_narration(" ".join(str(ln.get("text") or "").strip() for ln in lines if ln.get("text")))


_PROTECTED_THAI_UNITS: Tuple[str, ...] = tuple(
    sorted(
        {
            "TGAT/TPAT",
            "A-Level",
            "O-NET",
            "TGAT",
            "TPAT",
            "TCAS",
            "ทีแกท",
            "ทีแพท",
            "ทีแคส",
            "เอเลเวล",
            "ม.6",
            "ม.5",
            "ม.4",
            "ครูสมชาย",
            "ครู สมชาย",
            "อาจารย์สมชาย",
            "พี่เมย์",
            "พี่พีท",
            "ไอ้ต้น",
            "แม่พีท",
            "น้องเมย์",
            "สามสิบวัน",
            "สามสิบ",
            "ยี่สิบ",
            "สี่สิบ",
            "ห้าสิบ",
            "หกสิบ",
            "เจ็ดสิบ",
            "แปดสิบ",
            "เก้าสิบ",
            "แดงเถือก",
            "โดนแดด",
            "โดน แดด",
            "ห้องสอบ",
            "ห้องเรียน",
            "โต๊ะเรียน",
            "กระดาษคำตอบ",
            "ข้อสอบ",
            "คะแนนสอบ",
            "ป้ายแขวน",
            "ย้อนเวลา",
            "ปฏิทิน",
            "อนาคต",
            "ความฝัน",
            "ตั้งใจ",
            "สอบติด",
            "สอบตก",
            "เพื่อนสนิท",
            "นักเรียน",
            "โรงเรียน",
            "มหาวิทยาลัย",
            "ตารางอ่านหนังสือ",
            "สมุดโน้ต",
            "หน้าต่าง",
            "แสงแดด",
            "วันแรก",
            "วันสุดท้าย",
            "ทั้งห้อง",
            "ทุกคน",
            "ทั้งที่วินาทีก่อน",
            "วินาทีก่อน",
            "ทีแกต",
            "ทีแพต",
            "นี่หว่า",
            "แคลคูลัส",
            "ชีตสรุป",
        },
        key=len,
        reverse=True,
    )
)

_PROTECTED_UNIT_RE = re.compile(
    "("
    + "|".join(re.escape(u) for u in _PROTECTED_THAI_UNITS)
    + r"|[A-Za-z0-9][A-Za-z0-9/._-]*"
    + ")"
)

_THAI_NON_BREAK_PREFIXES = {
    "ครู",
    "อาจารย์",
    "พี่",
    "น้อง",
    "คุณ",
    "แม่",
    "พ่อ",
    "ไอ้",
    "โดน",
    "ถูก",
    "ความ",
    "การ",
    "ที่",
    "ทั้ง",
    "ทั้งที่",
    "สาม",
    "ยี่",
    "สี่",
    "ห้า",
    "หก",
    "เจ็ด",
    "แปด",
    "เก้า",
    "ไม่",
    "ยัง",
    "กำลัง",
    "ต้อง",
    "อยาก",
    "เคย",
}

_THAI_CLAUSE_STARTERS: Tuple[str, ...] = (
    "เพราะว่า",
    "สำหรับ",
    "เหมือน",
    "แต่ว่า",
    "ทั้งที่",
    "ตั้งแต่",
    "จนถึง",
    "ก่อนที่",
    "หลังจาก",
    "ระหว่าง",
    "เพราะ",
    "เมื่อ",
    "ถ้า",
    "แต่",
    "และ",
    "หรือ",
    "เพื่อ",
    "จาก",
    "กับ",
    "ของ",
    "ใน",
    "ที่",
    "ว่า",
    "ให้",
    "จะ",
    "ก็",
    "แล้ว",
    "อยู่",
    "เป็น",
    "มี",
    "ตอน",
    "จน",
    "เลย",
    "จึง",
    "คือ",
    "ด้วย",
    "ไป",
    "มา",
)

_THAI_COMBINING_RE = re.compile(r"^[\u0E30-\u0E3A\u0E47-\u0E4E]+$")
_THAI_CHAR_RE = re.compile(r"[\u0E00-\u0E7F]")


def _split_unprotected_thai_fallback(span: str) -> List[str]:
    """Rule-based Thai word/clause splitter used when pythainlp is unavailable."""
    if not span:
        return []
    parts: List[str] = []
    for chunk in re.findall(r"\s+|\S+", span):
        if chunk.isspace() or len(chunk) <= 10 or not _THAI_CHAR_RE.search(chunk):
            parts.append(chunk)
            continue
        # Split long spaceless Thai runs only BEFORE recognized clause/word starters
        # and never leave a 1-3 char orphan fragment.
        n = len(chunk)
        cut_points: List[int] = [0]
        i = 4
        while i < n - 3:
            matched_starter = False
            for st in _THAI_CLAUSE_STARTERS:
                if chunk.startswith(st, i):
                    prev_seg = chunk[cut_points[-1] : i]
                    # Do not split right after a non-breaking prefix or combining mark
                    if prev_seg and prev_seg not in _THAI_NON_BREAK_PREFIXES and not prev_seg.endswith(("ที่", "โดน", "ครู", "สาม", "ความ", "การ")):
                        cut_points.append(i)
                        i += max(len(st), 3)
                        matched_starter = True
                        break
            if not matched_starter:
                i += 1
        cut_points.append(n)
        for a, b in zip(cut_points, cut_points[1:]):
            seg = chunk[a:b]
            if seg:
                parts.append(seg)
    return parts


def _tokenize_thai_atomic(clean: str) -> List[str]:
    """
    Tokenize Thai subtitle text into indivisible word/phrase units:
    - Preserves protected terms (`ทีแกท`, `สามสิบ`, `ครูสมชาย`, `โดนแดด`, `TGAT/TPAT`, etc.)
    - Uses `pythainlp.word_tokenize(engine="newmm")` when installed, else clause-boundary rules
    - Merges any dangling 1-char Thai consonant/combining-mark fragment back into its word
    - Binds non-breaking prefixes (`ครู`, `โดน`, `สาม`, `ที่`, etc.) to their immediately following word
    """
    raw_tokens: List[str] = []
    pos = 0
    for m in _PROTECTED_UNIT_RE.finditer(clean):
        if m.start() > pos:
            sub = clean[pos : m.start()]
            if _thai_tokenize is not None:
                raw_tokens.extend(_thai_tokenize(sub, engine="newmm", keep_whitespace=True))
            else:
                raw_tokens.extend(_split_unprotected_thai_fallback(sub))
        raw_tokens.append(m.group(0))
        pos = m.end()
    if pos < len(clean):
        sub = clean[pos:]
        if _thai_tokenize is not None:
            raw_tokens.extend(_thai_tokenize(sub, engine="newmm", keep_whitespace=True))
        else:
            raw_tokens.extend(_split_unprotected_thai_fallback(sub))

    # Merge any dangling 1-char Thai fragment or combining mark back into the preceding non-space token
    merged_frags: List[str] = []
    for tok in raw_tokens:
        if not tok:
            continue
        if tok.isspace():
            merged_frags.append(" ")
            continue
        is_tiny_thai = (
            _THAI_COMBINING_RE.match(tok) is not None
            or (len(tok) == 1 and _THAI_CHAR_RE.match(tok) is not None and tok not in ("ณ", "ๆ"))
        )
        if is_tiny_thai and merged_frags and not merged_frags[-1].isspace():
            merged_frags[-1] += tok
        else:
            merged_frags.append(tok)

    # Bind tight non-breaking prefixes (e.g. `ครู` + `สมชาย`, `โดน` + `แดด`, `สาม` + `สิบ`,
    # even across a single space like `ครู สมชาย` or `โดน แดด`) into indivisible subtitle units
    units: List[str] = []
    idx = 0
    n = len(merged_frags)
    while idx < n:
        cur = merged_frags[idx]
        if cur.isspace():
            if units and not units[-1].endswith(" "):
                units[-1] += " "
            idx += 1
            continue
        while cur in _THAI_NON_BREAK_PREFIXES and idx + 1 < n:
            if not merged_frags[idx + 1].isspace():
                cur = cur + merged_frags[idx + 1]
                idx += 1
            elif idx + 2 < n and not merged_frags[idx + 2].isspace() and cur in ("ครู", "อาจารย์", "พี่", "น้อง", "แม่", "พ่อ", "โดน", "ถูก"):
                cur = cur + " " + merged_frags[idx + 2]
                idx += 2
            else:
                break
        units.append(cur)
        idx += 1

    return [u for u in units if u.strip()]


def split_thai_subtitle_lines(text: str, max_chars: int = 44) -> List[str]:
    """
    Split Thai narration into balanced 1-line subtitle chunks on word/phrase boundaries
    via `engine.shared_voice_sub`:
    - Never splits mid-word (protects `ยอดพรีออเดอร์`, `พรีออเดอร์`, `ทีแกท`, `สามสิบ`, `ครูสมชาย`, `โดนแดด`, etc.)
    - Never leaves a 1-word orphan line when rebalancing is possible
    """
    from ..shared_voice_sub import split_thai_subtitle_lines as _shared_split_thai_subtitle_lines

    clean = sanitize_thai_narration(text)
    if not clean:
        return []
    return _shared_split_thai_subtitle_lines(clean, max_chars=max_chars, tokenize_fn=_thai_tokenize)


def validate_shot(
    shot: Dict[str, Any],
    manifest: Dict[str, Any],
    extra_cast: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """Validate a single shot dictionary against manifest & Mode 12 schema."""
    errors: List[str] = []
    tpl = shot.get("template")
    if tpl not in ALL_SHOT_TEMPLATES:
        errors.append(f"Invalid shot template: {tpl!r}")

    valid_bgs = {normalize_bg_id(b["id"]) for b in manifest.get("backgrounds", []) if isinstance(b, dict) and b.get("id")}
    valid_bgs.update(VISUAL_BANK_BACKGROUND_IDS)
    valid_props = {p["id"] for p in manifest.get("props", []) if isinstance(p, dict) and p.get("id")}
    valid_props_norm = {normalize_prop_id(pid) for pid in valid_props if normalize_prop_id(pid)}
    valid_chars = {c["id"]: set(c.get("emotions", {}).keys()) for c in manifest.get("characters", [])}
    allowed_speakers = set(VALID_SPEAKERS)
    allowed_speakers.update(valid_chars.keys())
    for c_spec in extra_cast or []:
        if not isinstance(c_spec, dict):
            continue
        cid = str(c_spec.get("id") or "").strip().lower()
        if not cid:
            continue
        emos = {str(e).strip().lower() for e in (c_spec.get("emotions") or ["neutral"]) if str(e).strip()}
        emos.add("neutral")
        valid_chars.setdefault(cid, set()).update(emos)
        allowed_speakers.add(cid)

    bg = shot.get("bg")
    bg_norm = normalize_bg_id(str(bg or ""))
    _is_3d_room_bg = False
    if bg_norm and bg_norm not in valid_bgs:
        try:
            from .skill_reuse_registry import parse_3d_room_bg_spec as _parse_3d_bg_val

            _is_3d_room_bg = _parse_3d_bg_val(bg_norm) is not None
        except Exception:
            _is_3d_room_bg = False
    if not bg_norm or (bg_norm not in valid_bgs and not _is_3d_room_bg):
        errors.append(f"Unknown background id: {bg!r}")

    for ch in shot.get("characters", []):
        cid = ch.get("id")
        emo = ch.get("emotion", "neutral")
        if cid not in valid_chars:
            errors.append(f"Unknown character id: {cid!r}")
        elif emo not in valid_chars[cid]:
            errors.append(f"Unknown emotion {emo!r} for character {cid!r}")

    for prop_id in shot.get("props", []):
        if prop_id not in valid_props and normalize_prop_id(str(prop_id or "")) not in valid_props_norm:
            errors.append(f"Unknown prop id: {prop_id!r}")

    raw_lines = shot.get("lines")
    if raw_lines is not None:
        if not isinstance(raw_lines, list) or not raw_lines:
            errors.append("Shot lines must be a non-empty list when provided")
        else:
            for li, ln in enumerate(raw_lines, start=1):
                if not isinstance(ln, dict):
                    errors.append(f"Line {li} must be a dict")
                    continue
                l_spk = str(ln.get("speaker") or "").strip().lower()
                l_type = str(ln.get("type") or "").strip().lower()
                l_text = str(ln.get("text") or "").strip()
                l_emo = str(ln.get("emotion") or "neutral").strip().lower()
                if l_spk not in allowed_speakers:
                    errors.append(f"Line {li} invalid speaker: {l_spk!r}")
                if l_type not in VALID_LINE_TYPES:
                    errors.append(f"Line {li} invalid type: {l_type!r}")
                if not l_text:
                    errors.append(f"Line {li} text cannot be empty")
                # HARD RULE: narration MUST ALWAYS be speaker="narrator", dialogue MUST be a character
                if l_type == "narration" and l_spk != "narrator":
                    errors.append(f"Line {li} narration must use speaker='narrator', got {l_spk!r}")
                if l_type == "dialogue" and l_spk == "narrator":
                    errors.append(f"Line {li} dialogue must use a character speaker, not 'narrator'")
                if l_type == "dialogue" and l_spk in CHARACTER_SPEAKERS and looks_like_narration(l_text, l_spk):
                    errors.append(f"Line {li} looks like narration/inner monologue and must use speaker='narrator', got {l_spk!r}")
                if l_spk in valid_chars and l_emo not in valid_chars[l_spk]:
                    errors.append(f"Line {li} unknown emotion {l_emo!r} for speaker {l_spk!r}")

    narration = str(shot.get("narration", "")).strip()
    if not narration and not (isinstance(raw_lines, list) and any(str(x.get("text", "")).strip() for x in raw_lines if isinstance(x, dict))):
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

    extra_cast = bible.get("cast") if isinstance(bible.get("cast"), list) else None
    for ci, ch in enumerate(chapters, start=1):
        if not ch.get("title"):
            errors.append(f"Chapter {ci} missing title")
        shots = ch.get("shots")
        if not isinstance(shots, list) or not shots:
            errors.append(f"Chapter {ci} has no shots")
            continue
        for si, sh in enumerate(shots, start=1):
            for err in validate_shot(sh, manifest, extra_cast=extra_cast):
                errors.append(f"Ch{ci} Shot{si}: {err}")
    return errors


def _make_line(speaker: str, line_type: str, text: str, emotion: str = "neutral") -> Dict[str, str]:
    return enforce_narrator_speaker_rule(
        {
            "speaker": speaker,
            "type": line_type,
            "text": text,
            "emotion": emotion,
        }
    )


_NON_VISIBLE_DIALOGUE_SPEAKERS = frozenset(
    {"", "narrator", "news_anchor", "anchor", "news", "reporter", "ผู้ประกาศข่าว"}
)


def auto_inject_dialogue_speakers(
    shot: Dict[str, Any],
    *,
    valid_chars: Optional[Dict[str, set]] = None,
    max_actors: int = 2,
) -> List[Dict[str, Any]]:
    """
    Ensure every non-narrator, non-news_anchor dialogue speaker in `shot["lines"]`
    is present in `shot["characters"]` (capped at `max_actors` visible actors) so
    a speaking character is never invisible on-screen.
    """
    lines = shot.get("lines") or []
    chars = [dict(c) for c in (shot.get("characters") or []) if isinstance(c, dict) and c.get("id")]
    existing_ids = {str(c["id"]).strip().lower() for c in chars}
    used_slots = {str(c.get("slot") or "").strip().lower() for c in chars}

    def _pick_slot() -> str:
        if not chars:
            return "left"
        if "right" not in used_slots:
            return "right"
        if "left" not in used_slots:
            return "left"
        return "center" if "center" not in used_slots else "right"

    dialogue_speakers: List[Tuple[str, str]] = []
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        ltype = str(ln.get("type") or "").strip().lower()
        spk = str(ln.get("speaker") or "").strip().lower()
        if not spk or spk in _NON_VISIBLE_DIALOGUE_SPEAKERS:
            continue
        if ltype and ltype != "dialogue":
            continue
        if valid_chars is not None and spk not in valid_chars:
            continue
        if spk not in existing_ids and all(s != spk for s, _ in dialogue_speakers):
            emo = str(ln.get("emotion") or "neutral").strip().lower() or "neutral"
            if valid_chars is not None and spk in valid_chars and emo not in valid_chars[spk]:
                emo = "neutral"
            dialogue_speakers.append((spk, emo))

    for spk, _emo in dialogue_speakers:
        if len(chars) < max_actors:
            slot = _pick_slot()
            chars.append({"id": spk, "emotion": "neutral", "slot": slot})
            existing_ids.add(spk)
            used_slots.add(slot)
        else:
            # Replace a non-speaking extra character if one exists so the actual speaker is visible
            active_spk_set = {
                str(ln.get("speaker") or "").strip().lower()
                for ln in lines
                if isinstance(ln, dict) and str(ln.get("type") or "").strip().lower() == "dialogue"
            }
            replace_idx = None
            for i in range(len(chars) - 1, -1, -1):
                cid = str(chars[i].get("id") or "").strip().lower()
                if cid not in active_spk_set:
                    replace_idx = i
                    break
            if replace_idx is not None:
                old_slot = str(chars[replace_idx].get("slot") or "right")
                old_id = str(chars[replace_idx].get("id") or "").strip().lower()
                existing_ids.discard(old_id)
                chars[replace_idx] = {"id": spk, "emotion": "neutral", "slot": old_slot}
                existing_ids.add(spk)

    shot["characters"] = chars
    return shot["characters"]


def _finalize_shot_lines(shot: Dict[str, Any], manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    lines = normalize_shot_lines(shot, manifest=manifest)
    shot["lines"] = lines
    shot["narration"] = join_lines_text(lines)
    if lines:
        shot["speaker"] = lines[0]["speaker"]
    valid_chars = (
        {str(c["id"]).strip().lower(): set((c.get("emotions") or {}).keys()) for c in (manifest.get("characters") or []) if isinstance(c, dict) and c.get("id")}
        if isinstance(manifest, dict)
        else None
    )
    auto_inject_dialogue_speakers(shot, valid_chars=valid_chars, max_actors=2)
    return shot


def _build_smoke_preview_chapters(topic: str) -> List[Dict[str, Any]]:
    """
    Gripping ~45-60s 2-chapter Thai webtoon drama preview showcasing ALL 7 shot templates,
    strict narrator vs. character dialogue separation, snappy pete/may banter, and a cliffhanger.
    Ideal for `--target_minutes 1` smoke tests and live Telegram Topic 12 QA!
    """
    chapters: List[Dict[str, Any]] = [
        {
            "chapter_id": 1,
            "title": "บทที่ 1 ย้อนเวลากลับมา 30 วันก่อนสอบ",
            "bgm": "tense_clock",
            "shots": [
                {
                    "shot_id": "ch01_s01",
                    "template": "eyelid_wakeup",
                    "bg": "classroom_day",
                    "speaker": "narrator",
                    "characters": [{"id": "pete", "emotion": "shock", "slot": "center"}],
                    "props": ["alarm_clock"],
                    "bgm": "tense_clock",
                    "sfx": "school_bell",
                    "lines": [
                        _make_line("narrator", "narration", "เสียงกริ่งโรงเรียนกระชากผมตื่นบนโต๊ะ ม.6 ทั้งที่วินาทีก่อนผมเพิ่งสอบตกทีแคสจนหมดอนาคต", "shock"),
                        _make_line("pete", "dialogue", "เดี๋ยวนะ นี่มันห้องเรียนเดิมเมื่อเดือนก่อนนี่หว่า", "shock"),
                    ],
                },
                {
                    "shot_id": "ch01_s02",
                    "template": "hanging_profile_card",
                    "bg": "classroom_day",
                    "speaker": "narrator",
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
                    "lines": [
                        _make_line("narrator", "narration", "ผมคว้ามือถือดูวันที่ ตัวเลขแดงเถือกย้ำชัดว่าผมย้อนเวลากลับมาก่อนสอบจริงสามสิบวันเป๊ะ", "determined"),
                    ],
                },
                {
                    "shot_id": "ch01_s03",
                    "template": "spotlight_monologue",
                    "bg": "classroom_day",
                    "speaker": "narrator",
                    "characters": [
                        {"id": "pete", "emotion": "smirk", "slot": "center"},
                        {"id": "ton", "emotion": "neutral", "slot": "bg_left"},
                        {"id": "may", "emotion": "neutral", "slot": "bg_right"},
                    ],
                    "props": [],
                    "bgm": "tense_clock",
                    "sfx": "heartbeat",
                    "lines": [
                        _make_line("narrator", "narration", "ชาติก่อนผมพังเพราะอ่านมั่วไร้แผน แต่รอบนี้ผมจำจุดออกข้อสอบโหดทุกชุดได้ขึ้นใจ", "smirk"),
                        _make_line("ton", "dialogue", "เห้ยพีท นั่งยิ้มมุมปากคนเดียวเป็นอะไรวะ โดนแดดเผาสมองเหรอ", "laugh"),
                    ],
                },
                {
                    "shot_id": "ch01_s04",
                    "template": "paper_slam_montage",
                    "bg": "bedroom_desk_night",
                    "speaker": "narrator",
                    "characters": [{"id": "pete", "emotion": "determined", "slot": "left"}],
                    "props": ["exam_score_sheet", "pencil_highlighter"],
                    "slam_papers": [
                        {"label": "TGAT1 อังกฤษ", "score": "42 → 88"},
                        {"label": "TPAT3 ความถนัด", "score": "38 → 84"},
                        {"label": "A-Level คณิต 1", "score": "31 → 79"},
                    ],
                    "bgm": "study_focus",
                    "sfx": "paper_slam",
                    "lines": [
                        _make_line("narrator", "narration", "คืนแรกผมกางข้อสอบเก่าสามชุดรวด แยกกับดักทีแกท ทีแพท และคณิตออกทีละบทแบบไม่ยอมหลับ", "determined"),
                    ],
                },
            ],
        },
        {
            "chapter_id": 2,
            "title": "บทที่ 2 เดิมพันห้องติวกับตัวท็อป",
            "bgm": "study_focus",
            "shots": [
                {
                    "shot_id": "ch02_s01",
                    "template": "two_shot_dialogue",
                    "bg": "library_tutor",
                    "speaker": "narrator",
                    "characters": [
                        {"id": "pete", "emotion": "smirk", "slot": "left"},
                        {"id": "may", "emotion": "shock", "slot": "right"},
                    ],
                    "props": ["stack_books"],
                    "bgm": "study_focus",
                    "sfx": "pen_write",
                    "lines": [
                        _make_line("narrator", "narration", "บ่ายวันต่อมา เมย์ตัวท็อปของห้องจ้องกระดาษทดที่ผมเพิ่งปิดเกมในสองนาทีจนตาค้าง", "neutral"),
                        _make_line("may", "dialogue", "เดี๋ยวนะพีท นายไปซุ่มอ่านโจทย์ข้อนี้มาจากไหน ปกติแค่เห็นสูตรก็หลับแล้วนะ", "shock"),
                        _make_line("pete", "dialogue", "แค่จับทางข้อสอบได้นิดหน่อย ลองดูบรรทัดที่สามสิ เมย์คิดอ้อมไปสองรอบเลยนะ", "smirk"),
                        _make_line("may", "dialogue", "บ้าไปแล้ว วิธีลัดแบบนี้แม้แต่คอร์สติวแพงๆ ยังไม่เคยสอนเลยนะพีท", "serious"),
                    ],
                },
                {
                    "shot_id": "ch02_s02",
                    "template": "group_classroom_pan",
                    "bg": "classroom_day",
                    "speaker": "narrator",
                    "characters": [
                        {"id": "ton", "emotion": "laugh", "slot": "pan_1"},
                        {"id": "pete", "emotion": "happy", "slot": "pan_2"},
                        {"id": "may", "emotion": "smirk", "slot": "pan_3"},
                        {"id": "kru_somchai", "emotion": "proud", "slot": "pan_4"},
                    ],
                    "props": [],
                    "bgm": "warm_nostalgic",
                    "sfx": "none",
                    "lines": [
                        _make_line("narrator", "narration", "ผลสอบย่อยเช้าวันนั้นทำเอาทั้งห้องฮือฮา จนครูสมชายต้องเดินมาดูคะแนนด้วยตัวเอง", "happy"),
                        _make_line("kru_somchai", "dialogue", "ทำได้ดีมากพีท ถ้ายังรักษามาตรฐานนี้ไว้ได้ คณะในฝันไม่ไกลเกินเอื้อมแน่", "proud"),
                        _make_line("ton", "dialogue", "เฮ้ย เอาจริงดิเพื่อน สอนกูบ้างอย่าทิ้งกันไว้ข้างหลังนะเว้ย", "shock"),
                    ],
                },
                {
                    "shot_id": "ch02_s03",
                    "template": "prop_closeup",
                    "bg": "bedroom_desk_night",
                    "speaker": "narrator",
                    "characters": [],
                    "props": ["countdown_calendar"],
                    "prop_caption": {
                        "tag": "นับถอยหลังวันสอบ",
                        "headline": "เหลืออีก 29 วัน",
                        "subline": "แต่พรุ่งนี้มีกับดักที่เปลี่ยนไปจากชาติก่อน",
                    },
                    "bgm": "emotional_piano",
                    "sfx": "clock_tick",
                    "lines": [
                        _make_line("narrator", "narration", "ผมขีดฆ่าวันแรกทิ้งอย่างมั่นใจ แต่ผมยังไม่รู้เลยว่าพรุ่งนี้ข้อสอบกำลังจะมีกับดักที่เปลี่ยนไปจากชาติก่อนทั้งหมด", "determined"),
                    ],
                },
            ],
        },
    ]
    for ch in chapters:
        for sh in ch["shots"]:
            _finalize_shot_lines(sh)
    return chapters


def _build_full_series_chapters(topic: str, target_minutes: int) -> List[Dict[str, Any]]:
    """
    Rich multi-chapter Thai webtoon drama generator scaling cleanly to target_minutes (2..45 min).
    Uses strict narrator vs. character dialogue separation with snappy multi-turn conversations.
    For 25+ minutes, generates full dramatic chapters totaling ~8,500-12,000 Thai chars.
    """
    arc_templates = [
        (
            "บทที่ 1 เสียงกริ่งที่ย้อนเข็มนาฬิกากลับมา 30 วัน",
            "tense_clock",
            "classroom_day",
            [
                (
                    "eyelid_wakeup",
                    [{"id": "pete", "emotion": "shock", "slot": "center"}],
                    ["alarm_clock"],
                    "school_bell",
                    [
                        ("narrator", "narration", "เสียงพัดลมเพดานกับกริ่งเข้าแถวกระชากผมสะดุ้งตื่นกลางโต๊ะ ม.6 ทั้งที่วินาทีก่อนผมเพิ่งนั่งมองหน้าจอสอบตกทีแคส", "shock"),
                        ("pete", "dialogue", "เดี๋ยวนะ นี่มันห้องเรียนเดิมเมื่อสามสิบวันก่อนนี่หว่า ผมย้อนเวลากลับมาจริงดิ", "shock"),
                    ],
                ),
                (
                    "hanging_profile_card",
                    [{"id": "pete", "emotion": "determined", "slot": "left"}],
                    ["hanging_id_tag"],
                    "tag_slide",
                    [
                        ("narrator", "narration", "ผมรีบคว้ามือถือขึ้นมาเช็กปฏิทิน ตัวเลขบนหน้าจอบอกชัดว่าวันนี้คือสามสิบวันก่อนสนามสอบทีแคสรอบใหญ่เป๊ะ", "determined"),
                    ],
                ),
                (
                    "spotlight_monologue",
                    [{"id": "pete", "emotion": "smirk", "slot": "center"}, {"id": "ton", "emotion": "neutral", "slot": "bg_left"}, {"id": "may", "emotion": "neutral", "slot": "bg_right"}],
                    [],
                    "heartbeat",
                    [
                        ("narrator", "narration", "ทั้งห้องยังคุยเล่นเรื่องเกมกับซีรีส์เหมือนเดิม มีแค่ผมคนเดียวที่จำได้ทุกข้อว่าสนามสอบจริงมันโหดแค่ไหน", "smirk"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "neutral", "slot": "left"}, {"id": "ton", "emotion": "laugh", "slot": "right"}],
                    [],
                    "none",
                    [
                        ("narrator", "narration", "ไอ้ต้นหันมาสะกิดไหล่ผมแล้วหัวเราะลั่นทันทีที่เห็นสีหน้าผม", "neutral"),
                        ("ton", "dialogue", "เมื่อคืนมึงฝันร้ายเหรอวะพีท ทำไมจ้องกระดานดำเหมือนจะกินเลือดกินเนื้อขนาดนั้น", "laugh"),
                        ("pete", "dialogue", "ฝันร้ายยิ่งกว่าผีอีกไอ้ต้น ฝันว่าพวกเราสองคนสอบตกพร้อมกันไง", "determined"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "determined", "slot": "left"}, {"id": "kru_somchai", "emotion": "stern", "slot": "right"}],
                    ["exam_score_sheet"],
                    "paper_slam",
                    [
                        ("narrator", "narration", "ครูสมชายเดินเอาไม้บรรทัดเคาะโต๊ะดังปังจนทั้งห้องเงียบกริบ", "neutral"),
                        ("kru_somchai", "dialogue", "คะแนนพรีเทสต์รอบนี้ออกแล้ว ใครยังไม่ถึงครึ่งเตรียมตัวเหนื่อยหนักได้เลย", "stern"),
                        ("pete", "dialogue", "รอบนี้ผมจะไม่ยอมแพ้เหมือนครั้งก่อนแน่ครับครู", "determined"),
                    ],
                ),
                (
                    "prop_closeup",
                    [],
                    ["exam_score_sheet"],
                    "clock_tick",
                    [
                        ("narrator", "narration", "ผมก้มมองกระดาษคะแนนสี่สิบสองเต็มร้อยในมือ ชาติก่อนผมถอดใจตรงนี้ แต่รอบนี้ผมจะพลิกเกมจากศูนย์ให้ทั้งห้องดู", "determined"),
                    ],
                ),
            ],
        ),
        (
            "บทที่ 2 แผนลับคืนแรกกับโต๊ะอ่านหนังสือตีสอง",
            "study_focus",
            "bedroom_desk_night",
            [
                (
                    "paper_slam_montage",
                    [{"id": "pete", "emotion": "determined", "slot": "left"}],
                    ["exam_score_sheet", "pencil_highlighter"],
                    "paper_slam",
                    [
                        ("narrator", "narration", "พอกลับถึงบ้านผมรื้อข้อสอบเก่าสามปีซ้อนมากางเต็มโต๊ะ แยกค่าน้ำหนักทีแกท ทีแพท และเอเลเวลเป็นแผนรบสามสิบวัน", "determined"),
                    ],
                ),
                (
                    "prop_closeup",
                    [],
                    ["stack_books"],
                    "pen_write",
                    [
                        ("narrator", "narration", "ความผิดพลาดใหญ่สุดในชาติก่อนคือผมอ่านเรียงหน้าแรกยันหน้าสุดท้าย ทั้งที่ข้อสอบจริงวนออกกับดักซ้ำอยู่ไม่กี่บท", "neutral"),
                    ],
                ),
                (
                    "spotlight_monologue",
                    [{"id": "pete", "emotion": "tired", "slot": "center"}],
                    ["coffee_cup"],
                    "clock_tick",
                    [
                        ("narrator", "narration", "ตีสองแล้วตาผมเริ่มล้าจนตัวหนังสือเบลอ แต่พอภาพหน้าจอสอบตกในอนาคตผุดขึ้นมา ผมก็ยกกาแฟดำขึ้นจิบแล้วลุยต่อ", "tired"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "mom", "emotion": "worried", "slot": "left"}, {"id": "pete", "emotion": "happy", "slot": "right"}],
                    ["coffee_cup"],
                    "none",
                    [
                        ("narrator", "narration", "แม่เปิดประตูห้องเข้ามาเบาๆ พร้อมแก้วนมอุ่นวางไว้ข้างโคมไฟ", "neutral"),
                        ("mom", "dialogue", "ลูกตั้งใจขนาดนี้แม่ดีใจนะพีท แต่อย่าฝืนจนลืมพักผ่อนล่ะ", "worried"),
                        ("pete", "dialogue", "ขอบคุณครับแม่ อีกแค่สองข้อผมจะรีบนอนเลยครับ", "happy"),
                    ],
                ),
                (
                    "hanging_profile_card",
                    [{"id": "pete", "emotion": "determined", "slot": "left"}],
                    ["hanging_id_tag"],
                    "tag_slide",
                    [
                        ("narrator", "narration", "คืนนั้นผมตั้งกฎเหล็กกับตัวเองวันละหกชั่วโมงคุณภาพ จับเวลาทำโจทย์จริงทุกเย็น ไม่ท่องจำลอยๆ อีกต่อไป", "determined"),
                    ],
                ),
            ],
        ),
        (
            "บทที่ 3 เดิมพันห้องสมุดกับตัวท็อปประจำรุ่น",
            "warm_nostalgic",
            "library_tutor",
            [
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "neutral", "slot": "left"}, {"id": "may", "emotion": "serious", "slot": "right"}],
                    ["stack_books"],
                    "pen_write",
                    [
                        ("narrator", "narration", "บ่ายวันรุ่งขึ้นผมหอบโจทย์คณิตศาสตร์เข้าไปนั่งมุมในสุดของห้องสมุด ซึ่งเมย์ตัวท็อปของห้องนั่งสรุปโน้ตอยู่ก่อนแล้ว", "neutral"),
                        ("may", "dialogue", "พีท นายเอาข้อสอบเอเลเวลปีที่แล้วมานั่งทำจริงเหรอ โจทย์ข้อเจ็ดมันโหดมากนะ", "serious"),
                        ("pete", "dialogue", "ลองจับเวลาดูมั้ยเมย์ สองนาทีเดี๋ยวผมปิดข้อนี้ให้ดู", "smirk"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "smirk", "slot": "left"}, {"id": "may", "emotion": "shock", "slot": "right"}],
                    ["pencil_highlighter"],
                    "tag_slide",
                    [
                        ("narrator", "narration", "ทันทีที่ผมเขียนวิธีลัดแก้โจทย์ความน่าจะเป็นเสร็จในสามบรรทัด เมย์ถึงกับวางปากกาแล้วตาโต", "neutral"),
                        ("may", "dialogue", "เดี๋ยวนะพีท นายไปซุ่มเรียนเทคนิคมองภาพรวมแบบนี้มาจากไหน ฉันทำตั้งครึ่งหน้ายังไม่จบเลย", "shock"),
                        ("pete", "dialogue", "ถ้าอยากรู้คืนนี้มาตั้งวงติวด้วยกันสิ เดี๋ยวผมแชร์วิธีตัดช้อยส์ให้หมดเลย", "smirk"),
                    ],
                ),
                (
                    "group_classroom_pan",
                    [{"id": "ton", "emotion": "tired", "slot": "pan_1"}, {"id": "pete", "emotion": "determined", "slot": "pan_2"}, {"id": "may", "emotion": "smirk", "slot": "pan_3"}],
                    [],
                    "none",
                    [
                        ("narrator", "narration", "เย็นวันนั้นโต๊ะห้องสมุดเลยกลายเป็นฐานทัพติวลับสามคน ผมดึงไอ้ต้นที่เกือบจะเทสอบมานั่งจับเวลาด้วยกัน", "determined"),
                        ("ton", "dialogue", "โอ๊ย สมองกูจะระเบิดแล้วพีท แต่ทำไมพอนายอธิบายแล้วมันเข้าใจง่ายกว่าในห้องวะ", "tired"),
                        ("may", "dialogue", "อย่าเพิ่งบ่นต้น เหลืออีกสิบห้านาที รีบทำชุดนี้ให้จบก่อน", "smirk"),
                    ],
                ),
                (
                    "paper_slam_montage",
                    [{"id": "pete", "emotion": "happy", "slot": "left"}],
                    ["exam_score_sheet"],
                    "paper_slam",
                    [
                        ("narrator", "narration", "ผ่านไปเจ็ดวันชุดฝึกพาร์ทเชื่อมโยงกับอังกฤษของผมพุ่งทะลุแปดสิบคะแนนเป็นครั้งแรก เสียงปากกาขีดถูกดังรัวจนใจพองโต", "happy"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "happy", "slot": "left"}, {"id": "may", "emotion": "happy", "slot": "right"}],
                    ["stack_books"],
                    "none",
                    [
                        ("narrator", "narration", "เมย์มองกระดาษคะแนนแล้วหลุดยิ้มออกมาอย่างจริงใจเป็นครั้งแรก", "happy"),
                        ("may", "dialogue", "เพิ่งเคยเห็นคนเปลี่ยนตัวเองได้ไวขนาดนี้นะพีท ถ้าเราซ้อมแบบนี้ครบเดือน พวกเราติดคณะในฝันพร้อมกันแน่", "happy"),
                    ],
                ),
            ],
        ),
        (
            "บทที่ 4 กำแพงวันที่สิบห้าและคืนที่เกือบถอดใจ",
            "emotional_piano",
            "school_corridor_sunset",
            [
                (
                    "spotlight_monologue",
                    [{"id": "pete", "emotion": "tired", "slot": "center"}],
                    [],
                    "heartbeat",
                    [
                        ("narrator", "narration", "แต่ชีวิตจริงไม่เคยง่ายเหมือนในนิยาย พอเข้าสู่วันที่สิบห้า คะแนนจำลองเอเลเวลคณิตผมกลับร่วงลงมาอยู่ห้าสิบห้าแบบไม่ทันตั้งตัว", "tired"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "tired", "slot": "left"}, {"id": "ton", "emotion": "shock", "slot": "right"}],
                    ["smartphone_tcas"],
                    "none",
                    [
                        ("narrator", "narration", "ผมยืนเกาะระเบียงอาคารมองแสงอาทิตย์ตกดิน ไอ้ต้นเดินตามมาตบบ่าเบาๆ", "tired"),
                        ("ton", "dialogue", "พักหายใจบ้างเถอะมึง สมองคนไม่ใช่เครื่องจักรนะเว้ย จะอัดหนักทุกวันไม่ได้หรอก", "shock"),
                        ("pete", "dialogue", "แต่เวลาเหลือแค่ครึ่งเดือนเองนะต้น ถ้าพลาดรอบนี้ผมไม่มีโอกาสแก้ตัวอีกแล้ว", "tired"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "neutral", "slot": "left"}, {"id": "kru_somchai", "emotion": "neutral", "slot": "right"}],
                    ["exam_score_sheet"],
                    "pen_write",
                    [
                        ("narrator", "narration", "ครูสมชายเดินผ่านมาเห็นกระดาษทดที่ผมขยำทิ้ง ท่านหยิบขึ้นมาคลี่ดูแล้วชี้จุดผิดทันที", "neutral"),
                        ("kru_somchai", "dialogue", "เธอไม่ได้ทำไม่ได้นะพีท แต่เธอลนจนสะเพร่าเครื่องหมายเอง คุมสติให้ได้แล้วคะแนนจะพุ่งทันที", "neutral"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "mom", "emotion": "happy", "slot": "left"}, {"id": "pete", "emotion": "determined", "slot": "right"}],
                    ["coffee_cup"],
                    "none",
                    [
                        ("narrator", "narration", "มื้อเย็นวันนั้นแม่ทำแกงจืดร้อนๆ รออยู่ที่โต๊ะกินข้าว แค่คำพูดเรียบง่ายของแม่ก็จุดไฟในอกผมขึ้นมาอีก", "neutral"),
                        ("mom", "dialogue", "เหนื่อยก็พักกินข้าวก่อนลูก พรุ่งนี้ค่อยตั้งหลักลุยใหม่ แม่เชื่อว่าพีททำได้", "happy"),
                        ("pete", "dialogue", "ครับแม่ พรุ่งนี้ผมจะเก็บทุกข้อที่พลาดให้เรียบเลย", "determined"),
                    ],
                ),
                (
                    "prop_closeup",
                    [],
                    ["countdown_calendar"],
                    "clock_tick",
                    [
                        ("narrator", "narration", "ผมกลับขึ้นห้องแล้ววงสีแดงตัวใหญ่ลงบนวันที่สิบห้า จดสมุดรวมข้อผิดพลาดทุกข้อไว้ทวนก่อนนอนไม่ให้พลาดซ้ำสอง", "determined"),
                    ],
                ),
            ],
        ),
        (
            "บทที่ 5 โค้งสุดท้ายเจ็ดวันอันตรายก่อนลงสนาม",
            "tense_clock",
            "bedroom_desk_night",
            [
                (
                    "hanging_profile_card",
                    [{"id": "pete", "emotion": "determined", "slot": "left"}],
                    ["hanging_id_tag"],
                    "tag_slide",
                    [
                        ("narrator", "narration", "เข้าสู่สัปดาห์สุดท้ายแล้ว ผมเลิกอัดเนื้อหาใหม่ทั้งหมด หันมาซ้อมจับเวลาสอบจริงวันละสองรอบตามตารางสนามสอบเป๊ะ", "determined"),
                    ],
                ),
                (
                    "paper_slam_montage",
                    [{"id": "pete", "emotion": "smirk", "slot": "left"}],
                    ["exam_score_sheet", "alarm_clock"],
                    "paper_slam",
                    [
                        ("narrator", "narration", "เช้ารอบแรกทีแกท บ่ายรอบสองเอเลเวล ทุกครั้งที่นาฬิกาปลุกดังหมดเวลาผมวางดินสอทันทีเพื่อฝึกสติภายใต้แรงกดดัน", "smirk"),
                    ],
                ),
                (
                    "group_classroom_pan",
                    [{"id": "ton", "emotion": "neutral", "slot": "pan_1"}, {"id": "pete", "emotion": "determined", "slot": "pan_2"}, {"id": "may", "emotion": "serious", "slot": "pan_3"}, {"id": "kru_somchai", "emotion": "proud", "slot": "pan_4"}],
                    [],
                    "school_bell",
                    [
                        ("narrator", "narration", "วันสุดท้ายก่อนปิดอ่านหนังสือ ครูสมชายเรียกทั้งห้องมารวมกันด้วยน้ำเสียงอบอุ่นอย่างที่ไม่เคยได้ยินมาก่อน", "neutral"),
                        ("kru_somchai", "dialogue", "ตลอดหนึ่งเดือนที่ผ่านมาครูเห็นความพยายามของพวกเธอทุกคน ครูภูมิใจในห้องนี้มากนะ", "proud"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "determined", "slot": "left"}, {"id": "may", "emotion": "smirk", "slot": "right"}],
                    ["pencil_highlighter"],
                    "none",
                    [
                        ("narrator", "narration", "เมย์ยื่นดินสอสองบีแท่งใหม่มาให้ผมหน้าประตูห้องเรียน", "neutral"),
                        ("may", "dialogue", "ห้ามลืมเช็กกระดาษคำตอบทุกข้อนะพีท เจอกันหลังสอบเสร็จที่ประตูโรงเรียน", "smirk"),
                        ("pete", "dialogue", "ตกลงเลยเมย์ รอบนี้พวกเราต้องผ่านไปด้วยกันให้ได้", "determined"),
                    ],
                ),
                (
                    "prop_closeup",
                    [],
                    ["alarm_clock"],
                    "clock_tick",
                    [
                        ("narrator", "narration", "คืนก่อนวันสอบผมเข้านอนตอนสี่ทุ่มตรงเป็นครั้งแรกในรอบเดือน ใจนิ่งและพร้อมกว่าที่เคยเป็นมาทั้งชีวิต", "neutral"),
                    ],
                ),
            ],
        ),
        (
            "บทที่ 6 เสียงกระดาษคำตอบในห้องสอบจริง",
            "tense_clock",
            "exam_hall",
            [
                (
                    "eyelid_wakeup",
                    [{"id": "pete", "emotion": "determined", "slot": "center"}],
                    ["pencil_highlighter"],
                    "school_bell",
                    [
                        ("narrator", "narration", "เช้าวันสอบอากาศเย็นเฉียบ ผมสูดลมหายใจเข้าลึกกลางห้องสอบเงียบกริบที่มีเพียงเสียงนาฬิกาแขวนผนังเดินเป็นจังหวะ", "determined"),
                    ],
                ),
                (
                    "spotlight_monologue",
                    [{"id": "pete", "emotion": "back", "slot": "center"}],
                    [],
                    "heartbeat",
                    [
                        ("narrator", "narration", "ทันทีที่กรรมการคุมสอบสั่งเปิดข้อสอบ มือผมไม่สั่นเหมือนชาติก่อนอีกแล้ว ทุกโจทย์ที่ซ้อมมาตลอดสามสิบวันค่อยๆ ชัดเจนในหัว", "determined"),
                    ],
                ),
                (
                    "paper_slam_montage",
                    [{"id": "pete", "emotion": "smirk", "slot": "left"}],
                    ["exam_score_sheet", "pencil_highlighter"],
                    "pen_write",
                    [
                        ("narrator", "narration", "พาร์ทไหนยากผมข้ามไปเก็บข้อชัวร์ก่อนแล้วค่อยย้อนกลับมาเก็บทีหลัง เหมือนคนถือแผนที่เดินผ่านเขาวงกตที่เคยหลงทาง", "smirk"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "pete", "emotion": "happy", "slot": "left"}, {"id": "ton", "emotion": "laugh", "slot": "right"}],
                    [],
                    "school_bell",
                    [
                        ("narrator", "narration", "เสียงออดหมดเวลาดังขึ้น พอเดินพ้นตึกสอบ ไอ้ต้นก็วิ่งมากอดคอผมทันที", "happy"),
                        ("ton", "dialogue", "ข้อที่มึงติวให้เมื่อคืนออกตรงเกือบหมดเลยโว้ยพีท กูรอดตายแล้วเพื่อน", "laugh"),
                        ("pete", "dialogue", "บอกแล้วไงว่าสามสิบวันนี้มันต้องไม่สูญเปล่า", "happy"),
                    ],
                ),
                (
                    "prop_closeup",
                    [],
                    ["smartphone_tcas"],
                    "tag_slide",
                    [
                        ("narrator", "narration", "หนึ่งเดือนต่อมาวันที่รอคอยก็มาถึง นิ้วผมแตะปุ่มดูผลประกาศคะแนนบนหน้าจอมือถือด้วยหัวใจที่เต้นแรงที่สุดในชีวิต", "determined"),
                    ],
                ),
            ],
        ),
        (
            "บทที่ 7 วันประกาศผลและอนาคตที่เขียนขึ้นใหม่",
            "triumph",
            "home_dining",
            [
                (
                    "prop_closeup",
                    [],
                    ["smartphone_tcas"],
                    "tag_slide",
                    [
                        ("narrator", "narration", "แถบสีเขียวคำว่าผ่านการคัดเลือกอันดับหนึ่งปรากฏเต็มหน้าจอ คะแนนรวมของผมสูงกว่าชาติก่อนเกินสามสิบเปอร์เซ็นต์", "happy"),
                    ],
                ),
                (
                    "two_shot_dialogue",
                    [{"id": "mom", "emotion": "happy", "slot": "left"}, {"id": "pete", "emotion": "happy", "slot": "right"}],
                    ["smartphone_tcas"],
                    "none",
                    [
                        ("narrator", "narration", "ผมรีบวิ่งลงไปกอดแม่ที่โต๊ะอาหาร น้ำตาคลอทั้งคู่เพราะแม่เห็นมาตลอดว่าผมสู้กับตัวเองหนักแค่ไหน", "happy"),
                        ("mom", "dialogue", "แม่ภูมิใจในตัวลูกที่สุดเลยนะพีท ความพยายามของลูกส่งผลแล้ว", "happy"),
                        ("pete", "dialogue", "ขอบคุณนะครับแม่ที่เชื่อใจผมมาตลอด", "happy"),
                    ],
                ),
                (
                    "group_classroom_pan",
                    [{"id": "ton", "emotion": "laugh", "slot": "pan_1"}, {"id": "pete", "emotion": "happy", "slot": "pan_2"}, {"id": "may", "emotion": "happy", "slot": "pan_3"}, {"id": "kru_somchai", "emotion": "proud", "slot": "pan_4"}],
                    [],
                    "none",
                    [
                        ("narrator", "narration", "วันถ่ายรูปรวมรุ่น เมย์ ไอ้ต้น และครูสมชายยืนยิ้มอยู่ข้างๆ ผม ทุกคนต่างได้ก้าวเข้าสู่รั้วมหาวิทยาลัยที่ตั้งใจไว้", "happy"),
                        ("may", "dialogue", "เจอกันที่มหาลัยนะพีท ห้ามขี้เกียจอ่านหนังสืออีกล่ะ", "happy"),
                    ],
                ),
                (
                    "spotlight_monologue",
                    [{"id": "pete", "emotion": "happy", "slot": "center"}],
                    ["countdown_calendar"],
                    "none",
                    [
                        ("narrator", "narration", "สุดท้ายผมเพิ่งเข้าใจว่าปาฏิหาริย์ไม่ได้อยู่ที่การย้อนเวลา แต่อยู่ที่การลงมือเปลี่ยนวันนี้ให้ดีที่สุดก่อนจะสายเกินไป", "happy"),
                    ],
                ),
            ],
        ),
    ]

    # Target ~360 Thai chars/min spoken briskly with cinematic pauses (~9,000 chars for 25 min)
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
            for s_idx, (tpl, chars, props, sfx, raw_line_tuples) in enumerate(shot_defs, start=1):
                line_objs = [
                    _make_line(l_spk, l_type, l_txt, l_emo)
                    for (l_spk, l_type, l_txt, l_emo) in raw_line_tuples
                ]
                if cycle > 0:
                    extra_reflections = [
                        "ทุกชั่วโมงที่ผ่านไปในห้องอ่านหนังสือสอนให้ผมรู้ว่าวินัยเล็กๆ สะสมกันกลายเป็นพลังมหาศาลได้จริง",
                        "ผมทบทวนสมุดจดความผิดพลาดซ้ำอีกรอบจนจำแพตเทิร์นของโจทย์หลอกได้แทบทุกแนวแบบไม่ต้องเดา",
                        "ยิ่งซ้อมจับเวลาบ่อยเท่าไร ความตื่นสนามในใจก็ยิ่งจางหาย เหลือเพียงสมาธิที่นิ่งและเฉียบคมขึ้นทุกวัน",
                        "มิตรภาพของเพื่อนที่คอยปลุกกันมาอ่านหนังสือตอนเช้ากลายเป็นแรงผลักดันที่ทำให้ไม่มีใครยอมแพ้กลางทาง",
                    ]
                    line_objs.append(
                        _make_line(
                            "narrator",
                            "narration",
                            extra_reflections[(ch_idx + s_idx) % len(extra_reflections)],
                            "determined",
                        )
                    )

                shot_obj: Dict[str, Any] = {
                    "shot_id": f"ch{ch_idx:02d}_s{s_idx:02d}",
                    "template": tpl,
                    "bg": bg_id,
                    "speaker": line_objs[0]["speaker"],
                    "characters": chars,
                    "props": props,
                    "bgm": bgm,
                    "sfx": sfx,
                    "lines": line_objs,
                }
                _finalize_shot_lines(shot_obj)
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


STORY_WRITER_GEMINI_MODELS: Tuple[str, ...] = (
    "gemini-4-helium",
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
)


def _try_gemini_generate_chapters(
    topic: str,
    target_minutes: int,
    manifest: Dict[str, Any],
) -> Optional[List[Dict[str, Any]]]:
    """
    Optional Gemini Free Key generation (STRICTLY FREE KEYS, zero paid image keys).
    Tries `gemini-4-helium` FIRST, with automatic fallback to `gemini-2.5-flash` -> `gemini-3.1-flash-lite`
    on 404/429/503/timeout.
    Returns validated chapters list or None if unavailable/failed so caller falls back cleanly.
    """
    keys_raw = os.getenv("GEMINI_API_KEYS", "") or os.getenv("GEMINI_API_KEY", "")
    keys = [k.strip() for k in re.split(r"[,;\n]+", keys_raw) if k.strip()]
    allow_fb = str(os.getenv("ALLOW_PAID_TEXT_TTS_FALLBACK", "true") or "true").strip().lower() not in ("0", "false", "no", "off")
    if allow_fb:
        paid_raw = ",".join(
            os.getenv(vn, "") for vn in ("GEMINI_PAID_FALLBACK_KEY", "GEMINI_PAID_KEY", "GEMINI_IMAGE_PAID_KEY")
        )
        for pk in re.split(r"[,;\n]+", paid_raw):
            pk_c = pk.strip()
            if pk_c and pk_c not in keys:
                keys.append(pk_c)
    if not keys or target_minutes <= 1:
        return None

    try:
        import requests
    except Exception:
        return None

    char_emotions = {c["id"]: sorted(c["emotions"].keys()) for c in manifest.get("characters", [])}
    bg_ids = [b["id"] for b in manifest.get("backgrounds", [])]
    prop_ids = [p["id"] for p in manifest.get("props", [])]
    target_chars = max(1200, min(12000, int(target_minutes * 360)))
    n_chapters = max(3, min(10, round(target_minutes / 3.5)))

    prompt = (
        f"Write a gripping Thai webtoon-style 2.5D paper-cutout YouTube drama script (like @lhoplay).\n"
        f"Topic: {topic}\n"
        f"Target total Thai length: ~{target_chars} Thai characters across {n_chapters} chapters.\n"
        f"Allowed shot templates: {list(SHOT_TEMPLATES)}\n"
        f"Allowed characters & emotions: {json.dumps(char_emotions, ensure_ascii=False)}\n"
        f"Allowed backgrounds: {bg_ids}\n"
        f"Allowed props: {prop_ids}\n"
        f"Allowed bgm moods: {list(BGM_MOODS)}\n"
        f"Allowed sfx cues: {list(SFX_CUES)}\n"
        f"DRAMATIC WRITING RULES:\n"
        f"- Start Chapter 1 Shot 1 with a punchy cold-open hook that throws the viewer straight into tension (NO dry essay summary).\n"
        f"- Include real emotional stakes, snappy 2-4 turn back-and-forth dialogue between pete and may (and ton/kru_somchai/mom), and end chapters on compelling cliffhangers.\n"
        f"- Natural spoken Thai only (NO stiff translationese, NO stacked ? or !, NO clickbait/subscribe prompts).\n"
        f"HARD SPEAKER SEPARATION RULE (NEVER VIOLATE):\n"
        f"- Every shot MUST have an ordered `lines` array of objects: {{\"speaker\": \"narrator\"|\"pete\"|\"may\"|\"ton\"|\"kru_somchai\"|\"mom\", \"type\": \"narration\"|\"dialogue\", \"text\": \"...\", \"emotion\": \"...\"}}.\n"
        f"- ALL 1st-person inner monologue ('ผม...') and ALL 3rd-person action descriptions ('เมย์มองโจทย์...') MUST use `speaker: \"narrator\"` and `type: \"narration\"`. NEVER let may/ton/kru_somchai/mom read narration.\n"
        f"- Character speakers (`pete`, `may`, `ton`, `kru_somchai`, `mom`) are ONLY for actual spoken `dialogue` lines.\n"
        f"Return STRICT JSON ONLY with schema: "
        f'{{"chapters":[{{"chapter_id":1,"title":"...","bgm":"tense_clock","shots":[{{"shot_id":"ch01_s01","template":"eyelid_wakeup","bg":"classroom_day","characters":[{{"id":"pete","emotion":"shock","slot":"center"}}],"props":[],"bgm":"tense_clock","sfx":"school_bell","lines":[{{"speaker":"narrator","type":"narration","text":"...","emotion":"shock"}},{{"speaker":"pete","type":"dialogue","text":"...","emotion":"shock"}}]}}]}}]}}'
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.78},
    }

    for mdl in STORY_WRITER_GEMINI_MODELS:
        for k_idx, key in enumerate(keys[:3], start=1):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={key}"
            try:
                resp = requests.post(url, json=payload, timeout=45)
                if resp.status_code == 404:
                    print(f"⚠️ [Mode 12 StoryWriter] {mdl} HTTP 404 -> fallback to next model", flush=True)
                    break
                if resp.status_code in (429, 500, 502, 503, 504):
                    print(f"⚠️ [Mode 12 StoryWriter] {mdl} (Free#{k_idx}) HTTP {resp.status_code} -> rotating", flush=True)
                    continue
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
                # Sanitize & validate every shot against manifest + enforce narrator separation
                valid_chars = {c["id"]: set(c["emotions"].keys()) for c in manifest["characters"]}
                valid_bgs = {b["id"] for b in manifest["backgrounds"]}
                valid_props = {p["id"] for p in manifest["props"]}
                for ci, ch in enumerate(chapters, start=1):
                    ch["chapter_id"] = ci
                    ch["bgm"] = ch.get("bgm") if ch.get("bgm") in BGM_MOODS else "warm_nostalgic"
                    clean_shots: List[Dict[str, Any]] = []
                    for si, sh in enumerate(ch.get("shots", []), start=1):
                        sh["shot_id"] = sh.get("shot_id") or f"ch{ci:02d}_s{si:02d}"
                        if sh.get("template") not in ALL_SHOT_TEMPLATES:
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
                        _finalize_shot_lines(sh, manifest=manifest)
                        if sh.get("lines"):
                            clean_shots.append(sh)
                    ch["shots"] = clean_shots
                chapters = [ch for ch in chapters if ch.get("shots")]
                if chapters:
                    print(f"✅ [Mode 12 StoryWriter] Generated {len(chapters)} chapters via {mdl} (Free#{k_idx})", flush=True)
                    return chapters
            except requests.exceptions.Timeout:
                print(f"⏱️ [Mode 12 StoryWriter] {mdl} (Free#{k_idx}) timeout -> rotating", flush=True)
                continue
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

    for ch in chapters:
        for sh in ch["shots"]:
            _finalize_shot_lines(sh, manifest=manifest)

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


_BEAT_DIRECTIVE_BRACKET_RE = re.compile(r"^>\s*BEAT\s*\[(.+)\]\s*$", re.IGNORECASE)
_BEAT_DIRECTIVE_COLON_RE = re.compile(r"^>\s*BEAT\s*:\s*(.+)$", re.IGNORECASE)


def _parse_beat_time_spec(raw_t: str) -> Tuple[Optional[float], Optional[float]]:
    """
    Parse `t=...` in a `> BEAT [...]` directive:
    - `'4.5'` or `'4.5s'` -> `(4.5, None)`
    - `'0-4s'` or `'4.0-8.5'` -> `(0.0, 4.0)`
    - `'0:04'` or `'1:12.5'` -> `(4.0, None)`
    """
    s = str(raw_t or "").strip().lower()
    if not s:
        return None, None

    def _one(tok: str) -> Optional[float]:
        t_clean = tok.strip().rstrip("s").strip()
        if not t_clean:
            return None
        if ":" in t_clean:
            parts = t_clean.split(":")
            try:
                if len(parts) == 2:
                    return float(parts[0]) * 60.0 + float(parts[1])
                if len(parts) == 3:
                    return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
            except ValueError:
                return None
        try:
            return float(t_clean)
        except ValueError:
            return None

    m_range = re.match(r"^([0-9:.]+)\s*s?\s*(?:-|–|—|\.\.|to)\s*([0-9:.]+)\s*s?$", s)
    if m_range:
        return _one(m_range.group(1)), _one(m_range.group(2))
    return _one(s), None


def parse_beat_directive(raw_line: str, *, after_line_index: int = 0) -> Optional[Dict[str, Any]]:
    """
    Parse a `> BEAT [t=... | mode=... | cam=... | ...]` directive line into a structured dict.
    100% safe against malformed inputs (returns None if not a `> BEAT` directive).
    """
    line = str(raw_line or "").strip()
    m = _BEAT_DIRECTIVE_BRACKET_RE.match(line)
    if not m:
        m = _BEAT_DIRECTIVE_COLON_RE.match(line)
    if not m:
        return None
    body = m.group(1).strip()
    if not body:
        return None

    kv: Dict[str, str] = {}
    free_notes: List[str] = []
    for chunk in body.split("|"):
        part = chunk.strip()
        if not part:
            continue
        if "=" in part:
            k, v = part.split("=", 1)
            kv[k.strip().lower().replace("-", "_")] = v.strip()
        else:
            free_notes.append(part)

    t_raw = kv.get("t") or kv.get("time") or ""
    t_start, t_end = _parse_beat_time_spec(t_raw)
    mode_val = (kv.get("mode") or kv.get("preset") or kv.get("shot_preset") or "").strip().lower()
    cam_val = (kv.get("cam") or kv.get("camera") or kv.get("camera_motion") or "").strip().lower()
    prop_val = normalize_prop_id(kv.get("prop") or kv.get("prop_id") or "")
    flux_prompt = (kv.get("flux_prompt") or kv.get("broll") or kv.get("prompt") or "").strip()

    beat: Dict[str, Any] = {
        "raw": line,
        "after_line_index": max(0, int(after_line_index)),
        "t_raw": t_raw,
        "t_start": t_start,
        "t_end": t_end,
        "mode": mode_val,
        "cam": cam_val,
    }
    if prop_val:
        beat["prop"] = prop_val
    if flux_prompt:
        beat["flux_prompt"] = flux_prompt
    for extra_k in (
        "bg",
        "speaker",
        "emotion",
        "stat_label",
        "stat_value",
        "stat_from",
        "stat_to",
        "stat_unit",
        "caption",
        "note",
    ):
        if kv.get(extra_k):
            beat[extra_k] = kv[extra_k]
    if free_notes and not beat.get("note"):
        beat["note"] = " | ".join(free_notes)
    return beat


def format_beat_directive(beat: Dict[str, Any]) -> str:
    """Serialize a parsed beat directive dict back into canonical `> BEAT [...]` markdown."""
    parts: List[str] = []
    if beat.get("t_raw"):
        parts.append(f"t={beat['t_raw']}")
    elif beat.get("t_start") is not None:
        if beat.get("t_end") is not None:
            parts.append(f"t={beat['t_start']}-{beat['t_end']}s")
        else:
            parts.append(f"t={beat['t_start']}s")
    if beat.get("mode"):
        parts.append(f"mode={beat['mode']}")
    if beat.get("cam"):
        parts.append(f"cam={beat['cam']}")
    for k in ("prop", "flux_prompt", "bg", "speaker", "emotion", "stat_label", "stat_value", "stat_from", "stat_to", "stat_unit", "caption", "note"):
        if beat.get(k):
            parts.append(f"{k}={beat[k]}")
    return f"> BEAT [{' | '.join(parts)}]" if parts else ""


def story_bible_to_markdown(bible: Dict[str, Any]) -> str:
    """Export story_bible.json to a clean human-editable multi-chapter script.md."""
    lines: List[str] = [
        f"# {bible['title']}",
        "",
        f"- mode: `{bible.get('mode', '12_cutout_longform_drama')}`",
        f"- series_id: `{bible.get('series_id', 'series_01_tcas_30days')}`",
        f"- target_minutes: `{bible.get('target_minutes', 25)}`",
        f"- total_thai_chars: `{bible.get('total_thai_chars', 0)}`",
    ]
    for meta_k in ("director_style", "voice_mode", "flux_insert_budget", "camera_pace_sec", "director_notes"):
        val = bible.get(meta_k)
        if val is not None and str(val).strip() != "":
            lines.append(f"- {meta_k}: `{val}`")
    if bible.get("repair_shots"):
        r_val = ",".join(bible["repair_shots"]) if isinstance(bible["repair_shots"], list) else str(bible["repair_shots"])
        if r_val.strip():
            lines.append(f"- repair_shots: `{r_val}`")
    lines.append("")
    cast_manifest_chars: List[Dict[str, Any]] = []
    seen_cast_ids: set[str] = set()
    for c_spec in bible.get("cast") or []:
        if isinstance(c_spec, dict) and c_spec.get("id"):
            lines.append(f"> CAST: {json.dumps(c_spec, ensure_ascii=False)}")
            cid = str(c_spec["id"]).strip().lower()
            if cid and cid not in seen_cast_ids:
                seen_cast_ids.add(cid)
                emos = {str(e).strip().lower() for e in (c_spec.get("emotions") or ["neutral"]) if str(e).strip()} | {"neutral"}
                cast_manifest_chars.append({"id": cid, "emotions": {e: {} for e in emos}})
    if bible.get("cast"):
        lines.append("")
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
                f"speaker={sh.get('speaker', 'narrator')}",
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
            for bd in sh.get("beat_directives") or []:
                if isinstance(bd, dict):
                    b_line = format_beat_directive(bd)
                    if b_line:
                        lines.append(b_line)
            shot_cast_manifest: Optional[Dict[str, Any]] = None
            if cast_manifest_chars or sh.get("characters"):
                local_chars = list(cast_manifest_chars)
                local_ids = set(seen_cast_ids)
                for c_ref in sh.get("characters") or []:
                    cid = str(c_ref.get("id") or "").strip().lower()
                    if cid and cid not in local_ids:
                        local_ids.add(cid)
                        local_chars.append({"id": cid, "emotions": {e: {} for e in CANONICAL_CHARACTER_EMOTIONS}})
                for ln_raw in sh.get("lines") or []:
                    if isinstance(ln_raw, dict):
                        cid = str(ln_raw.get("speaker") or "").strip().lower()
                        if cid and cid != "narrator" and cid not in local_ids:
                            local_ids.add(cid)
                            local_chars.append({"id": cid, "emotions": {e: {} for e in CANONICAL_CHARACTER_EMOTIONS}})
                shot_cast_manifest = {"characters": local_chars}
            shot_lines = normalize_shot_lines(sh, manifest=shot_cast_manifest)
            for ln in shot_lines:
                lines.append(f"[{ln['speaker']}|{ln['type']}|{ln.get('emotion', 'neutral')}] {ln['text']}")
            lines.append("")
    return "\n".join(lines).strip() + "\n"


_MD_LINE_RE = re.compile(r"^\[([a-zA-Z0-9_]+)\|(narration|dialogue)(?:\|([a-zA-Z0-9_]+))?\]\s*(.*)$", re.IGNORECASE)
_MD_TABLE_SEP_LINE_RE = re.compile(r"^\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$")
_MD_HR_LINE_RE = re.compile(r"^[-*_]{3,}$")

_EMOTION_ALIAS_FALLBACKS: Dict[str, Tuple[str, ...]] = {
    "worried": ("worried", "tired", "shock", "serious", "neutral"),
    "serious": ("serious", "determined", "stern", "neutral"),
    "determined": ("determined", "serious", "stern", "happy", "neutral"),
    "smirk": ("smirk", "laugh", "happy", "neutral"),
    "angry": ("angry", "stern", "shock", "serious", "neutral"),
    "sad": ("sad", "worried", "tired", "neutral"),
    "happy": ("happy", "laugh", "proud", "neutral"),
    "laugh": ("laugh", "happy", "smirk", "neutral"),
    "proud": ("proud", "happy", "smirk", "neutral"),
    "stern": ("stern", "serious", "angry", "neutral"),
    "tired": ("tired", "worried", "sad", "neutral"),
    "shock": ("shock", "worried", "serious", "neutral"),
    "thinking": ("thinking", "serious", "determined", "neutral"),
    "talk": ("talk", "happy", "neutral"),
    # Common drama/webtoon script aliases
    "smug": ("smirk", "laugh", "happy", "neutral"),
    "arrogant": ("smirk", "stern", "serious", "neutral"),
    "cocky": ("smirk", "laugh", "determined", "neutral"),
    "teasing": ("smirk", "laugh", "happy", "neutral"),
    "playful": ("laugh", "smirk", "happy", "neutral"),
    "confident": ("determined", "smirk", "serious", "proud", "neutral"),
    "focused": ("determined", "serious", "neutral"),
    "intense": ("determined", "serious", "stern", "shock", "neutral"),
    "resolved": ("determined", "serious", "neutral"),
    "brave": ("determined", "proud", "happy", "neutral"),
    "nervous": ("worried", "tired", "shock", "neutral"),
    "anxious": ("worried", "tired", "shock", "neutral"),
    "scared": ("shock", "worried", "tired", "neutral"),
    "afraid": ("shock", "worried", "tired", "neutral"),
    "panic": ("shock", "worried", "tired", "neutral"),
    "panicked": ("shock", "worried", "tired", "neutral"),
    "sweat": ("worried", "tired", "shock", "neutral"),
    "embarrassed": ("worried", "shock", "happy", "neutral"),
    "shy": ("worried", "happy", "neutral"),
    "guilty": ("worried", "sad", "tired", "neutral"),
    "surprised": ("shock", "worried", "neutral"),
    "startled": ("shock", "worried", "neutral"),
    "stunned": ("shock", "serious", "neutral"),
    "amazed": ("shock", "happy", "neutral"),
    "disbelief": ("shock", "serious", "neutral"),
    "excited": ("happy", "laugh", "shock", "neutral"),
    "cheerful": ("happy", "laugh", "neutral"),
    "joy": ("happy", "laugh", "neutral"),
    "smile": ("happy", "smirk", "neutral"),
    "smiling": ("happy", "smirk", "neutral"),
    "relieved": ("happy", "tired", "neutral"),
    "warm": ("happy", "proud", "neutral"),
    "gentle": ("happy", "neutral"),
    "kind": ("happy", "neutral"),
    "furious": ("angry", "stern", "shock", "serious", "neutral"),
    "annoyed": ("angry", "stern", "serious", "neutral"),
    "irritated": ("angry", "stern", "serious", "neutral"),
    "frustrated": ("angry", "tired", "worried", "serious", "neutral"),
    "glare": ("stern", "angry", "serious", "neutral"),
    "cold": ("serious", "stern", "smirk", "neutral"),
    "strict": ("stern", "serious", "neutral"),
    "crying": ("sad", "worried", "tired", "neutral"),
    "tears": ("sad", "worried", "tired", "neutral"),
    "depressed": ("sad", "tired", "worried", "neutral"),
    "exhausted": ("tired", "worried", "sad", "neutral"),
    "sleepy": ("tired", "neutral"),
    "drained": ("tired", "worried", "neutral"),
    "hurt": ("sad", "worried", "shock", "neutral"),
    "disappointed": ("sad", "worried", "tired", "neutral"),
    "thoughtful": ("thinking", "serious", "neutral"),
    "curious": ("thinking", "shock", "neutral"),
    "confused": ("shock", "worried", "thinking", "neutral"),
    "puzzled": ("thinking", "worried", "neutral"),
    "suspicious": ("serious", "smirk", "stern", "neutral"),
    "whisper": ("serious", "worried", "neutral"),
    "whispering": ("serious", "worried", "neutral"),
    "quiet": ("serious", "neutral"),
    "calm": ("neutral",),
    "normal": ("neutral",),
}


def normalize_hanging_tag(raw: Any) -> Dict[str, str]:
    """Dual-schema normalizer for `> TAG:`: supports both `{label, sub}` and `{badge, title, subtitle, footer}`."""
    if isinstance(raw, str):
        return {"badge": "PROFILE", "title": raw.strip(), "subtitle": "", "footer": ""}
    if not isinstance(raw, dict):
        return {"badge": "PROFILE", "title": "", "subtitle": "", "footer": ""}
    title = str(raw.get("title") or raw.get("label") or "").strip()
    subtitle = str(raw.get("subtitle") or raw.get("sub") or "").strip()
    badge = str(raw.get("badge") or ("PROFILE" if raw.get("label") else "DAY 30")).strip()
    footer = str(raw.get("footer") or "").strip()
    return {
        "badge": badge,
        "title": title,
        "subtitle": subtitle,
        "footer": footer,
    }


def normalize_slam_papers(raw: Any) -> List[Dict[str, str]]:
    """Dual-schema normalizer for `> SLAM:`: supports plain strings, single dicts, string lists, and `{label, score}` dict lists."""
    if isinstance(raw, str):
        raw = [raw]
    elif isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    for item in raw:
        if isinstance(item, dict):
            label = str(item.get("label") or item.get("title") or "").strip()
            score = str(item.get("score") or item.get("value") or item.get("text") or "").strip()
            if label or score:
                out.append({"label": label, "score": score})
        elif isinstance(item, str):
            s = item.strip()
            if not s:
                continue
            if ":" in s and len(s.split(":", 1)[0].strip()) <= 20:
                lhs, rhs = s.split(":", 1)
                out.append({"label": lhs.strip(), "score": rhs.strip()})
            else:
                out.append({"label": "", "score": s})
    return out


def _parse_directive_payload(raw_text: str, *, kind: str) -> Any:
    """
    Safely parse `> TAG:`, `> SLAM:`, or `> PROP_CAPTION:` payloads.
    Accepts valid JSON dict/list/string OR plain text (never raises JSONDecodeError).
    """
    text = str(raw_text or "").strip()
    if not text:
        return [] if kind == "slam" else {}
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError, TypeError):
        if kind == "tag":
            return {"title": text}
        if kind == "slam":
            return [{"text": text}]
        return {"text": text}
    if kind == "tag":
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, str):
            return {"title": parsed.strip()}
        if isinstance(parsed, list):
            parts = [str(x).strip() for x in parsed if str(x).strip()]
            return {"title": parts[0] if parts else "", "subtitle": " ".join(parts[1:]) if len(parts) > 1 else ""}
        return {"title": str(parsed).strip()}
    if kind == "slam":
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            return [parsed]
        if isinstance(parsed, str):
            return [{"text": parsed.strip()}]
        return [{"text": str(parsed).strip()}]
    if isinstance(parsed, dict):
        return parsed
    return {"text": str(parsed).strip()}


def _resolve_valid_char_emotion(cid: str, emo: str, valid_chars: Dict[str, set]) -> str:
    emo_l = re.sub(r"[^a-z0-9_]+", "_", str(emo or "neutral").strip().lower()).strip("_") or "neutral"
    allowed = valid_chars.get(cid)
    if allowed:
        if emo_l in allowed:
            return emo_l
        for cand in _EMOTION_ALIAS_FALLBACKS.get(emo_l, ()):
            if cand in allowed:
                return cand
        for alias_key, cands in _EMOTION_ALIAS_FALLBACKS.items():
            if alias_key in emo_l:
                for cand in cands:
                    if cand in allowed:
                        return cand
        return "neutral" if "neutral" in allowed else next(iter(sorted(allowed)))

    # Dynamic/unlisted character: map to closest canonical emotion or neutral
    canonical_set = set(CANONICAL_CHARACTER_EMOTIONS)
    if emo_l in canonical_set:
        return emo_l
    for cand in _EMOTION_ALIAS_FALLBACKS.get(emo_l, ()):
        if cand in canonical_set:
            return cand
    for alias_key, cands in _EMOTION_ALIAS_FALLBACKS.items():
        if alias_key in emo_l:
            for cand in cands:
                if cand in canonical_set:
                    return cand
    return "neutral"


def parse_script_markdown(md_text: str, manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Parse an edited or Drive-queued script.md into a validated story_bible dictionary.
    Resilient for serial episodes (`S01_DAY02`–`S01_DAY30`):
    - Supports `> CAST:`, dual `> TAG:` / `> SLAM:`, and `bg_` prefix normalization (`bg_cafe_day` <-> `cafe_day`).
    - Accepts all `AFS_Visual_Bank/02_backgrounds` IDs and deterministically maps unlisted BG IDs with a warning.
    - Passes recurring/extra characters (`jet`, `tutor_nat`, `bank`, `shadow_extra_*`, or custom speakers) through
      into `bible["cast"]` so `auto_cast_builder.py` hydrates from Drive `03_characters` or auto-generates ($0).
    - Aliases unrecognized emotions gracefully to the closest supported emotion or `neutral`.
    """
    md_text = str(md_text or "").lstrip("\ufeff")
    manifest = manifest or load_manifest()
    title = DEFAULT_TOPIC
    target_minutes = 25
    series_id = manifest.get("series_id", "series_01_tcas_30days")

    # Parse optional `> CAST: {...}` directives anywhere in script.md before normalizing shots
    try:
        import sys as _sys
        _sc_dir = str(Path(__file__).resolve().parents[2] / "scripts")
        if _sc_dir not in _sys.path:
            _sys.path.insert(0, _sc_dir)
        import auto_cast_builder as _acb

        parsed_cast = _acb.parse_cast_directives_from_markdown(md_text, mode="12")
    except Exception:
        parsed_cast = []

    effective_manifest: Dict[str, Any] = dict(manifest)
    eff_chars: List[Dict[str, Any]] = [
        dict(c, emotions=dict(c.get("emotions") or {}))
        for c in manifest.get("characters", [])
        if isinstance(c, dict) and c.get("id")
    ]
    existing_ids = {str(c["id"]).strip().lower() for c in eff_chars}
    cast_by_id: Dict[str, Dict[str, Any]] = {}
    for c_spec in parsed_cast:
        cid = str(c_spec.get("id") or "").strip().lower()
        if not cid:
            continue
        cast_by_id[cid] = dict(c_spec)
        if cid not in existing_ids:
            eff_chars.append(
                {
                    "id": cid,
                    "name_th": c_spec["name"],
                    "gender": c_spec["gender"],
                    "emotions": {e: {"path": f"../sprites/m12/{cid}/{e}.png"} for e in c_spec["emotions"]},
                }
            )
            existing_ids.add(cid)
    effective_manifest["characters"] = eff_chars

    valid_chars_map: Dict[str, set] = {
        str(c["id"]).strip().lower(): set((c.get("emotions") or {}).keys())
        for c in eff_chars
    }
    prop_lookup: Dict[str, str] = {}
    for p in effective_manifest.get("props", []) or []:
        if not isinstance(p, dict) or not p.get("id"):
            continue
        pid = str(p["id"]).strip()
        prop_lookup[pid] = pid
        prop_lookup[pid.lower()] = pid
        p_norm = normalize_prop_id(pid)
        if p_norm:
            prop_lookup[p_norm] = pid
            prop_lookup[f"prop_{p_norm}"] = pid
            prop_lookup[f"prop_{p_norm}.png"] = pid
        d_name = str(p.get("drive_name") or "").strip()
        if d_name:
            prop_lookup[d_name] = pid
            prop_lookup[d_name.lower()] = pid
            d_norm = normalize_prop_id(d_name)
            if d_norm:
                prop_lookup[d_norm] = pid
        for alias in (p.get("aliases") or []):
            a_str = str(alias or "").strip()
            if a_str:
                prop_lookup[a_str] = pid
                prop_lookup[a_str.lower()] = pid
                a_norm = normalize_prop_id(a_str)
                if a_norm:
                    prop_lookup[a_norm] = pid

    def _ensure_character_known(raw_cid: str, raw_emo: str = "neutral") -> Tuple[str, str]:
        """Register any recurring/extra character on the fly and resolve its emotion cleanly."""
        cid = re.sub(r"[^a-z0-9_]+", "_", str(raw_cid or "").strip().lower()).strip("_")
        if not cid or cid == "narrator":
            return "narrator", _resolve_valid_char_emotion("narrator", raw_emo, valid_chars_map)

        if cid in valid_chars_map:
            emo = _resolve_valid_char_emotion(cid, raw_emo, valid_chars_map)
            return cid, emo

        # Auto-discovered recurring or extra character (e.g. jet, tutor_nat, bank, shadow_extra_m)
        emo = _resolve_valid_char_emotion(cid, raw_emo, valid_chars_map)
        spec = cast_by_id.get(cid)
        if spec is None:
            spec = _infer_dynamic_cast_spec(cid, emotions=["neutral", emo])
            cast_by_id[cid] = spec
            print(
                f"ℹ️ [Mode 12 Parser] Auto-registered recurring/extra character '{cid}' "
                f"(gender={spec['gender']}, emotions={spec['emotions']})",
                flush=True,
            )
        else:
            if emo not in spec["emotions"]:
                spec["emotions"].append(emo)

        emo_dict = {e: {"path": f"../sprites/m12/{cid}/{e}.png"} for e in spec["emotions"]}
        eff_chars.append(
            {
                "id": cid,
                "name_th": spec["name"],
                "gender": spec["gender"],
                "emotions": emo_dict,
            }
        )
        existing_ids.add(cid)
        valid_chars_map[cid] = set(emo_dict.keys())
        return cid, emo

    def _record_dynamic_char_emotion(cid: str, raw_emo: str) -> str:
        """For auto-discovered dynamic characters (not in original manifest), allow adding canonical emotions."""
        emo_l = re.sub(r"[^a-z0-9_]+", "_", str(raw_emo or "neutral").strip().lower()).strip("_") or "neutral"
        if emo_l in valid_chars_map.get(cid, set()):
            return emo_l
        if cid in cast_by_id and cid not in {str(c.get("id") or "").strip().lower() for c in manifest.get("characters", []) if isinstance(c, dict)}:
            emo = _resolve_valid_char_emotion(cid, raw_emo, {})
            if emo not in valid_chars_map.get(cid, set()):
                valid_chars_map.setdefault(cid, set()).add(emo)
                if emo not in cast_by_id[cid]["emotions"]:
                    cast_by_id[cid]["emotions"].append(emo)
                for entry in eff_chars:
                    if str(entry.get("id") or "").strip().lower() == cid:
                        entry.setdefault("emotions", {})[emo] = {"path": f"../sprites/m12/{cid}/{emo}.png"}
                        break
            return emo
        return _resolve_valid_char_emotion(cid, raw_emo, valid_chars_map)

    chapters: List[Dict[str, Any]] = []
    cur_ch: Optional[Dict[str, Any]] = None
    cur_shot: Optional[Dict[str, Any]] = None
    narr_buf: List[str] = []
    parsed_lines: List[Dict[str, Any]] = []
    pending_line: Optional[Dict[str, Any]] = None

    def flush_pending_line() -> None:
        nonlocal pending_line
        if pending_line is not None:
            txt = sanitize_thai_narration(str(pending_line.get("text") or ""))
            if txt:
                pending_line["text"] = txt
                parsed_lines.append(pending_line)
            pending_line = None

    director_style: Optional[str] = None
    voice_mode: Optional[str] = None
    flux_insert_budget: Optional[int] = None
    camera_pace_sec: Optional[float] = None
    director_notes: str = ""
    repair_shots: List[str] = []

    def _extract_header_val(raw_hdr_line: str) -> str:
        after_colon = raw_hdr_line.split(":", 1)[1].strip() if ":" in raw_hdr_line else ""
        m_bt = re.search(r"`([^`]+)`", after_colon)
        return (m_bt.group(1) if m_bt else after_colon).strip().strip('"').strip("'")

    def flush_shot() -> None:
        nonlocal cur_shot, narr_buf, parsed_lines, pending_line
        flush_pending_line()
        if cur_shot is not None and cur_ch is not None:
            if parsed_lines:
                cur_shot["lines"] = parsed_lines
                _finalize_shot_lines(cur_shot, manifest=effective_manifest)
            else:
                cur_shot["narration"] = sanitize_thai_narration(" ".join(narr_buf))
                _finalize_shot_lines(cur_shot, manifest=effective_manifest)
            if cur_shot.get("narration"):
                cur_ch["shots"].append(cur_shot)
        cur_shot = None
        narr_buf = []
        parsed_lines = []
        pending_line = None

    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line:
            if pending_line is not None and str(pending_line.get("text") or "").strip():
                flush_pending_line()
            continue
        if _MD_TABLE_SEP_LINE_RE.match(line) or _MD_HR_LINE_RE.match(line):
            continue
        if line.upper().startswith("> CAST:"):
            continue
        if line.startswith("# ") and not line.startswith("## "):
            title = line[2:].strip()
            continue
        low_line = line.lower()
        if low_line.startswith("- target_minutes:"):
            m = re.search(r"(\d+)", line)
            if m:
                target_minutes = int(m.group(1))
            continue
        if low_line.startswith("- series_id:"):
            val = _extract_header_val(line)
            if val:
                series_id = val
            continue
        if low_line.startswith("- director_style:"):
            val = _extract_header_val(line)
            if val:
                director_style = val
            continue
        if low_line.startswith("- voice_mode:"):
            val = _extract_header_val(line)
            if val:
                voice_mode = val.upper()
            continue
        if low_line.startswith("- flux_insert_budget:"):
            val = _extract_header_val(line)
            try:
                flux_insert_budget = max(0, min(20, int(float(val))))
            except (TypeError, ValueError):
                pass
            continue
        if low_line.startswith("- camera_pace_sec:"):
            val = _extract_header_val(line)
            try:
                camera_pace_sec = max(2.0, min(12.0, float(val)))
            except (TypeError, ValueError):
                pass
            continue
        if low_line.startswith("- director_notes:"):
            val = _extract_header_val(line)
            if val:
                director_notes = val
            continue
        if low_line.startswith("- repair_shots:"):
            val = _extract_header_val(line)
            if val:
                repair_shots = [tok.strip() for tok in re.split(r"[\s,;]+", val) if tok.strip()]
            continue

        ch_match = re.match(
            r"^(?:#{1,6}\s+)?Chapter\s+(\d+)\s*:\s*(.+?)(?:\s*\[bgm=([^\]]+)\])?$",
            line,
            re.IGNORECASE,
        )
        if ch_match:
            flush_shot()
            ch_id = int(ch_match.group(1))
            ch_title = ch_match.group(2).strip()
            raw_ch_bgm = (ch_match.group(3) or "warm_nostalgic").strip()
            if raw_ch_bgm not in BGM_MOODS:
                print(f"⚠️ [Mode 12 Parser] Unknown chapter bgm '{raw_ch_bgm}' -> fallback to 'warm_nostalgic'", flush=True)
                ch_bgm = "warm_nostalgic"
            else:
                ch_bgm = raw_ch_bgm
            cur_ch = {"chapter_id": ch_id, "title": ch_title, "bgm": ch_bgm, "shots": []}
            chapters.append(cur_ch)
            continue

        sh_match = re.match(r"^(?:#{1,6}\s+)?SHOT\s*\[(.+)\]$", line, re.IGNORECASE)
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
                cid_clean, _ = _ensure_character_known(cid, emo)
                if cid_clean == "narrator":
                    continue
                emo_clean = _record_dynamic_char_emotion(cid_clean, emo)
                chars.append({"id": cid_clean, "emotion": emo_clean, "slot": slot.strip() or "center"})

            raw_props = [p.strip() for p in kv.get("props", "").split(",") if p.strip()]
            props: List[str] = []
            for p_id in raw_props:
                resolved_prop = (
                    prop_lookup.get(p_id)
                    or prop_lookup.get(p_id.lower())
                    or prop_lookup.get(normalize_prop_id(p_id))
                )
                if resolved_prop:
                    if resolved_prop not in props:
                        props.append(resolved_prop)
                else:
                    print(f"⚠️ [Mode 12 Parser] Unknown prop id '{p_id}' -> skipped", flush=True)

            raw_tpl = kv.get("template", "two_shot_dialogue").strip()
            if raw_tpl not in ALL_SHOT_TEMPLATES:
                print(f"⚠️ [Mode 12 Parser] Unknown template '{raw_tpl}' -> fallback to 'two_shot_dialogue'", flush=True)
                tpl_clean = "two_shot_dialogue"
            else:
                tpl_clean = raw_tpl

            bg_clean, _ = resolve_background_id(kv.get("bg", "classroom_day"), effective_manifest, warn=True)

            raw_bgm = kv.get("bgm", cur_ch["bgm"]).strip()
            if raw_bgm not in BGM_MOODS:
                print(f"⚠️ [Mode 12 Parser] Unknown bgm '{raw_bgm}' -> fallback to '{cur_ch['bgm']}'", flush=True)
                bgm_clean = cur_ch["bgm"] if cur_ch["bgm"] in BGM_MOODS else "warm_nostalgic"
            else:
                bgm_clean = raw_bgm

            raw_sfx = kv.get("sfx", "none").strip()
            if raw_sfx not in SFX_CUES:
                print(f"⚠️ [Mode 12 Parser] Unknown sfx '{raw_sfx}' -> fallback to 'none'", flush=True)
                sfx_clean = "none"
            else:
                sfx_clean = raw_sfx

            raw_spk = kv.get("speaker", "narrator").strip().lower()
            if raw_spk and raw_spk != "narrator":
                spk_clean, _ = _ensure_character_known(raw_spk, "neutral")
            else:
                spk_clean = "narrator"

            cur_shot = {
                "shot_id": kv.get("id") or f"ch{cur_ch['chapter_id']:02d}_s{len(cur_ch['shots']) + 1:02d}",
                "template": tpl_clean,
                "bg": bg_clean,
                "speaker": spk_clean,
                "characters": chars,
                "props": props,
                "bgm": bgm_clean,
                "sfx": sfx_clean,
                "narration": "",
            }
            continue

        if cur_shot is not None:
            if line.startswith("> TAG:"):
                flush_pending_line()
                cur_shot["hanging_tag"] = normalize_hanging_tag(
                    _parse_directive_payload(line[len("> TAG:") :], kind="tag")
                )
            elif line.startswith("> SLAM:"):
                flush_pending_line()
                cur_shot["slam_papers"] = normalize_slam_papers(
                    _parse_directive_payload(line[len("> SLAM:") :], kind="slam")
                )
            elif line.startswith("> PROP_CAPTION:"):
                flush_pending_line()
                cur_shot["prop_caption"] = _parse_directive_payload(
                    line[len("> PROP_CAPTION:") :], kind="prop_caption"
                )
            elif re.match(r"^>\s*BEAT\b", line, re.IGNORECASE):
                flush_pending_line()
                beat_obj = parse_beat_directive(line, after_line_index=len(parsed_lines))
                if beat_obj is not None:
                    cur_shot.setdefault("beat_directives", []).append(beat_obj)
            elif not line.startswith("- "):
                m_ln = _MD_LINE_RE.match(line)
                if m_ln:
                    flush_pending_line()
                    raw_ln_spk = m_ln.group(1).strip().lower()
                    ln_type = m_ln.group(2).strip().lower()
                    raw_ln_emo = (m_ln.group(3) or "neutral").strip().lower()
                    ln_spk, _ = _ensure_character_known(raw_ln_spk, raw_ln_emo)
                    ln_emo = _record_dynamic_char_emotion(ln_spk, raw_ln_emo)
                    inline_txt = m_ln.group(4).strip()
                    pending_line = {
                        "speaker": ln_spk,
                        "type": ln_type,
                        "emotion": ln_emo,
                        "text": inline_txt,
                    }
                elif pending_line is not None:
                    cur_txt = str(pending_line.get("text") or "").strip()
                    pending_line["text"] = f"{cur_txt} {line}".strip() if cur_txt else line
                else:
                    narr_buf.append(line)

    flush_shot()

    total_chars = sum(len(sh["narration"]) for ch in chapters for sh in ch["shots"])
    total_shots = sum(len(ch["shots"]) for ch in chapters)
    bible: Dict[str, Any] = {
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
    if director_style is not None:
        bible["director_style"] = director_style
    if voice_mode is not None:
        bible["voice_mode"] = voice_mode
    if flux_insert_budget is not None:
        bible["flux_insert_budget"] = flux_insert_budget
    if camera_pace_sec is not None:
        bible["camera_pace_sec"] = camera_pace_sec
    if director_notes:
        bible["director_notes"] = director_notes
    if repair_shots:
        bible["repair_shots"] = repair_shots
    if cast_by_id:
        bible["cast"] = list(cast_by_id.values())
    errs = validate_story_bible(bible, effective_manifest)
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
