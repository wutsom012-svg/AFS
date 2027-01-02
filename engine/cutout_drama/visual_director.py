#!/usr/bin/env python3
"""
Mode 12 AI Visual Director (`engine/cutout_drama/visual_director.py`).

Runs ONE Free-First Gemini LLM pass per episode (with a deterministic, safe offline
heuristic fallback when offline/no keys/invalid JSON) that reads `script.md` + the
actual hydrated inventory of `02_backgrounds/`, `03_characters/`, and `04_props/`
PNGs and emits a per-shot / per-line visual choreography plan (`visual_plan.json`):

1. Dynamic `04_props/*.png` staging right at the exact line/beat mentioned
   (stops repeating the hardcoded red countdown calendar SVG on unrelated scenes
   such as late-night phone messages or exam papers).
2. Per-line character entry/exit (e.g. walk/fade a character out when narration
   says they left the room).
3. Off-screen speaker PiP / phone-call overlay whenever an off-screen or exited
   character delivers dialogue (never leaving a 6-15s reply invisible).
4. Per-line emotion/pose swaps and subtle camera motion (`zoom_in_tension`,
   `micro_shake_shock`, `slow_push`, `gentle_pan`) so characters never freeze for 25s.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None  # type: ignore[assignment]

from .story_writer import normalize_bg_id, story_bible_to_markdown

VISUAL_DIRECTOR_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
)
GEMINI_API_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"

VALID_CAMERA_MOTIONS = ("none", "zoom_in_tension", "micro_shake_shock", "slow_push", "gentle_pan", "wide_pan_ltr", "wide_pan_rtl", "pull_out_reveal")
VALID_PROP_POSITIONS = ("none", "center_desk", "left", "right", "closeup", "badge_side")
LHOPLAY_VISUAL_PRESETS: Tuple[str, ...] = (
    "two_shot_punch",
    "wide_pan_ltr",
    "wide_pan_rtl",
    "pull_out_reveal",
    "flux_insert",
    "prop_badge_side",
    "motion_stat_card",
    "silhouette_mystery",
)
DEFAULT_CAMERA_PACE_SEC: float = 4.0

# MVP Pack 1 AI-slop kill switches (clean LHOPLAY 2.5D compositing only)
DISABLE_PROP_BADGE_SIDE_OVERLAY = True
DISABLE_FLOATING_PROP_OVERLAYS = True


def is_placeholder_stat_card(stat_card: Optional[Dict[str, Any]]) -> bool:
    """Return True if `stat_card` is empty or a generic `0 -> 100%` placeholder badge."""
    if not isinstance(stat_card, dict) or not stat_card:
        return True
    val = str(stat_card.get("value") or "").strip()
    frm = str(stat_card.get("from") or "").strip()
    to = str(stat_card.get("to") or "").strip()
    unit = str(stat_card.get("unit") or "").strip()
    if val:
        return val.replace(" ", "") == "100%"
    if not to:
        return True
    if frm in ("", "0") and to == "100" and unit == "%":
        return True
    return False

DEFAULT_FLUX_INSERT_BUDGET: int = 4

# Semantic Thai/English keyword rules for matching real `04_props/*.png` assets
_PROP_KEYWORD_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "smartphone_tcas",
        (
            "มือถือ", "โทรศัพท์", "หน้าจอ", "ข้อความ", "แชต", "แชท", "ไลน์", "line",
            "แจ้งเตือน", "โทรมา", "โทรหา", "สายเข้า", "วางสาย", "tcas", "ทีแคส", "dm", "ig",
            "smartphone", "phone", "message",
        ),
    ),
    (
        "exam_score_sheet",
        (
            "ข้อสอบ", "กระดาษคำตอบ", "คะแนน", "แดงเถือก", "38/100", "/100", "เต็ม 100",
            "ผลสอบ", "สอบจำลอง", "สอบตก", "สอบติด", "ขีดแดง", "exam", "score", "paper",
        ),
    ),
    (
        "countdown_calendar",
        (
            "ปฏิทิน", "นับถอยหลัง", "กากบาท", "เหลืออีก", "เหลือเวลา", "วันสอบ",
            "30 วัน", "สามสิบวัน", "29 วัน", "ยี่สิบเก้า", "day 1", "calendar", "countdown",
        ),
    ),
    (
        "alarm_clock",
        (
            "นาฬิกา", "ปลุก", "สี่ทุ่ม", "ห้าทุ่ม", "เที่ยงคืน", "ตีหนึ่ง", "ตีสอง",
            "ตีสาม", "เข็มนาฬิกา", "ดึก", "22:00", "23:00", "00:00", "clock", "alarm",
        ),
    ),
    (
        "coffee_cup",
        (
            "กาแฟ", "แก้ว", "ชง", "โอวัลติน", "น้ำอุ่น", "เครื่องดื่ม", "coffee", "mug", "cup",
        ),
    ),
    (
        "pencil_highlighter",
        (
            "ปากกา", "ดินสอ", "ไฮไลต์", "ไฮไลท์", "ขีดเส้น", "ขีดวง", "ตารางอ่านหนังสือ",
            "จดสรุป", "สมุดโน้ต", "วางแผน", "planner", "pencil", "highlighter",
        ),
    ),
    (
        "stack_books",
        (
            "หนังสือ", "กองหนังสือ", "ชีตสรุป", "ชีทสรุป", "ตำรา", "แบบฝึกหัด",
            "คลังข้อสอบ", "แคลคูลัส", "books", "textbook",
        ),
    ),
    (
        "hanging_id_tag",
        (
            "ป้ายชื่อ", "ป้ายแขวน", "บัตรประจำตัว", "โควต้า", "id_tag", "badge",
        ),
    ),
)

_COUNTDOWN_RELEVANT_RE = re.compile(
    r"(?:ปฏิทิน|นับถอยหลัง|กากบาท|เหลือ(?:อีก|เวลา)?\s*(?:\d+|สามสิบ|ยี่สิบ|สิบ)\s*วัน|day\s*\d+\s*/\s*\d+|countdown|calendar)",
    re.IGNORECASE,
)

_PHONE_CONTEXT_RE = re.compile(
    r"(?:มือถือ|โทรศัพท์|สายเข้า|โทรมา|โทรหา|โทรคุย|ปลายสาย|เสียงจากสาย|แชต|แชท|ไลน์|line|ข้อความ|หน้าจอ|ส่งเสียงมา|call|phone)",
    re.IGNORECASE,
)

_EXIT_ACTION_RE = re.compile(
    r"(?:เดินออกไป|เดินออกจาก(?:ห้อง|บ้าน|ร้าน|โต๊ะ)|ลุกเดิน(?:หนี|ออก|ไป)|เดินหนี(?:ไป|ออก)?|"
    r"ปิดประตู(?:ออก|หาย)?ไป|ออกไปข้างนอก|กลับห้องไปแล้ว|เดินลับตาไป|เดินจากไป|ลุกออกไป|วิ่งหนีออกไป|"
    r"เดินหันหลังออกไป|ก้าวออกจากห้อง)",
    re.IGNORECASE,
)

_ENTER_ACTION_RE = re.compile(
    r"(?:เดินเข้ามา|เปิดประตูเข้ามา|วิ่งเข้ามา|โผล่(?:เข้า)?มา|ก้าวเข้ามา|เดินกลับมา|กลับเข้ามาในห้อง)",
    re.IGNORECASE,
)

_SHOCK_CUES_RE = re.compile(
    r"(?:ช็อก|ช็อค|ตกใจ|เหวอ|ตาค้าง|สะดุ้ง|แดงเถือก|38/100|ฟาด|ปัง|โครม|สายฟ้า|ใจหล่น|มือสั่น|หัวใจแทบหยุด)",
    re.IGNORECASE,
)

_TENSION_CUES_RE = re.compile(
    r"(?:กดดัน|จ้อง|เขม็ง|นับถอยหลัง|เหลืออีก|ต้องติด|จริงจัง|แคลคูลัส|สอบตก|เดิมพัน|เดิมพันชีวิต|ไม่ยอมแพ้|เส้นตาย|เงียบกริบ)",
    re.IGNORECASE,
)

_WARM_TRIUMPH_RE = re.compile(
    r"(?:ยิ้ม|ดีใจ|สำเร็จ|หัวเราะ|ขอบคุณ|โล่งใจ|ผ่านแล้ว|สอบติด|ภูมิใจ|สู้ๆ|กำลังใจ)",
    re.IGNORECASE,
)

_DEFAULT_CHAR_NAMES_TH: Dict[str, Tuple[str, ...]] = {
    "pete": ("พีท",),
    "may": ("เมย์", "พี่เมย์", "น้องเมย์"),
    "ton": ("ต้น", "ไอ้ต้น"),
    "kru_somchai": ("ครูสมชาย", "ครู สมชาย", "อาจารย์สมชาย", "ครู"),
    "mom": ("แม่", "คุณแม่"),
    "jet": ("เจ็ท", "เจ็ต"),
    "bank": ("แบงค์", "แบงก์"),
    "tutor_nat": ("พี่ณัฐ", "ครูณัฐ", "ติวเตอร์ณัฐ"),
}


def _norm_prop_id(raw: str) -> str:
    s = str(raw or "").strip().lower()
    s = re.sub(r"\.(?:png|jpe?g|webp)$", "", s)
    s = re.sub(r"[^a-z0-9_]+", "_", s).strip("_")
    if s.startswith("prop_") and len(s) > 5:
        s = s[5:]
    return s


def _emotion_rel_path(info: Any) -> str:
    if isinstance(info, str):
        return info.strip()
    if isinstance(info, dict):
        return str(info.get("path") or "").strip()
    return ""


def collect_hydrated_inventory(
    manifest: Dict[str, Any],
    asset_root: Path,
) -> Dict[str, Any]:
    """
    Scan both `manifest` and on-disk hydrated folders (`backgrounds`/`02_backgrounds`,
    `characters`/`03_characters`/`sprites/m12`, `props`/`04_props`) to build the exact
    real asset inventory available to this episode.
    """
    root = Path(asset_root)
    bg_seen: Dict[str, Dict[str, Any]] = {}
    for entry in manifest.get("backgrounds", []) or []:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        bid = normalize_bg_id(str(entry["id"]))
        rel = str(entry.get("path") or "").strip()
        if bid and rel and (root / rel).is_file():
            bg_seen[bid] = {
                "id": bid,
                "path": rel,
                "description": str(entry.get("description") or bid),
            }
    for sub_name in ("backgrounds", "02_backgrounds", "02_backgrounds_16x9"):
        sub = root / sub_name
        if sub.is_dir():
            for fp in sorted(sub.iterdir()):
                if fp.is_file() and fp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and fp.stat().st_size > 200:
                    bid = normalize_bg_id(fp.stem)
                    if bid and bid not in bg_seen:
                        bg_seen[bid] = {
                            "id": bid,
                            "path": os.path.relpath(fp.resolve(), root.resolve()).replace("\\", "/"),
                            "description": bid.replace("_", " "),
                        }

    prop_seen: Dict[str, Dict[str, Any]] = {}
    for entry in manifest.get("props", []) or []:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        pid = _norm_prop_id(str(entry["id"]))
        rel = str(entry.get("path") or "").strip()
        if pid and rel and (root / rel).is_file():
            prop_seen[pid] = {
                "id": pid,
                "path": rel,
                "description": str(entry.get("description") or pid.replace("_", " ")),
            }
    for sub_name in ("props", "04_props"):
        sub = root / sub_name
        if sub.is_dir():
            for fp in sorted(sub.iterdir()):
                if fp.is_file() and fp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and fp.stat().st_size > 100:
                    pid = _norm_prop_id(fp.stem)
                    if pid and pid not in prop_seen:
                        prop_seen[pid] = {
                            "id": pid,
                            "path": os.path.relpath(fp.resolve(), root.resolve()).replace("\\", "/"),
                            "description": pid.replace("_", " "),
                        }

    char_seen: Dict[str, Dict[str, Any]] = {}
    for c in manifest.get("characters", []) or []:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        cid = str(c["id"]).strip().lower()
        emos: List[str] = []
        for emo, info in (c.get("emotions") or {}).items():
            rp = _emotion_rel_path(info)
            if rp and (root / rp).is_file():
                emos.append(str(emo).strip().lower())
        if emos:
            char_seen[cid] = {
                "id": cid,
                "name_th": str(c.get("name_th") or cid),
                "gender": str(c.get("gender") or "male"),
                "emotions": sorted(set(emos)),
            }
    # Also scan optional hydrated 03_characters directory if present
    c03 = root / "03_characters"
    if c03.is_dir():
        for fp in sorted(c03.rglob("*.png")):
            if fp.stat().st_size <= 100:
                continue
            stem = fp.stem.strip().lower()
            if "_" in stem:
                cid_cand, emo_cand = stem.rsplit("_", 1)
            elif fp.parent != c03:
                cid_cand, emo_cand = fp.parent.name.strip().lower(), stem
            else:
                continue
            if cid_cand:
                rec = char_seen.setdefault(
                    cid_cand,
                    {"id": cid_cand, "name_th": cid_cand, "gender": "male", "emotions": []},
                )
                if emo_cand and emo_cand not in rec["emotions"]:
                    rec["emotions"].append(emo_cand)

    return {
        "backgrounds": list(bg_seen.values()),
        "characters": char_seen,
        "props": list(prop_seen.values()),
    }


def _match_best_prop_for_text(
    text: str,
    available_props: Dict[str, Dict[str, Any]],
    *,
    explicit_shot_props: Optional[List[str]] = None,
    allow_calendar_fallback: bool = False,
) -> str:
    """
    Match the single most relevant hydrated `04_props/*.png` asset to `text`.
    NEVER defaults to `countdown_calendar` unless text actually references a countdown/day-marker!
    """
    if not available_props:
        return ""
    low = str(text or "").strip().lower()
    if not low:
        for ep in explicit_shot_props or []:
            ep_n = _norm_prop_id(ep)
            if ep_n in available_props and (ep_n != "countdown_calendar" or allow_calendar_fallback):
                return ep_n
        return ""

    is_countdown_beat = bool(_COUNTDOWN_RELEVANT_RE.search(low))
    # 1) Score semantic keyword rules against hydrated props
    best_id = ""
    best_score = 0
    for canonical_id, keywords in _PROP_KEYWORD_RULES:
        if canonical_id == "countdown_calendar" and not is_countdown_beat:
            continue
        hits = sum(1 for kw in keywords if kw in low)
        if hits <= 0:
            continue
        # Resolve canonical_id or any hydrated prop whose id/description matches the family
        matched_pid = ""
        if canonical_id in available_props:
            matched_pid = canonical_id
        else:
            family_tokens = [tok for tok in canonical_id.split("_") if len(tok) >= 3]
            for pid, pinfo in available_props.items():
                hay = f"{pid} {str(pinfo.get('description') or '').lower()}"
                if any(tok in hay for tok in family_tokens):
                    matched_pid = pid
                    break
        if matched_pid:
            # Slight bonus if the shot explicitly listed this prop
            bonus = 2 if matched_pid in (explicit_shot_props or []) else 0
            # Phone & exam cues beat generic calendar if both appear in passing
            if matched_pid in ("smartphone_tcas", "exam_score_sheet") and not is_countdown_beat:
                bonus += 2
            score = hits * 3 + bonus
            if score > best_score:
                best_score = score
                best_id = matched_pid

    if best_id:
        return best_id

    # 2) Direct stem/token match against custom hydrated Drive 04_props/*.png (e.g. gold_trophy, exam_ticket)
    for pid, pinfo in available_props.items():
        if pid == "countdown_calendar" and not is_countdown_beat:
            continue
        tokens = [tok for tok in re.split(r"[_\s]+", pid) if len(tok) >= 3]
        if tokens and any(tok in low for tok in tokens):
            return pid

    # 3) Explicit non-calendar shot prop (only use countdown_calendar if countdown beat or explicitly allowed)
    for ep in explicit_shot_props or []:
        ep_n = _norm_prop_id(ep)
        if ep_n not in available_props:
            continue
        if ep_n == "countdown_calendar" and not (is_countdown_beat or allow_calendar_fallback):
            continue
        return ep_n

    return ""


def _char_aliases(cid: str, char_inventory: Dict[str, Dict[str, Any]]) -> Tuple[str, ...]:
    aliases = list(_DEFAULT_CHAR_NAMES_TH.get(cid, ()))
    cinfo = char_inventory.get(cid)
    if isinstance(cinfo, dict):
        nm = str(cinfo.get("name_th") or "").strip()
        if nm and nm not in aliases:
            aliases.insert(0, nm)
    if cid not in aliases:
        aliases.append(cid)
    return tuple(a for a in aliases if a)


def _detect_mentioned_char_id(
    text: str,
    candidate_ids: List[str],
    char_inventory: Dict[str, Dict[str, Any]],
    *,
    action_pos: Optional[int] = None,
) -> str:
    """
    Identify the character acting in `text`.
    When `action_pos` (index of exit/enter verb) is given, prefers the character mentioned
    BEFORE `action_pos` (subject of the verb, closest to the verb or clause start), rather than
    an object mentioned after the verb (e.g. 'ต้นเดินออกจากห้อง ปล่อยให้พีทนั่งคนเดียว' -> 'ton').
    """
    low = str(text or "").strip().lower()
    if not low or not candidate_ids:
        return ""
    hits: List[Tuple[int, int, str]] = []
    for cid in candidate_ids:
        for alias in _char_aliases(cid, char_inventory):
            idx = low.find(alias.lower())
            if idx >= 0:
                if action_pos is not None:
                    if idx < action_pos:
                        # Priority 0: subject before action verb (prefer closest before verb)
                        hits.append((0, action_pos - idx, cid))
                    else:
                        # Priority 1: mentioned only after verb
                        hits.append((1, idx - action_pos, cid))
                else:
                    hits.append((0, idx, cid))
                break
    if not hits:
        return ""
    hits.sort(key=lambda t: (t[0], t[1]))
    return hits[0][2]


def _pick_valid_emotion(
    cid: str,
    desired: str,
    char_inventory: Dict[str, Dict[str, Any]],
    fallback: str = "neutral",
) -> str:
    cinfo = char_inventory.get(cid) or {}
    avail = set(cinfo.get("emotions") or [])
    if not avail:
        return desired or fallback or "neutral"
    d = str(desired or "").strip().lower()
    if d in avail:
        return d
    alias_map = {
        "angry": ("stern", "serious", "shock", "determined"),
        "stern": ("serious", "determined", "shock"),
        "worried": ("tired", "shock", "serious"),
        "sad": ("tired", "worried", "neutral"),
        "laugh": ("happy", "smirk"),
        "proud": ("happy", "smirk", "determined"),
        "serious": ("determined", "stern", "neutral"),
        "determined": ("serious", "stern", "neutral"),
        "smirk": ("happy", "determined", "neutral"),
        "shock": ("worried", "serious", "neutral"),
        "tired": ("worried", "neutral"),
    }
    for cand in alias_map.get(d, ()):
        if cand in avail:
            return cand
    if fallback in avail:
        return fallback
    return "neutral" if "neutral" in avail else sorted(avail)[0]


def _infer_camera_motion(text: str, emotion: str, line_idx: int, total_lines: int) -> str:
    emo = str(emotion or "neutral").strip().lower()
    if emo == "shock" or _SHOCK_CUES_RE.search(text or ""):
        return "micro_shake_shock"
    if emo in ("determined", "serious", "stern", "worried", "angry") or _TENSION_CUES_RE.search(text or ""):
        return "zoom_in_tension"
    if emo in ("happy", "laugh", "proud", "smirk") or _WARM_TRIUMPH_RE.search(text or ""):
        return "slow_push"
    if total_lines >= 2:
        return "slow_push" if (line_idx % 2 == 0) else "gentle_pan"
    return "slow_push"


def _infer_reaction_emotion(text: str, current_emo: str) -> str:
    if _SHOCK_CUES_RE.search(text or ""):
        return "shock"
    if _TENSION_CUES_RE.search(text or ""):
        return "determined"
    if _WARM_TRIUMPH_RE.search(text or ""):
        return "happy"
    return current_emo or "neutral"


def build_offline_visual_plan(
    bible: Dict[str, Any],
    inventory: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Deterministic, zero-network visual choreography planner that reads every shot & line
    plus the hydrated inventory and produces a rich `visual_plan.json` dictionary.
    """
    available_props: Dict[str, Dict[str, Any]] = {
        _norm_prop_id(str(p["id"])): p
        for p in (inventory.get("props") or [])
        if isinstance(p, dict) and p.get("id")
    }
    char_inventory: Dict[str, Dict[str, Any]] = dict(inventory.get("characters") or {})

    shots_plan: Dict[str, Dict[str, Any]] = {}
    for ch in bible.get("chapters") or []:
        for sh in ch.get("shots") or []:
            shot_id = str(sh.get("shot_id") or "").strip()
            if not shot_id:
                continue
            tpl = str(sh.get("template") or "two_shot_dialogue").strip().lower()
            raw_lines = list(sh.get("lines") or [])
            if not raw_lines:
                narr = str(sh.get("narration") or "").strip()
                raw_lines = [
                    {
                        "speaker": str(sh.get("speaker") or "narrator"),
                        "type": "narration" if str(sh.get("speaker") or "narrator") == "narrator" else "dialogue",
                        "emotion": "neutral",
                        "text": narr,
                    }
                ]
            combined_shot_text = " ".join(
                str(ln.get("display_text") or ln.get("text") or "").strip()
                for ln in raw_lines
                if isinstance(ln, dict)
            )
            shot_chars = [c for c in (sh.get("characters") or []) if isinstance(c, dict) and c.get("id")]
            on_screen_ids = [str(c["id"]).strip().lower() for c in shot_chars]
            slot_by_id = {str(c["id"]).strip().lower(): str(c.get("slot") or "center").strip().lower() for c in shot_chars}
            base_emo_by_id = {str(c["id"]).strip().lower(): str(c.get("emotion") or "neutral").strip().lower() for c in shot_chars}

            explicit_props = [_norm_prop_id(str(p)) for p in (sh.get("props") or []) if str(p).strip()]
            is_countdown_shot = bool(_COUNTDOWN_RELEVANT_RE.search(combined_shot_text))
            suppress_calendar_svg = not is_countdown_shot

            primary_prop = _match_best_prop_for_text(
                combined_shot_text,
                available_props,
                explicit_shot_props=explicit_props,
                allow_calendar_fallback=is_countdown_shot,
            )
            if tpl == "prop_closeup" and not primary_prop and available_props:
                # Choose a context-appropriate non-calendar prop when not a countdown scene
                non_cal = [pid for pid in available_props if pid != "countdown_calendar"]
                if is_countdown_shot and "countdown_calendar" in available_props:
                    primary_prop = "countdown_calendar"
                elif non_cal:
                    primary_prop = non_cal[0]

            exited_set: set[str] = set()
            beats: List[Dict[str, Any]] = []
            total_lines = len(raw_lines)
            _crowd_only_re = re.compile(r"(?:ลูกค้า|คนอื่น|ฝูงชน|ชาวบ้าน|คนเดินผ่าน|แขก|ผู้คน|นักศึกษาคนอื่น|คนในร้าน)")
            upcoming_speakers_by_li: Dict[int, set[str]] = {}
            for _i in range(total_lines):
                _up: set[str] = set()
                for _j in range(_i, total_lines):
                    _ln_j = raw_lines[_j] if isinstance(raw_lines[_j], dict) else {}
                    _sp_j = str(_ln_j.get("speaker") or "").strip().lower()
                    _tp_j = str(_ln_j.get("type") or "").strip().lower()
                    if _sp_j and _sp_j != "narrator" and _tp_j == "dialogue":
                        _up.add(_sp_j)
                upcoming_speakers_by_li[_i] = _up

            for li, ln in enumerate(raw_lines):
                if not isinstance(ln, dict):
                    continue
                txt = str(ln.get("display_text") or ln.get("text") or "").strip()
                spk = str(ln.get("speaker") or "narrator").strip().lower() or "narrator"
                ltype = str(ln.get("type") or ("narration" if spk == "narrator" else "dialogue")).strip().lower()
                raw_emo = str(ln.get("emotion") or base_emo_by_id.get(spk, "neutral")).strip().lower()
                upcoming_here = upcoming_speakers_by_li.get(li, set())

                char_events: List[Dict[str, Any]] = []
                # 1) Strict character entry/exit detection on this line:
                #    - NEVER exit a character who still has upcoming dialogue in this shot
                #    - NEVER guess a random partner when only background crowds/customers leave
                m_exit = _EXIT_ACTION_RE.search(txt)
                m_enter = _ENTER_ACTION_RE.search(txt)
                if m_exit and on_screen_ids:
                    active_present = [cid for cid in on_screen_ids if cid not in exited_set]
                    leaver = _detect_mentioned_char_id(
                        txt, active_present, char_inventory, action_pos=m_exit.start()
                    )
                    if leaver and leaver not in upcoming_here:
                        exited_set.add(leaver)
                        direction = "left" if slot_by_id.get(leaver) == "left" else "right"
                        char_events.append({"id": leaver, "action": "exit", "direction": direction})
                    elif not leaver and not _crowd_only_re.search(txt):
                        # Only fallback-exit if there is no crowd mention AND the candidate has no upcoming lines
                        cand = next(
                            (cid for cid in active_present if cid != spk and cid not in upcoming_here and cid != "pete"),
                            None,
                        )
                        if cand and len(active_present) >= 2 and spk == "narrator" and li == total_lines - 1:
                            exited_set.add(cand)
                            direction = "left" if slot_by_id.get(cand) == "left" else "right"
                            char_events.append({"id": cand, "action": "exit", "direction": direction})
                elif m_enter and exited_set:
                    reenter = _detect_mentioned_char_id(
                        txt, sorted(exited_set), char_inventory, action_pos=m_enter.start()
                    )
                    if reenter:
                        exited_set.discard(reenter)
                        direction = "left" if slot_by_id.get(reenter) == "left" else "right"
                        char_events.append({"id": reenter, "action": "enter", "direction": direction})

                # 2) Per-line dynamic `04_props/*.png` staging
                line_prop = _match_best_prop_for_text(
                    txt,
                    available_props,
                    explicit_shot_props=None,
                    allow_calendar_fallback=bool(_COUNTDOWN_RELEVANT_RE.search(txt)),
                )
                if not line_prop and tpl == "prop_closeup":
                    line_prop = primary_prop
                prop_pos = "none"
                if line_prop:
                    if tpl == "prop_closeup":
                        prop_pos = "closeup"
                    elif line_prop == "smartphone_tcas" and _PHONE_CONTEXT_RE.search(txt):
                        prop_pos = "right"
                    else:
                        prop_pos = "center_desk"

                # 3) Off-screen speaker PiP / phone-call overlay
                pip_speaker: Optional[Dict[str, Any]] = None
                if ltype == "dialogue" and spk != "narrator":
                    speaker_on_stage = (spk in on_screen_ids) and (spk not in exited_set)
                    if not speaker_on_stage:
                        is_phone = bool(_PHONE_CONTEXT_RE.search(txt) or _PHONE_CONTEXT_RE.search(combined_shot_text))
                        cinfo = char_inventory.get(spk) or {}
                        pip_speaker = {
                            "id": spk,
                            "name_th": str(cinfo.get("name_th") or (_DEFAULT_CHAR_NAMES_TH.get(spk, (spk,))[0])),
                            "emotion": _pick_valid_emotion(spk, raw_emo, char_inventory),
                            "mode": "phone_call" if is_phone else "offscreen_inset",
                        }
                        if is_phone and not line_prop and "smartphone_tcas" in available_props:
                            line_prop = "smartphone_tcas"
                            prop_pos = "right"

                # 4) Per-line emotion/pose swaps (active speaker + reacting on-screen hero)
                emo_overrides: Dict[str, str] = {}
                if ltype == "dialogue" and spk != "narrator" and spk in on_screen_ids and spk not in exited_set:
                    emo_overrides[spk] = _pick_valid_emotion(spk, raw_emo, char_inventory, base_emo_by_id.get(spk, "neutral"))
                elif ltype == "narration" and on_screen_ids:
                    inferred = _infer_reaction_emotion(txt, "")
                    if inferred:
                        target_char = _detect_mentioned_char_id(txt, [c for c in on_screen_ids if c not in exited_set], char_inventory)
                        if not target_char:
                            present = [c for c in on_screen_ids if c not in exited_set]
                            target_char = present[0] if present else ""
                        if target_char:
                            emo_overrides[target_char] = _pick_valid_emotion(
                                target_char,
                                inferred,
                                char_inventory,
                                base_emo_by_id.get(target_char, "neutral"),
                            )

                # 5) Subtle camera motion + dynamic camera preset + LHOPLAY visual preset per line
                cam_motion = _infer_camera_motion(txt, raw_emo, li, total_lines)
                if ltype == "dialogue" and spk in on_screen_ids and spk not in exited_set:
                    if raw_emo in ("shock", "angry", "determined", "smirk"):
                        cam_preset = "dramatic_zoom" if li % 2 == 1 else "closeup_speaker"
                    else:
                        cam_preset = "closeup_speaker" if len(on_screen_ids) >= 2 and li % 2 == 1 else "two_shot"
                elif tpl == "prop_closeup":
                    cam_preset = "medium"
                elif len(on_screen_ids) >= 3:
                    cam_preset = "pan_right" if li % 2 == 0 else "pan_left"
                elif li == 0:
                    cam_preset = "wide"
                else:
                    cam_preset = "medium" if li % 2 == 0 else "two_shot"

                # Map explicit `> BEAT [...]` directive targeting this line if present
                shot_beat_dirs = [b for b in (sh.get("beat_directives") or []) if isinstance(b, dict)]
                matched_dir = next(
                    (b for b in shot_beat_dirs if int(b.get("after_line_index", -1)) == li),
                    None,
                )
                visual_preset = ""
                flux_prompt = ""
                stat_card: Optional[Dict[str, Any]] = None
                if matched_dir:
                    m_mode = str(matched_dir.get("mode") or "").strip().lower()
                    if m_mode in LHOPLAY_VISUAL_PRESETS:
                        visual_preset = m_mode
                    m_cam = str(matched_dir.get("cam") or "").strip().lower()
                    if m_cam in VALID_CAMERA_MOTIONS:
                        cam_motion = m_cam
                    elif m_cam in LHOPLAY_VISUAL_PRESETS and not visual_preset:
                        visual_preset = m_cam
                    if matched_dir.get("prop") and _norm_prop_id(str(matched_dir["prop"])) in available_props:
                        line_prop = _norm_prop_id(str(matched_dir["prop"]))
                        prop_pos = "none" if DISABLE_FLOATING_PROP_OVERLAYS else "badge_side"
                    if matched_dir.get("flux_prompt"):
                        flux_prompt = str(matched_dir["flux_prompt"]).strip()
                    if any(matched_dir.get(k) for k in ("stat_label", "stat_value", "stat_from", "stat_to")):
                        cand_card = {
                            "label": str(matched_dir.get("stat_label") or matched_dir.get("caption") or "").strip(),
                            "value": str(matched_dir.get("stat_value") or "").strip(),
                            "from": str(matched_dir.get("stat_from") or "").strip(),
                            "to": str(matched_dir.get("stat_to") or "").strip(),
                            "unit": str(matched_dir.get("stat_unit") or "").strip(),
                        }
                        if not is_placeholder_stat_card(cand_card):
                            stat_card = cand_card
                            if not visual_preset:
                                visual_preset = "motion_stat_card"

                if DISABLE_PROP_BADGE_SIDE_OVERLAY and visual_preset == "prop_badge_side":
                    visual_preset = "wide_pan_ltr"

                if not visual_preset:
                    if tpl in LHOPLAY_VISUAL_PRESETS and not (DISABLE_PROP_BADGE_SIDE_OVERLAY and tpl == "prop_badge_side"):
                        visual_preset = tpl
                    elif tpl == "prop_closeup":
                        visual_preset = "wide_pan_ltr"
                    elif len(on_screen_ids) >= 2 and ltype == "dialogue":
                        visual_preset = "two_shot_punch"
                    elif li == 0:
                        visual_preset = "wide_pan_ltr"
                    else:
                        visual_preset = "wide_pan_rtl" if (li % 2 == 1) else "pull_out_reveal"

                eff_prop_pos = "none" if DISABLE_FLOATING_PROP_OVERLAYS else prop_pos
                beat_rec: Dict[str, Any] = {
                    "line_index": li,
                    "prop_id": "" if DISABLE_FLOATING_PROP_OVERLAYS else line_prop,
                    "prop_position": eff_prop_pos,
                    "character_events": char_events,
                    "exited_chars": sorted(exited_set),
                    "upcoming_speakers": sorted(upcoming_here),
                    "pip_speaker": pip_speaker,
                    "emotion_overrides": emo_overrides,
                    "camera_motion": cam_motion,
                    "camera_preset": cam_preset,
                    "visual_preset": visual_preset,
                }
                if flux_prompt:
                    beat_rec["flux_prompt"] = flux_prompt
                if stat_card:
                    beat_rec["stat_card"] = stat_card
                beats.append(beat_rec)

            shots_plan[shot_id] = {
                "shot_id": shot_id,
                "primary_prop": primary_prop,
                "suppress_calendar_svg": suppress_calendar_svg,
                "beat_directives": [dict(b) for b in (sh.get("beat_directives") or []) if isinstance(b, dict)],
                "beats": beats,
            }

    try:
        eff_flux_budget = max(0, min(20, int(float(bible.get("flux_insert_budget", DEFAULT_FLUX_INSERT_BUDGET)))))
    except (TypeError, ValueError):
        eff_flux_budget = DEFAULT_FLUX_INSERT_BUDGET
    try:
        eff_pace_sec = max(2.5, min(10.0, float(bible.get("camera_pace_sec", DEFAULT_CAMERA_PACE_SEC))))
    except (TypeError, ValueError):
        eff_pace_sec = DEFAULT_CAMERA_PACE_SEC

    return {
        "version": "2.0",
        "source": "offline_heuristic",
        "director_meta": {
            "director_style": str(bible.get("director_style") or "lhoplay_hybrid").strip(),
            "flux_insert_budget": eff_flux_budget,
            "camera_pace_sec": eff_pace_sec,
            "director_notes": str(bible.get("director_notes") or "").strip(),
        },
        "inventory_summary": {
            "backgrounds": len(inventory.get("backgrounds") or []),
            "characters": len(inventory.get("characters") or {}),
            "props": sorted(available_props.keys()),
        },
        "shots": shots_plan,
    }


def _get_free_gemini_keys(env: Optional[Dict[str, str]] = None) -> List[str]:
    src = os.environ if env is None else env
    raw = ",".join(
        [
            str(src.get("GEMINI_API_KEYS") or ""),
            str(src.get("GEMINI_API_KEY") or ""),
        ]
    )
    paid_set = {
        str(src.get("GEMINI_IMAGE_PAID_KEY") or "").strip(),
        str(src.get("PAID_IMAGE_API_KEY") or "").strip(),
    } - {""}
    seen = set()
    keys: List[str] = []
    for tok in re.split(r"[\s,;]+", raw.strip()):
        k = tok.strip()
        if k and k not in seen and k not in paid_set:
            seen.add(k)
            keys.append(k)
    return keys


def _extract_gemini_text(payload: Dict[str, Any]) -> str:
    parts = (((payload.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
    chunks = [
        str(pt.get("text") or "")
        for pt in parts
        if isinstance(pt, dict) and pt.get("thought") is not True and pt.get("text")
    ]
    return "\n".join(chunks).strip()


def _parse_json_response(raw_text: str) -> Optional[Dict[str, Any]]:
    txt = str(raw_text or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        parsed = json.loads(txt)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None
    return None


def _build_director_prompt(script_md: str, inventory: Dict[str, Any]) -> str:
    props_desc = [
        f"- {p['id']}: {p.get('description', p['id'])}"
        for p in (inventory.get("props") or [])
    ]
    chars_desc = [
        f"- {cid} ({info.get('name_th', cid)}): emotions={','.join(info.get('emotions') or ['neutral'])}"
        for cid, info in sorted((inventory.get("characters") or {}).items())
    ]
    bgs_desc = [str(b["id"]) for b in (inventory.get("backgrounds") or [])]

    return (
        "You are the AI Visual Director for a 2.5D Paper-Cutout Thai drama episode.\n"
        "Read the script and the EXACT hydrated asset inventory below, and return ONLY valid JSON.\n\n"
        "HYDRATED INVENTORY (USE ONLY THESE EXACT IDS):\n"
        f"Backgrounds: {', '.join(bgs_desc)}\n"
        "Characters:\n"
        + "\n".join(chars_desc)
        + "\nProps (04_props/*.png):\n"
        + ("\n".join(props_desc) if props_desc else "- (none)")
        + "\n\nDIRECTING RULES:\n"
        "1. Stage real props from 04_props/*.png ONLY on the exact line_index where mentioned.\n"
        "2. NEVER use countdown_calendar or red calendar SVG on phone/message/exam/unrelated shots "
        "(set suppress_calendar_svg=true unless the shot is genuinely about a countdown calendar).\n"
        "3. Emit character_events with action='exit' when narration says a character walks out/leaves.\n"
        "4. Emit pip_speaker={id, emotion, mode:'phone_call'|'offscreen_inset'} whenever an off-screen "
        "or exited character speaks dialogue so no speaker is invisible.\n"
        "5. Vary camera_motion per line across: none, zoom_in_tension, micro_shake_shock, slow_push, gentle_pan.\n"
        "6. Emit emotion_overrides using ONLY emotions listed for that character above.\n\n"
        'OUTPUT JSON SCHEMA:\n{"shots": {"<shot_id>": {"primary_prop": "<prop_id_or_empty>", '
        '"suppress_calendar_svg": true, "beats": [{"line_index": 0, "prop_id": "", '
        '"prop_position": "none|center_desk|left|right|closeup", '
        '"character_events": [{"id": "<char_id>", "action": "exit|enter", "direction": "left|right"}], '
        '"pip_speaker": null, "emotion_overrides": {}, '
        '"camera_motion": "none|zoom_in_tension|micro_shake_shock|slow_push|gentle_pan"}]}}}\n\n'
        "SCRIPT:\n"
        + script_md[:14000]
    )


def sanitize_visual_plan(
    raw_plan: Dict[str, Any],
    bible: Dict[str, Any],
    inventory: Dict[str, Any],
    *,
    source: str = "gemini_llm",
) -> Dict[str, Any]:
    """
    Validate and merge an LLM-produced visual plan against the deterministic baseline and
    real hydrated inventory so hallucinated props/emotions/motions can never crash rendering.
    """
    baseline = build_offline_visual_plan(bible, inventory)
    valid_props = {_norm_prop_id(str(p["id"])) for p in (inventory.get("props") or []) if isinstance(p, dict) and p.get("id")}
    char_inv: Dict[str, Dict[str, Any]] = dict(inventory.get("characters") or {})

    raw_shots = raw_plan.get("shots") if isinstance(raw_plan, dict) else None
    if not isinstance(raw_shots, dict) or not raw_shots:
        return baseline

    merged_shots: Dict[str, Dict[str, Any]] = {}
    matched_any = False
    for shot_id, base_shot in baseline["shots"].items():
        llm_shot = raw_shots.get(shot_id)
        if not isinstance(llm_shot, dict):
            merged_shots[shot_id] = base_shot
            continue
        matched_any = True

        cand_primary = _norm_prop_id(str(llm_shot.get("primary_prop") or ""))
        primary_prop = cand_primary if cand_primary in valid_props else base_shot["primary_prop"]
        # Enforce anti-calendar guard: never force calendar SVG on a non-countdown scene
        suppress_cal = bool(llm_shot.get("suppress_calendar_svg", base_shot["suppress_calendar_svg"]))
        if base_shot["suppress_calendar_svg"] and primary_prop != "countdown_calendar":
            suppress_cal = True

        llm_beats_by_idx: Dict[int, Dict[str, Any]] = {}
        for b in llm_shot.get("beats") or []:
            if isinstance(b, dict) and "line_index" in b:
                try:
                    llm_beats_by_idx[int(b["line_index"])] = b
                except (TypeError, ValueError):
                    pass

        exited_running: set[str] = set()
        sanitized_beats: List[Dict[str, Any]] = []
        for base_b in base_shot["beats"]:
            li = int(base_b["line_index"])
            lb = llm_beats_by_idx.get(li)
            if not lb:
                # Still keep running exits consistent
                b_copy = dict(base_b)
                for ev in b_copy.get("character_events") or []:
                    if ev.get("action") == "exit":
                        exited_running.add(str(ev["id"]))
                    elif ev.get("action") == "enter":
                        exited_running.discard(str(ev["id"]))
                b_copy["exited_chars"] = sorted(set(b_copy.get("exited_chars") or []) | exited_running)
                sanitized_beats.append(b_copy)
                continue

            raw_p = _norm_prop_id(str(lb.get("prop_id") or ""))
            prop_id = raw_p if raw_p in valid_props else base_b["prop_id"]
            prop_pos = str(lb.get("prop_position") or base_b["prop_position"]).strip().lower()
            if prop_pos not in VALID_PROP_POSITIONS:
                prop_pos = "center_desk" if prop_id else "none"
            if not prop_id:
                prop_pos = "none"

            upcoming_here = set(base_b.get("upcoming_speakers") or [])
            clean_events: List[Dict[str, Any]] = []
            for ev in (lb.get("character_events") or []) if isinstance(lb.get("character_events"), list) else []:
                if not isinstance(ev, dict):
                    continue
                cid = str(ev.get("id") or "").strip().lower()
                act = str(ev.get("action") or "").strip().lower()
                direction = str(ev.get("direction") or "right").strip().lower()
                if cid and act in ("exit", "enter"):
                    if act == "exit" and cid in upcoming_here:
                        # Strict exit guard: never exit a character who still has upcoming dialogue in this shot
                        continue
                    clean_events.append(
                        {
                            "id": cid,
                            "action": act,
                            "direction": direction if direction in ("left", "right") else "right",
                        }
                    )
            if not clean_events and base_b.get("character_events"):
                clean_events = [
                    ev for ev in base_b["character_events"]
                    if not (ev.get("action") == "exit" and str(ev.get("id") or "").lower() in upcoming_here)
                ]
            for ev in clean_events:
                if ev["action"] == "exit":
                    exited_running.add(ev["id"])
                elif ev["action"] == "enter":
                    exited_running.discard(ev["id"])

            pip_raw = lb.get("pip_speaker")
            pip_clean: Optional[Dict[str, Any]] = None
            if isinstance(pip_raw, dict) and pip_raw.get("id"):
                pid_c = str(pip_raw["id"]).strip().lower()
                if pid_c and pid_c != "narrator":
                    cinfo = char_inv.get(pid_c) or {}
                    pmode = str(pip_raw.get("mode") or "offscreen_inset").strip().lower()
                    pip_clean = {
                        "id": pid_c,
                        "name_th": str(pip_raw.get("name_th") or cinfo.get("name_th") or pid_c),
                        "emotion": _pick_valid_emotion(pid_c, str(pip_raw.get("emotion") or "neutral"), char_inv),
                        "mode": pmode if pmode in ("phone_call", "offscreen_inset") else "offscreen_inset",
                    }
            if pip_clean is None and base_b.get("pip_speaker"):
                # Never leave an off-screen speaker invisible even if LLM omitted PiP
                pip_clean = dict(base_b["pip_speaker"])

            emo_ovr: Dict[str, str] = {}
            if isinstance(lb.get("emotion_overrides"), dict):
                for cid, raw_e in lb["emotion_overrides"].items():
                    cid_l = str(cid or "").strip().lower()
                    if cid_l and cid_l != "narrator":
                        emo_ovr[cid_l] = _pick_valid_emotion(cid_l, str(raw_e or "neutral"), char_inv)
            if not emo_ovr and base_b.get("emotion_overrides"):
                emo_ovr = dict(base_b["emotion_overrides"])

            cam_m = str(lb.get("camera_motion") or base_b["camera_motion"]).strip().lower()
            if cam_m not in VALID_CAMERA_MOTIONS:
                cam_m = base_b["camera_motion"]

            valid_cam_presets = ("wide", "medium", "closeup_speaker", "two_shot", "pan_left", "pan_right", "dramatic_zoom")
            cam_p = str(lb.get("camera_preset") or base_b.get("camera_preset") or "medium").strip().lower()
            if cam_p not in valid_cam_presets:
                cam_p = str(base_b.get("camera_preset") or "medium")

            dyn_bg = str(lb.get("dynamic_bg") or base_b.get("dynamic_bg") or "").strip().lower()
            v_preset = str(lb.get("visual_preset") or base_b.get("visual_preset") or "").strip().lower()
            if v_preset and v_preset not in LHOPLAY_VISUAL_PRESETS:
                v_preset = str(base_b.get("visual_preset") or "")

            beat_out: Dict[str, Any] = {
                "line_index": li,
                "prop_id": prop_id,
                "prop_position": prop_pos,
                "character_events": clean_events,
                "exited_chars": sorted(exited_running),
                "pip_speaker": pip_clean,
                "emotion_overrides": emo_ovr,
                "camera_motion": cam_m,
                "camera_preset": cam_p,
                "visual_preset": v_preset,
            }
            if dyn_bg:
                beat_out["dynamic_bg"] = dyn_bg
            if base_b.get("flux_prompt"):
                beat_out["flux_prompt"] = str(base_b["flux_prompt"])
            if base_b.get("stat_card"):
                beat_out["stat_card"] = dict(base_b["stat_card"])
            sanitized_beats.append(beat_out)

        merged_shots[shot_id] = {
            "shot_id": shot_id,
            "primary_prop": primary_prop,
            "suppress_calendar_svg": suppress_cal,
            "beat_directives": list(base_shot.get("beat_directives") or []),
            "beats": sanitized_beats,
        }

    if not matched_any:
        return baseline

    return {
        "version": "2.0",
        "source": source,
        "director_meta": dict(baseline.get("director_meta") or {}),
        "inventory_summary": baseline["inventory_summary"],
        "shots": merged_shots,
    }


_RECURRING_FACE_STRIP_RE = re.compile(
    r"\b(?:pete|may|ton|kru_somchai|mom|pond|pond_ceo|pond_student|mint|je_nuch|hia_krit|jet|bank|tutor_nat|"
    r"human|humans|person|people|man|men|woman|women|boy|girl|student|ceo|boss|anchor|reporter|"
    r"character|characters|figure|crowd|body|head|eyes|smile|smiling|"
    r"portrait|face|faces|headshot|selfie|close-?up\s+face|"
    r"chinese|hanzi|kanji|neon\s+sign|shop\s+sign|signboard|billboard|banner|menu\s+board|storefront|poster|"
    r"chinese\s+text|asian\s+sign|text|letters|caption|label|logo|watermark|signature)\b",
    re.IGNORECASE,
)

# Beats referencing phone balances, numbers, contracts, bills, screens, or signage
# tend to hallucinate garbled text / "$5.50" / Chinese signs in FLUX-schnell.
# Downgrade these cleanly to camera motion on the real scene background.
_FLUX_TEXT_CORRUPT_TRIGGER_RE = re.compile(
    r"\b(?:smartphone|phone\s+screen|mobile\s+screen|balance|147|contract|signage|sign|bill|receipt|invoice|document|paperwork|screen|monitor|ledger|bank\s+app)\b|"
    r"(?:ยอดเงิน|ยอดคงเหลือ|สัญญา|ใบเสร็จ|หน้าจอ|มือถือ|สมาร์ทโฟน|ป้าย|ตัวเลข|147)",
    re.IGNORECASE,
)

FLUX_BROLL_CACHE_VERSION = "v2"


def should_downgrade_flux_broll(prompt: str, shot: Optional[Dict[str, Any]] = None) -> bool:
    """Return True when a FLUX B-roll beat references text-heavy objects/numbers/signage that corrupt in FLUX-schnell."""
    haystack_parts = [str(prompt or "")]
    if isinstance(shot, dict):
        haystack_parts.append(str(shot.get("narration") or ""))
        for ln in shot.get("lines") or []:
            if isinstance(ln, dict):
                haystack_parts.append(str(ln.get("display_text") or ln.get("text") or ""))
    haystack = " ".join(haystack_parts)
    return bool(_FLUX_TEXT_CORRUPT_TRIGGER_RE.search(haystack))


def build_safe_flux_broll_prompt(raw_prompt: str, shot: Optional[Dict[str, Any]] = None) -> str:
    """
    Build a 100% English, positive-phrased 16:9 B-roll prompt for Cloudflare FLUX (`flux_insert`):
    - Strictly unbranded, blank-surface inanimate objects with soft warm bokeh interior/wood background
      and clean blank walls.
    - Intentionally omits negative trigger words ("no Chinese signs", "no Asian signage", "no letters",
      "no text") to avoid the FLUX-schnell pink-elephant hallucination effect.
    - Strips Thai & CJK characters and recurring character names.
    """
    cleaned = re.sub(r"[\u0E00-\u0E7F\u3000-\u9FFF\uF900-\uFAFF\uAC00-\uD7AF]+", " ", str(raw_prompt or ""))
    cleaned = _RECURRING_FACE_STRIP_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\b(?:8k|masterpiece|ultra\s*detailed|best\s*quality)\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(?:no\s+chinese\s+signs?|no\s+asian\s+signage|no\s+letters?|no\s+text|no\s+watermark|no\s+character\s+faces?)\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;:-")

    if len(cleaned) < 12:
        bg_words = str((shot or {}).get("bg") or "modern interior").replace("_", " ").strip()
        props_list = [str(p).replace("_", " ").strip() for p in ((shot or {}).get("props") or []) if p]
        subject = (
            f"close-up of unbranded blank-surface {props_list[0]} resting on natural warm wood inside a quiet {bg_words}"
            if props_list
            else f"low-angle atmospheric establishing insert of {bg_words}, smooth painted blank walls and warm doorway light"
        )
        cleaned = subject

    return (
        f"Korean webtoon 2D painterly cinema 16:9 still-life insert, {cleaned}, "
        f"strictly unbranded blank-surface physical objects, smooth painted clean blank walls, "
        f"soft warm bokeh interior wood background, natural cinematic depth lighting, empty quiet room composition"
    )


def hydrate_flux_insert_broll(
    visual_plan: Dict[str, Any],
    bible: Dict[str, Any],
    manifest: Dict[str, Any],
    asset_root: Path,
    *,
    output_dir: Optional[Path] = None,
    flux_budget: Optional[int] = None,
    cf_generate_fn: Optional[Any] = None,
) -> List[str]:
    """
    Generate live 16:9 B-roll images for `flux_insert` beats using ONLY the free Cloudflare FLUX Pool
    (`USE_PAID_IMAGE=false` strictly enforced — zero paid image API calls).
    - Respects `FLUX_Insert_Budget` (from `Story_Queue` col N / `script.md` header / `director_meta`).
    - Downgrades text-heavy beats (phone balance, 147, contract, signage, bills, screens) cleanly to
      `wide_pan_ltr` / `close_up_punch` on the real scene BG.
    - Uses versioned cache filename (`_v2_<hash>`) so stale Chinese-sign JPGs in `_flux_broll/` are never reused.
    """
    import hashlib

    if not isinstance(visual_plan, dict) or not isinstance(visual_plan.get("shots"), dict):
        return []

    # Strictly enforce free-only image generation
    os.environ["USE_PAID_IMAGE"] = "false"

    dir_meta = visual_plan.get("director_meta") or {}
    if flux_budget is None:
        try:
            eff_budget = max(0, min(20, int(float(dir_meta.get("flux_insert_budget", DEFAULT_FLUX_INSERT_BUDGET)))))
        except (TypeError, ValueError):
            eff_budget = DEFAULT_FLUX_INSERT_BUDGET
    else:
        eff_budget = max(0, min(20, int(flux_budget)))

    shot_lookup: Dict[str, Dict[str, Any]] = {}
    for ch in bible.get("chapters") or []:
        for sh in ch.get("shots") or []:
            sid = str(sh.get("shot_id") or "").strip()
            if sid:
                shot_lookup[sid] = sh

    gen_fn = cf_generate_fn
    if gen_fn is None and eff_budget > 0 and os.environ.get("CF_ACCOUNTS", "").strip():
        try:
            import sys as _sys
            from . import REPO_ROOT

            sc_dir = str(REPO_ROOT / "scripts")
            if sc_dir not in _sys.path:
                _sys.path.insert(0, sc_dir)
            import shared_media_core as smc

            gen_fn = smc.generate_cf_flux_only
        except Exception:
            gen_fn = None

    broll_dir = (Path(output_dir) / "_flux_broll") if output_dir is not None else (Path(asset_root) / "backgrounds" / "_flux_broll")
    bg_list = manifest.setdefault("backgrounds", [])
    existing_bg_ids = {str(b.get("id") or "") for b in bg_list if isinstance(b, dict)}
    generated_ids: List[str] = []
    used_count = 0

    for sid, sp in (visual_plan.get("shots") or {}).items():
        if not isinstance(sp, dict):
            continue
        sh_src = shot_lookup.get(sid) or {}
        targets: List[Tuple[Dict[str, Any], str]] = []
        if str(sp.get("visual_preset") or "").strip().lower() == "flux_insert":
            targets.append((sp, f"flux_broll_{sid}"))
        for b_idx, beat in enumerate(sp.get("beats") or []):
            if isinstance(beat, dict) and str(beat.get("visual_preset") or "").strip().lower() == "flux_insert":
                targets.append((beat, f"flux_broll_{sid}_b{b_idx:02d}"))

        for target_obj, base_broll_id in targets:
            raw_fp = str(target_obj.get("flux_prompt") or "")
            if should_downgrade_flux_broll(raw_fp, shot=sh_src):
                downgrade_preset = "close_up_punch" if len(sh_src.get("characters") or []) >= 1 else "wide_pan_ltr"
                target_obj["visual_preset"] = downgrade_preset
                target_obj["flux_fallback"] = downgrade_preset
                target_obj["prop_position"] = "none"
                target_obj.pop("flux_broll_id", None)
                print(f"ℹ️ [Mode 12 FLUX B-Roll] '{base_broll_id}' text-heavy beat -> downgrade to {downgrade_preset}", flush=True)
                continue

            safe_prompt = build_safe_flux_broll_prompt(raw_fp, shot=sh_src)
            prompt_hash = hashlib.sha1(safe_prompt.encode("utf-8")).hexdigest()[:8]
            broll_id = f"{base_broll_id}_{FLUX_BROLL_CACHE_VERSION}_{prompt_hash}"
            dest = broll_dir / f"{broll_id}.jpg"
            ok = False

            if dest.is_file() and dest.stat().st_size > 4000:
                ok = True
            elif used_count < eff_budget and gen_fn is not None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    ok = bool(gen_fn(safe_prompt, dest, target_size=(1280, 720)))
                    if ok and dest.is_file() and dest.stat().st_size > 1000:
                        used_count += 1
                    else:
                        ok = False
                except Exception as ex:
                    print(f"⚠️ [Mode 12 FLUX B-Roll] {broll_id} CF error -> graceful fallback to wide_pan_ltr: {str(ex)[:80]}", flush=True)
                    ok = False

            if ok and dest.is_file():
                rel_path = os.path.relpath(dest.resolve(), Path(asset_root).resolve()).replace("\\", "/")
                if broll_id not in existing_bg_ids:
                    bg_list.append({"id": broll_id, "path": rel_path, "source": "cf_flux_broll_free"})
                    existing_bg_ids.add(broll_id)
                target_obj["flux_broll_id"] = broll_id
                # Guard: NEVER assign FLUX B-roll as `dynamic_bg` behind cutout characters
                if str(target_obj.get("dynamic_bg") or "").startswith("flux_broll_"):
                    target_obj.pop("dynamic_bg", None)
                generated_ids.append(broll_id)
                print(f"🎨 [Mode 12 FLUX B-Roll] Hydrated free 16:9 insert '{broll_id}' -> {rel_path}", flush=True)
            else:
                # Graceful fallback: clean camera pan on real room BG (no prop_badge_side white box overlay)
                target_obj["visual_preset"] = "wide_pan_ltr"
                target_obj["flux_fallback"] = "wide_pan_ltr"
                target_obj["prop_position"] = "none"
                print(f"ℹ️ [Mode 12 FLUX B-Roll] '{broll_id}' unavailable -> fallback to wide_pan_ltr", flush=True)

    return generated_ids


def build_anti_ppt_visual_beats(
    shot: Dict[str, Any],
    shot_plan: Optional[Dict[str, Any]] = None,
    *,
    camera_pace_sec: float = DEFAULT_CAMERA_PACE_SEC,
) -> List[Dict[str, Any]]:
    """
    Enforce Anti-PPT pacing by slicing any shot into timed 3.0–5.0s visual beats:
    1. Respects explicit `> BEAT [t=... | mode=... | cam=...]` directives first.
    2. For long dialogue/narration shots without explicit timestamps, subdivides into
       clean 3–5s beats rotating LHOPLAY visual presets (`two_shot_punch`, `wide_pan_ltr`,
       `wide_pan_rtl`, `pull_out_reveal`, `prop_badge_side`, `motion_stat_card`, `silhouette_mystery`)
       so the stage NEVER freezes statically like a PowerPoint slide.
    """
    start_s = float(shot.get("start_sec", 0.0))
    end_s = float(shot.get("end_sec", start_s + float(shot.get("duration_sec", 3.5))))
    dur = max(0.5, end_s - start_s)
    pace = max(3.0, min(5.0, float(camera_pace_sec or DEFAULT_CAMERA_PACE_SEC)))

    tpl = str(shot.get("template") or "two_shot_dialogue").strip().lower()
    chars = shot.get("characters") or []
    plan_beats = list((shot_plan or {}).get("beats") or [])
    beat_dirs = list((shot_plan or {}).get("beat_directives") or shot.get("beat_directives") or [])
    cues = list(shot.get("speaker_cues") or [])

    # 1) Explicit timestamped `> BEAT [t=...]` directives take highest priority
    timed_dirs = [b for b in beat_dirs if isinstance(b, dict) and b.get("t_start") is not None]
    if timed_dirs:
        timed_dirs.sort(key=lambda b: float(b["t_start"]))
        out_beats: List[Dict[str, Any]] = []
        for idx, bd in enumerate(timed_dirs):
            rel_st = max(0.0, float(bd["t_start"]))
            if bd.get("t_end") is not None:
                rel_en = min(dur, max(rel_st + 0.5, float(bd["t_end"])))
            elif idx + 1 < len(timed_dirs):
                rel_en = min(dur, max(rel_st + 0.5, float(timed_dirs[idx + 1]["t_start"])))
            else:
                rel_en = dur
            mode_p = str(bd.get("mode") or "").strip().lower()
            if mode_p not in LHOPLAY_VISUAL_PRESETS:
                mode_p = tpl if tpl in LHOPLAY_VISUAL_PRESETS else ("two_shot_punch" if len(chars) >= 2 else "wide_pan_ltr")
            # Check if hydrated flux_broll_id exists on matching line beat
            matched_pb = plan_beats[min(idx, len(plan_beats) - 1)] if plan_beats else {}
            if mode_p == "flux_insert" and not matched_pb.get("flux_broll_id"):
                mode_p = "wide_pan_ltr"
            if DISABLE_PROP_BADGE_SIDE_OVERLAY and mode_p == "prop_badge_side":
                mode_p = "wide_pan_ltr"
            vb: Dict[str, Any] = {
                "start_sec": round(start_s + rel_st, 3),
                "end_sec": round(start_s + rel_en, 3),
                "visual_preset": mode_p,
                "camera_motion": str(bd.get("cam") or matched_pb.get("camera_motion") or "slow_push"),
            }
            if matched_pb.get("flux_broll_id"):
                vb["flux_broll_id"] = str(matched_pb["flux_broll_id"])
            if bd.get("prop") and not DISABLE_FLOATING_PROP_OVERLAYS:
                vb["prop_id"] = str(bd["prop"])
            if any(bd.get(k) for k in ("stat_label", "stat_value", "stat_from", "stat_to")):
                cand_sc = {
                    "label": str(bd.get("stat_label") or bd.get("caption") or "").strip(),
                    "value": str(bd.get("stat_value") or "").strip(),
                    "from": str(bd.get("stat_from") or "").strip(),
                    "to": str(bd.get("stat_to") or "").strip(),
                    "unit": str(bd.get("stat_unit") or "").strip(),
                }
                if not is_placeholder_stat_card(cand_sc):
                    vb["stat_card"] = cand_sc
                elif vb["visual_preset"] == "motion_stat_card":
                    vb["visual_preset"] = "wide_pan_ltr"
            out_beats.append(vb)
        if out_beats:
            return out_beats

    # 2) Build per-beat windows capped at `pace` (3.0–5.0s) so no long beat ever goes static
    if len(chars) >= 2:
        cycle = ("two_shot_punch", "wide_pan_ltr", "two_shot_punch", "pull_out_reveal", "wide_pan_rtl")
    else:
        cycle = ("wide_pan_ltr", "pull_out_reveal", "wide_pan_rtl", "two_shot_punch")

    n_beats = max(1, int(round(dur / pace)))
    if dur > pace * 1.15 and n_beats < 2:
        n_beats = 2
    seg_dur = dur / float(n_beats)

    visual_beats: List[Dict[str, Any]] = []
    for i in range(n_beats):
        b_st = start_s + i * seg_dur
        b_en = end_s if i == n_beats - 1 else (start_s + (i + 1) * seg_dur)
        pb = plan_beats[min(i, len(plan_beats) - 1)] if plan_beats else {}
        cue = cues[min(i, len(cues) - 1)] if cues else {}
        preset = str(pb.get("visual_preset") or "").strip().lower()
        if preset not in LHOPLAY_VISUAL_PRESETS or (i > 0 and visual_beats and preset == visual_beats[-1]["visual_preset"] and preset != "flux_insert"):
            preset = cycle[i % len(cycle)]
        if preset == "flux_insert" and not pb.get("flux_broll_id"):
            preset = "wide_pan_ltr"
        if DISABLE_PROP_BADGE_SIDE_OVERLAY and preset == "prop_badge_side":
            preset = cycle[i % len(cycle)]
        vb_item: Dict[str, Any] = {
            "start_sec": round(b_st, 3),
            "end_sec": round(b_en, 3),
            "visual_preset": preset,
            "camera_motion": str(pb.get("camera_motion") or cue.get("camera_motion") or ("slow_push" if i % 2 == 0 else "gentle_pan")),
        }
        if pb.get("flux_broll_id"):
            vb_item["flux_broll_id"] = str(pb["flux_broll_id"])
        if pb.get("prop_id") and not DISABLE_FLOATING_PROP_OVERLAYS:
            vb_item["prop_id"] = str(pb["prop_id"])
        if pb.get("stat_card") and not is_placeholder_stat_card(pb.get("stat_card")):
            vb_item["stat_card"] = dict(pb["stat_card"])
        elif vb_item["visual_preset"] == "motion_stat_card":
            vb_item["visual_preset"] = cycle[i % len(cycle)]
        visual_beats.append(vb_item)
    return visual_beats


def plan_episode_visuals(
    bible: Dict[str, Any],
    manifest: Dict[str, Any],
    asset_root: Path,
    *,
    script_md: str = "",
    use_llm: bool = True,
    output_path: Optional[Path] = None,
    timeout: int = 45,
) -> Dict[str, Any]:
    """
    Generate the Mode 12 episode visual choreography plan (`visual_plan.json`):
    - Runs 1 Free-First Gemini LLM pass per episode when `use_llm=True` and free keys exist.
    - Safely validates against real hydrated inventory and falls back deterministically to
      `build_offline_visual_plan(...)` whenever offline, out of quota, or invalid JSON.
    """
    inventory = collect_hydrated_inventory(manifest, asset_root)
    plan: Optional[Dict[str, Any]] = None

    if use_llm and requests is not None:
        free_keys = _get_free_gemini_keys()
        if free_keys:
            md_blob = str(script_md or "").strip() or story_bible_to_markdown(bible)
            prompt = _build_director_prompt(md_blob, inventory)
            for model in VISUAL_DIRECTOR_MODELS:
                for idx, key in enumerate(free_keys[:4], start=1):
                    url = f"{GEMINI_API_ENDPOINT}/{model}:generateContent?key={key}"
                    payload = {
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "temperature": 0.25,
                            "responseMimeType": "application/json",
                        },
                    }
                    try:
                        resp = requests.post(url, json=payload, timeout=timeout)
                        if resp.status_code != 200:
                            continue
                        raw_txt = _extract_gemini_text(resp.json())
                        parsed = _parse_json_response(raw_txt)
                        if parsed and isinstance(parsed.get("shots"), dict) and parsed["shots"]:
                            plan = sanitize_visual_plan(
                                parsed,
                                bible,
                                inventory,
                                source=f"gemini_llm:{model}",
                            )
                            print(
                                f"🎬 [Mode 12 Visual Director] Planned {len(plan['shots'])} shot(s) via {model} (key #{idx})",
                                flush=True,
                            )
                            break
                    except Exception as ex:
                        safe_err = re.sub(r"AIza[0-9A-Za-z_-]+", "***", str(ex))[:80]
                        print(f"⚠️ [Mode 12 Visual Director] {model} key #{idx}: {safe_err}", flush=True)
                if plan is not None:
                    break

    if plan is None:
        plan = build_offline_visual_plan(bible, inventory)
        print(
            f"🎬 [Mode 12 Visual Director] Planned {len(plan['shots'])} shot(s) via deterministic offline heuristic",
            flush=True,
        )

    if output_path is not None:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return plan


def apply_visual_plan_to_chapter(
    chapter_timeline: Dict[str, Any],
    visual_plan: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Merge `visual_plan` choreography cues onto a chapter timeline so `template.html` and
    `scene_renderer.py` stage real `04_props/*.png` per line, animate character exits,
    display off-screen PiP speakers, swap per-line emotions, drive LHOPLAY visual presets,
    and enforce Anti-PPT 3–5s visual beats.
    """
    if not visual_plan or not isinstance(visual_plan.get("shots"), dict):
        return chapter_timeline

    shots_map = visual_plan["shots"]
    dir_meta = visual_plan.get("director_meta") or {}
    try:
        pace_sec = float(dir_meta.get("camera_pace_sec", DEFAULT_CAMERA_PACE_SEC))
    except (TypeError, ValueError):
        pace_sec = DEFAULT_CAMERA_PACE_SEC

    out = dict(chapter_timeline)
    updated_shots: List[Dict[str, Any]] = []

    for sh in chapter_timeline.get("shots") or []:
        sh_copy = dict(sh)
        sid = str(sh_copy.get("shot_id") or "").strip()
        sp = shots_map.get(sid)
        if not isinstance(sp, dict):
            updated_shots.append(sh_copy)
            continue

        primary_prop = str(sp.get("primary_prop") or "").strip()
        sh_copy["suppress_calendar_svg"] = bool(sp.get("suppress_calendar_svg", False))
        if primary_prop:
            sh_copy["primary_prop"] = primary_prop
            cur_props = list(sh_copy.get("props") or [])
            if str(sh_copy.get("template") or "").strip().lower() == "prop_closeup":
                # Lead with the directed primary_prop so prop_closeup NEVER falls back to hardcoded calendar
                cur_props = [primary_prop] + [p for p in cur_props if p != primary_prop]
            elif primary_prop not in cur_props:
                cur_props.append(primary_prop)
            sh_copy["props"] = cur_props

        beats_by_idx: Dict[int, Dict[str, Any]] = {
            int(b["line_index"]): b
            for b in (sp.get("beats") or [])
            if isinstance(b, dict) and "line_index" in b
        }

        all_props = list(sh_copy.get("props") or [])
        for b in beats_by_idx.values():
            bp = str(b.get("prop_id") or "").strip()
            if bp and bp not in all_props:
                all_props.append(bp)
        sh_copy["props"] = all_props

        # Attach beat choreography onto speaker_cues (and lines)
        cues = [dict(c) for c in (sh_copy.get("speaker_cues") or [])]
        if cues:
            for idx, cue in enumerate(cues):
                li = int(cue.get("line_index", idx))
                beat = beats_by_idx.get(li)
                if not beat:
                    continue
                if beat.get("prop_id"):
                    cue["active_prop"] = str(beat["prop_id"])
                    cue["prop_position"] = str(beat.get("prop_position") or "center_desk")
                if beat.get("character_events"):
                    cue["character_events"] = list(beat["character_events"])
                if beat.get("exited_chars"):
                    cue["exited_chars"] = list(beat["exited_chars"])
                if beat.get("pip_speaker"):
                    cue["pip_speaker"] = dict(beat["pip_speaker"])
                if beat.get("emotion_overrides"):
                    cue["emotion_overrides"] = dict(beat["emotion_overrides"])
                if beat.get("camera_motion"):
                    cue["camera_motion"] = str(beat["camera_motion"])
                if beat.get("camera_preset"):
                    cue["camera_preset"] = str(beat["camera_preset"])
                if beat.get("visual_preset"):
                    cue["visual_preset"] = str(beat["visual_preset"])
                if beat.get("flux_broll_id"):
                    cue["flux_broll_id"] = str(beat["flux_broll_id"])
                if beat.get("stat_card"):
                    cue["stat_card"] = dict(beat["stat_card"])
                if beat.get("dynamic_bg"):
                    cue["dynamic_bg"] = str(beat["dynamic_bg"])
            sh_copy["speaker_cues"] = cues

        # Attach Anti-PPT 3–5s visual beats timeline
        sh_copy["visual_beats"] = build_anti_ppt_visual_beats(sh_copy, sp, camera_pace_sec=pace_sec)
        updated_shots.append(sh_copy)

    out["shots"] = updated_shots
    return out
