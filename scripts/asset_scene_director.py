# -*- coding: utf-8 -*-
# Anime-Studio-Factory V9.3-D — Dual-Mode Shadian Asset Scene Director (scripts/asset_scene_director.py)
# Default: SCRIPT_FIRST_CASTING (คิดบทก่อน -> เช็กตัวละครขาดส่งเข้าคิว Tampermonkey -> ครบแล้วค่อยหยิบมาเรนเดอร์)
# Alt:     USE_EXISTING_ONLY    (บังคับหยิบเฉพาะตัวละครที่มีในคลังมาเดินเรื่องเรนเดอร์เลยทันที)
from __future__ import annotations

import base64
import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

if "__file__" in globals():
    REPO_ROOT = Path(__file__).resolve().parent.parent
elif Path("/content/Anime-Studio-Factory").exists():
    REPO_ROOT = Path("/content/Anime-Studio-Factory").resolve()
else:
    REPO_ROOT = Path.cwd().resolve()

SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

HF_PROJECT_DIR = REPO_ROOT / "_hf_project"
SAVED_SCRIPT_PATH = REPO_ROOT / "episodes" / "SHADIAN_LATEST" / "director_script.json"
SKILL_MD_PATH = REPO_ROOT / "skills" / "shadian_comic_director.md"
CATALOG_PATH = REPO_ROOT / "assets" / "asset_catalog.json"


def _get_gemini_keys() -> List[str]:
    from gemini_client import get_free_gemini_keys

    return get_free_gemini_keys(shuffle=True)


def _parse_llm_json(raw_text: str) -> Dict[str, Any]:
    from gemini_client import parse_json_object

    return parse_json_object(raw_text, f"JSON สตอรีบอร์ดจาก AI (len={len(str(raw_text or ''))})")


def _call_gemini_storyboard(prompt_text: str) -> Dict[str, Any]:
    from gemini_client import generate_content_with_rotation

    keys = _get_gemini_keys()
    if not keys:
        raise RuntimeError("ไม่พบ GEMINI_API_KEYS / GEMINI_API_KEY สำหรับคิดบท")

    def _validate_sb(raw_t: str) -> Tuple[bool, Any, str]:
        data = _parse_llm_json(raw_t)
        if isinstance(data.get("scenes"), list) and len(data["scenes"]) >= 3:
            return True, data, ""
        return False, None, "insufficient_scenes"

    _, meta = generate_content_with_rotation(
        prompt_text,
        models=("gemini-4-helium", "gemini-2.5-flash", "gemini-3.1-flash-lite"),
        keys=keys,
        max_keys_per_model=5,
        temperature=0.85,
        response_mime_type="application/json",
        timeout=55,
        validator=_validate_sb,
        on_attempt=lambda mdl, k_idx, _tot: print(
            f"🎬 [Shadian Director] กำลังคิดบทสตอรีบอร์ดด้วย {mdl} (Free#{k_idx})...", flush=True
        ),
    )
    if meta.get("ok") and isinstance(meta.get("value"), dict):
        data = meta["value"]
        used_mdl = str(meta.get("model") or "gemini-4-helium")
        data["llm_model"] = used_mdl
        print(f"✅ [Shadian Director] ได้บทสตอรีบอร์ดครบ {len(data['scenes'])} ซีน (model={used_mdl})!", flush=True)
        return data
    raise RuntimeError(f"คิดบทไม่สำเร็จทุกคีย์: {meta.get('error')}")


SHADIAN_VOICE_CAST: Dict[str, Dict[str, str]] = {
    "narrator": {
        "voice": "Puck",
        "gender": "male",
        "edge_voice": "th-TH-NiwatNeural",
        "edge_rate": "+10%",
        "edge_pitch": "+0Hz",
        "label": "ผู้เล่าเรื่อง",
        "style_hint": "Brisk warm young Thai male storyteller",
    },
    "m07_pao": {
        "voice": "Fenrir",
        "gender": "male",
        "edge_voice": "th-TH-NiwatNeural",
        "edge_rate": "+11%",
        "edge_pitch": "+3Hz",
        "label": "เปา",
        "style_hint": "Lively witty young Thai male office worker",
    },
    "m07_khao": {
        "voice": "Orus",
        "gender": "male",
        "edge_voice": "th-TH-NiwatNeural",
        "edge_rate": "+10%",
        "edge_pitch": "+5Hz",
        "label": "ข้าว",
        "style_hint": "Snappy humorous young Thai male coworker",
    },
    "ton": {
        "voice": "Fenrir",
        "gender": "male",
        "edge_voice": "th-TH-NiwatNeural",
        "edge_rate": "+12%",
        "edge_pitch": "+4Hz",
        "label": "ต้น",
        "style_hint": "Lively playful young Thai male dialogue",
    },
    "friend": {
        "voice": "Orus",
        "gender": "male",
        "edge_voice": "th-TH-NiwatNeural",
        "edge_rate": "+10%",
        "edge_pitch": "+6Hz",
        "label": "เพื่อน",
        "style_hint": "Snappy witty young Thai male best friend",
    },
    "dharma": {
        "voice": "Charon",
        "gender": "male",
        "edge_voice": "th-TH-NiwatNeural",
        "edge_rate": "+4%",
        "edge_pitch": "-6Hz",
        "label": "หลวงพี่ธรรม",
        "style_hint": "Calm grounded mature Thai male mentor",
    },
    "nen": {
        "voice": "Leda",
        "gender": "male",
        "edge_voice": "th-TH-PremwadeeNeural",
        "edge_rate": "+12%",
        "edge_pitch": "+6Hz",
        "label": "เณรน้อย",
        "style_hint": "Bright cheerful young Thai novice voice",
    },
    "may": {
        "voice": "Aoede",
        "gender": "female",
        "edge_voice": "th-TH-PremwadeeNeural",
        "edge_rate": "+10%",
        "edge_pitch": "+2Hz",
        "label": "เมย์",
        "style_hint": "Bright expressive young Thai female dialogue",
    },
}

_FEMALE_ACTOR_HINTS = ("may", "mom", "girl", "woman", "heroine", "female", "sister", "wife", "lady")
_DEEP_MALE_ACTOR_HINTS = ("dharma", "boss", "kru", "teacher", "father", "dad", "monk", "elder", "chief", "master")
_DEFAULT_CAST_PRIORITY = ("m07_pao", "m07_khao", "ton", "friend", "dharma", "nen")


def resolve_shadian_speaker_voice(speaker: str, *, scene_actors: Optional[List[Dict[str, Any]]] = None) -> Tuple[str, Dict[str, str]]:
    """Resolve a Mode 07 scene speaker into a canonical voice profile (eliminating single-voice bleed)."""
    raw = re.sub(r"[^a-z0-9_]+", "_", str(speaker or "").strip().lower()).strip("_")
    if raw in SHADIAN_VOICE_CAST:
        return raw, dict(SHADIAN_VOICE_CAST[raw])

    # Map Thai speaker aliases if emitted by LLM
    raw_str = str(speaker or "").strip()
    if any(k in raw_str for k in ("ผู้เล่า", "narrator", "บรรยาย")):
        return "narrator", dict(SHADIAN_VOICE_CAST["narrator"])
    if any(k in raw_str for k in ("เปา", "pao")):
        return "m07_pao", dict(SHADIAN_VOICE_CAST["m07_pao"])
    if any(k in raw_str for k in ("ข้าว", "khao")):
        return "m07_khao", dict(SHADIAN_VOICE_CAST["m07_khao"])
    if any(k in raw_str for k in ("เพื่อน", "บอล", "เพื่อนชาย")):
        return "friend", dict(SHADIAN_VOICE_CAST["friend"])
    if any(k in raw_str for k in ("เมย์", "หญิง", "สาว", "แม่")):
        return "may", dict(SHADIAN_VOICE_CAST["may"])
    if any(k in raw_str for k in ("หลวงพี่ธรรม", "หลวงพี่", "พี่ธรรม", "ลุง", "ครู", "หัวหน้า")):
        return "dharma", dict(SHADIAN_VOICE_CAST["dharma"])
    if any(k in raw_str for k in ("เณร", "น้อง")):
        return "nen", dict(SHADIAN_VOICE_CAST["nen"])
    if any(k in raw_str for k in ("ต้น", "พระเอก")):
        return "ton", dict(SHADIAN_VOICE_CAST["ton"])

    # If speaker wasn't set, infer from the first actor on stage when present
    if not raw and scene_actors:
        for ac in scene_actors:
            if isinstance(ac, dict) and ac.get("name"):
                cand = re.sub(r"[^a-z0-9_]+", "_", str(ac["name"]).strip().lower()).strip("_")
                if cand:
                    raw = cand
                    break

    if not raw:
        return "narrator", dict(SHADIAN_VOICE_CAST["narrator"])
    if raw in SHADIAN_VOICE_CAST:
        return raw, dict(SHADIAN_VOICE_CAST[raw])
    if any(h in raw for h in _FEMALE_ACTOR_HINTS):
        prof = dict(SHADIAN_VOICE_CAST["may"])
        prof["label"] = raw.replace("_", " ").title()
        return raw, prof
    if any(h in raw for h in _DEEP_MALE_ACTOR_HINTS):
        prof = dict(SHADIAN_VOICE_CAST["dharma"])
        prof["label"] = raw.replace("_", " ").title()
        return raw, prof
    prof = dict(SHADIAN_VOICE_CAST["ton"])
    prof["label"] = raw.replace("_", " ").title()
    return raw, prof


def register_shadian_custom_cast(
    cast_specs: List[Dict[str, Any]],
    catalog: Optional[Dict[str, Any]] = None,
    *,
    upload_to_bank: bool = True,
) -> Dict[str, Dict[str, Any]]:
    """Auto-generate missing Mode 07 (`m07_*`) cutouts from `> CAST:` / `script['cast']` and bind gender voices."""
    if not cast_specs:
        return {}
    try:
        import auto_cast_builder as _acb

        res = _acb.ensure_script_cast_assets(cast_specs, mode="07", upload_to_bank=upload_to_bank)
    except Exception as ex:
        print(f"⚠️ [Mode 07 AutoCast] {ex}", flush=True)
        return {}

    for cid, info in res.items():
        v = info.get("voice") or {}
        _g_voice = str(v.get("voice") or "Fenrir")
        SHADIAN_VOICE_CAST[cid] = {
            "voice": _g_voice,
            "gemini_voice": _g_voice,
            "edge_voice": str(v.get("edge_voice") or "th-TH-NiwatNeural"),
            "gender": str(v.get("gender") or info.get("gender") or "male"),
            "edge_rate": "+12%",
            "edge_pitch": "+0Hz",
            "label": str(info.get("name") or cid),
            "style_hint": f"Expressive lively Thai {info.get('gender', 'male')} comedy voice",
        }
        if isinstance(catalog, dict) and info.get("emotions"):
            chars_map = catalog.setdefault("characters", {})
            c_entry = chars_map.setdefault(cid, {})
            for expr, abs_p in info["emotions"].items():
                c_entry[expr] = abs_p
    return res


def normalize_shadian_cast_and_scenes(
    script: Dict[str, Any],
    catalog: Dict[str, Any],
    *,
    casting_mode: str = "USE_EXISTING_ONLY",
) -> Dict[str, Any]:
    """
    Enforce consistent character casting, multi-speaker separation, and clean scene composition:
    - In USE_EXISTING_ONLY mode, locks all actors deterministically to real catalog characters
      (preferring `m07_pao`, `m07_khao`, `ton`, `friend`, `dharma`, `nen`) so characters never vanish or morph mid-story.
    - Supports optional `cast` / `> CAST:` custom characters via auto_cast_builder with gender-locked voices.
    - Caps on-screen actors to <= 2 per scene for uncluttered visual readability.
    - Ensures each scene has an explicit `speaker` matching an active character or `narrator`,
      and prevents multi-character stories from collapsing into one monolithic voice.
    """
    out = dict(script)
    if isinstance(script.get("cast"), list) and script["cast"]:
        register_shadian_custom_cast(script["cast"], catalog, upload_to_bank=True)
    raw_scenes = [dict(sc) for sc in (script.get("scenes") or []) if isinstance(sc, dict)]
    chars_in_cat = catalog.get("characters") or {}
    available_actors = [a for a in _DEFAULT_CAST_PRIORITY if a in chars_in_cat and chars_in_cat[a]]
    for a in sorted(chars_in_cat.keys()):
        if a not in available_actors and chars_in_cat[a]:
            available_actors.append(a)

    # Deterministic alias map so a hallucinated actor name ALWAYS maps to the same real sprite
    alias_map: Dict[str, str] = {}
    female_available = [a for a in available_actors if any(h in a for h in _FEMALE_ACTOR_HINTS)]

    def _map_actor_name(raw_name: str) -> str:
        norm = re.sub(r"[^a-z0-9_]+", "_", str(raw_name or "").strip().lower()).strip("_")
        if casting_mode != "USE_EXISTING_ONLY" or not available_actors:
            return norm or (available_actors[0] if available_actors else "ton")
        if norm in available_actors:
            return norm
        if norm in alias_map:
            return alias_map[norm]
        # Only map female roles to an actual female sprite when one exists in catalog (never onto male `friend`)
        if any(h in norm for h in _FEMALE_ACTOR_HINTS) and female_available:
            chosen = female_available[0]
        elif any(h in norm for h in _DEEP_MALE_ACTOR_HINTS) and "dharma" in available_actors:
            chosen = "dharma"
        else:
            # Pick least-used available actor to preserve distinct 2-3 character cast
            used_vals = list(alias_map.values())
            chosen = min(available_actors, key=lambda c: used_vals.count(c))
        alias_map[norm] = chosen
        return chosen

    normalized_scenes: List[Dict[str, Any]] = []
    seen_speakers: set = set()
    for idx, sc in enumerate(raw_scenes, start=1):
        sc_copy = dict(sc)
        sc_copy["id"] = int(sc_copy.get("id") or idx)
        # Strip cluttered FX stickers / chaotic shake flags
        sc_copy["fx_stickers"] = []
        sc_copy["beat_fx"] = "clean"

        cleaned_actors: List[Dict[str, Any]] = []
        seen_in_scene: set = set()
        for ac in sc_copy.get("actors") or []:
            if not isinstance(ac, dict):
                continue
            mapped = _map_actor_name(str(ac.get("name") or ""))
            if not mapped or mapped in seen_in_scene:
                continue
            seen_in_scene.add(mapped)
            ac_copy = dict(ac)
            ac_copy["name"] = mapped
            ac_copy["pose"] = re.sub(r"[^a-z0-9_]+", "_", str(ac_copy.get("pose") or "idle").strip().lower()).strip("_") or "idle"
            cleaned_actors.append(ac_copy)
            if len(cleaned_actors) >= 2:
                break

        raw_spk = str(sc_copy.get("speaker") or "").strip()
        if raw_spk:
            spk_key, _ = resolve_shadian_speaker_voice(raw_spk, scene_actors=cleaned_actors)
            if spk_key != "narrator" and casting_mode == "USE_EXISTING_ONLY" and available_actors and spk_key not in available_actors:
                spk_key = _map_actor_name(spk_key)
        else:
            # Alternate cleanly between narrator hook/outro and on-stage characters if LLM omitted speaker
            if idx == 1:
                spk_key = "narrator"
            elif cleaned_actors:
                spk_key = cleaned_actors[(idx - 2) % len(cleaned_actors)]["name"]
            elif available_actors:
                spk_key = available_actors[(idx - 1) % min(2, len(available_actors))]
            else:
                spk_key = "narrator"

        # If a character speaks but wasn't listed on stage, place them cleanly on stage
        if spk_key != "narrator" and spk_key not in seen_in_scene and (casting_mode != "USE_EXISTING_ONLY" or spk_key in available_actors):
            slot = "left_mid" if not cleaned_actors else "right_mid"
            if len(cleaned_actors) >= 2:
                cleaned_actors[-1]["name"] = spk_key
            else:
                cleaned_actors.append({"name": spk_key, "pose": "talk", "slot": slot, "motion": "pop"})

        # Assign uncluttered left/right slots when 2 actors share a scene
        if len(cleaned_actors) == 2:
            cleaned_actors[0]["slot"] = "left_mid"
            cleaned_actors[1]["slot"] = "right_mid"
        elif len(cleaned_actors) == 1 and cleaned_actors[0].get("slot") not in ("center_mid", "closeup_center", "left_mid", "right_mid"):
            cleaned_actors[0]["slot"] = "center_mid"

        sc_copy["actors"] = cleaned_actors
        sc_copy["speaker"] = spk_key
        seen_speakers.add(spk_key)
        normalized_scenes.append(sc_copy)

    # Guard against single-voice monotony if LLM marked every single scene as narrator despite on-stage cast
    if len(normalized_scenes) >= 4 and len(seen_speakers) == 1 and "narrator" in seen_speakers:
        cast_pool = [a for a in ("ton", "friend") if a in available_actors] or available_actors[:2]
        if cast_pool:
            for sc_i, sc_obj in enumerate(normalized_scenes):
                if 0 < sc_i < len(normalized_scenes) - 1:
                    chosen_spk = cast_pool[(sc_i - 1) % len(cast_pool)]
                    sc_obj["speaker"] = chosen_spk
                    if not any(a["name"] == chosen_spk for a in sc_obj["actors"]):
                        sc_obj["actors"] = [{"name": chosen_spk, "pose": "talk", "slot": "center_mid", "motion": "pop"}]

    out["scenes"] = normalized_scenes
    # Remove danmaku clutter so frames stay crisp and readable
    out["danmaku"] = []
    return out


_MONK_SPEECH_RE = re.compile(r"(?:โยม|อาตมา|เจริญพร|หลวงพี่|หลวงพ่อ)")


def _scene_has_monk_speech(text: str) -> bool:
    return bool(_MONK_SPEECH_RE.search(str(text or "")))


_PROP_DIALOGUE_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "coffee_cup": ("กาแฟ", "คาเฟ่", "แก้ว", "ชา", "ลาเต้", "อเมริกาโน", "จิบ", "ดื่ม"),
    "alarm_clock": ("นาฬิกา", "ปลุก", "ตื่น", "นอน", "สาย", "ตี", "โมง", "เดดไลน์"),
    "countdown_calendar": ("ปฏิทิน", "นับถอยหลัง", "เดดไลน์", "กำหนด", "เหลือเวลา"),
    "exam_score_sheet": ("ข้อสอบ", "คะแนน", "ผลสอบ", "เกรด", "กระดาษคำตอบ", "สอบ"),
    "smartphone_tcas": ("มือถือ", "โทรศัพท์", "แชต", "ไลน์", "หน้าจอ", "แจ้งเตือน", "แอป", "โซเชียล"),
    "stack_books": ("หนังสือ", "ตำรา", "อ่านหนังสือ", "ติว", "ชีต", "กองหนังสือ"),
    "pencil_highlighter": ("ปากกา", "ดินสอ", "ไฮไลต์", "จดโน้ต", "ขีดเส้น"),
    "hanging_id_tag": ("บัตรพนักงาน", "ป้ายชื่อ", "บัตรประจำตัว"),
}


def _prop_matches_dialogue(prop_name: str, narration: str) -> bool:
    """Only allow Mode 07 floating prop badges when the prop genuinely matches the scene's dialogue."""
    stem = Path(str(prop_name or "").strip().lower()).stem
    if not stem or stem in ("null", "none", "blank_tag", "empty_tag"):
        return False
    narr = str(narration or "").strip().lower()
    if not narr:
        return False
    kws = _PROP_DIALOGUE_KEYWORDS.get(stem)
    if kws is not None:
        return any(kw in narr for kw in kws)
    # Unknown prop: only allow if its stem token appears directly in the text
    return stem.replace("_", " ") in narr or stem in narr


def build_director_prompt(catalog: Dict[str, Any], casting_mode: str, custom_prompt: str) -> str:
    from drive_asset_bank import format_catalog_for_prompt

    skill_txt = SKILL_MD_PATH.read_text(encoding="utf-8") if SKILL_MD_PATH.exists() else ""
    cat_block = format_catalog_for_prompt(catalog, domain="comic")

    if casting_mode == "USE_EXISTING_ONLY":
        cast_rule = (
            "โหมด CASTING = USE_EXISTING_ONLY: บังคับล็อกนักแสดงหลัก 2-3 ตัวเดิมตลอดทั้งเรื่องจากรายการ "
            "[1. CHARACTERS & POSES] ด้านล่างเท่านั้น (แนะนำใช้คู่ m07_pao กับ m07_khao หรือ ton กับ friend) "
            "ห้ามเปลี่ยนชื่อตัวละครกลางเรื่องและห้ามแต่งตัวละครนอกลิสต์ — ตัวละครฆราวาส (m07_pao, m07_khao, ton, friend) "
            "ต้องพูดภาษาพูดคนทั่วไป (ห้ามใช้คำพระอย่าง 'โยม' หรือ 'อาตมา')"
        )
    else:
        cast_rule = (
            "โหมด CASTING = SCRIPT_FIRST_CASTING (Default): ให้ล็อกนักแสดงหลัก 2-3 ตัวให้คงที่ตลอดทั้งเรื่อง "
            "ถ้ามีตัวละคร/ท่าใน [1. CHARACTERS & POSES] ให้หยิบใช้ได้เลย หากต้องเพิ่มตัวละครใหม่ให้ระบุใน character_specs ให้ชัดเจน "
            "ตัวละครฆราวาสต้องพูดภาษาคนทั่วไป (ห้ามใช้คำพระอย่าง 'โยม'/'อาตมา')"
        )

    topic_line = custom_prompt.strip() or (
        "สุ่มเรื่องสั้นตลกร้าย/หักมุมแฝงข้อคิดชีวิตความยาว 45-55 วินาที (6-8 ซีน) "
        "แนวออฟฟิศหรือชีวิตประจำวันที่มีบทสนทนาสลับเสียงกันชัดเจนระหว่างตัวละคร 2-3 ตัว แล้วจบด้วยข้อคิดเฉียบๆ"
    )

    return (
        f"{skill_txt}\n\n"
        f"{cat_block}\n\n"
        f"=== MISSION (CLEAN MULTI-VOICE SHADIAN 2D) ===\n"
        f"{cast_rule}\n"
        "กฎเสียงพากย์หลายตัวละคร (ห้ามเสียงเดียวทั้งเรื่องเด็ดขาด!):\n"
        "- ทุกซีนต้องระบุฟิลด์ \"speaker\" ให้ชัดเจน: ใช้ \"narrator\" เฉพาะซีนปูเรื่อง/สรุป และใช้ชื่อตัวละคร (เช่น \"m07_pao\", \"m07_khao\", \"ton\", \"friend\") ในซีนบทพูดโต้ตอบ เพื่อให้ระบบแยกเสียงพากย์แต่ละตัวละครชัดเจน\n"
        "- จัดฉากให้สะอาดตา อ่านง่าย: ใส่ตัวละครไม่เกิน 2 ตัวต่อซีน, ไม่ต้องใส่สติกเกอร์รกหน้าจอ, ไม่ต้องใส่ danmaku วิ่งกวนสายตา\n"
        f"โจทย์เรื่องตอนนี้: {topic_line}\n\n"
        "ตอบกลับเป็น JSON OBJECT เดียวตามโครงสร้างนี้เท่านั้น:\n"
        "{\n"
        '  "episode_id": "SHADIAN_EP01",\n'
        '  "title": "ชื่อตอนภาษาไทยสั้นๆ กระแทกใจ",\n'
        '  "character_specs": {\n'
        '    "m07_pao": "witty expressive Thai male office worker",\n'
        '    "m07_khao": "sharp humorous Thai male coworker"\n'
        "  },\n"
        '  "scenes": [\n'
        "    {\n"
        '      "id": 1,\n'
        '      "speaker": "narrator | m07_pao | m07_khao | ton | friend",\n'
        '      "shot_type": "closeup_hook | dialogue_two_shot | reaction_cut | aftermath_twist",\n'
        '      "narration": "บทพูดหรือบทเล่าภาษาไทยธรรมชาติสั้นกระชับ (1-2 ประโยค)",\n'
        '      "bg": "ชื่อไฟล์จากคลัง หรือ NEW",\n'
        '      "bg_prompt": "English empty background prompt (no humans, clean 2D anime comic background) เมื่อ bg==NEW",\n'
        '      "bg_save_name": "bg_office_night.png",\n'
        '      "fg_prop": null,\n'
        '      "actors": [\n'
        '        {"name": "m07_pao", "pose": "idle", "slot": "left_mid", "motion": "pop"},\n'
        '        {"name": "m07_khao", "pose": "talk", "slot": "right_mid", "motion": "pop"}\n'
        "      ]\n"
        "    }\n"
        "  ]\n"
        "}\n"
    )


def _resolve_shadian_actor_sprite(
    actor: str,
    pose: str,
    catalog: Dict[str, Any],
    *,
    monk_speech: bool = False,
) -> Optional[Path]:
    """Resolve a Mode 07 character sprite from catalog or canonical `assets/sprites/{m07,m06}` paths."""
    from drive_asset_bank import resolve_asset_to_local

    actor_l = re.sub(r"[^a-z0-9_]+", "_", str(actor or "").strip().lower()).strip("_")
    pose_l = re.sub(r"[^a-z0-9_]+", "_", str(pose or "idle").strip().lower()).strip("_") or "idle"
    if not actor_l:
        return None

    # Character consistency lock: `พี่ธรรม` (`dharma`/`monk`) ALWAYS wears proper Buddhist monk robe
    # when speaking monk speech (`โยม`/`อาตมา`) or acting as monk mentor.
    if actor_l in ("monk", "m06_monk") or (actor_l == "dharma" and monk_speech):
        m06_dir = REPO_ROOT / "assets" / "sprites" / "m06"
        pref = "talk" if pose_l == "talk" else "neutral"
        for cand in (m06_dir / f"m06_monk_{pref}.png", m06_dir / "m06_monk_neutral.png"):
            if cand.is_file() and cand.stat().st_size > 0:
                return cand

    direct = resolve_asset_to_local(pose_l, catalog, category="characters", actor=actor_l)
    if direct and direct.is_file() and direct.stat().st_size > 0:
        return direct

    chars_in_cat = catalog.get("characters") or {}
    poses_map = chars_in_cat.get(actor_l) or {}
    pose_keys = [pose_l]
    if pose_l in ("idle", "front_calm", "base"):
        pose_keys.extend(["idle", "neutral", actor_l])
    for pk in pose_keys:
        entry = poses_map.get(pk)
        if isinstance(entry, dict):
            lp = str(entry.get("local_path") or "").strip()
            if lp:
                cand = Path(lp)
                if not cand.is_absolute():
                    cand = REPO_ROOT / cand
                if cand.is_file() and cand.stat().st_size > 0:
                    return cand

    # Direct canonical repo disk fallback (`assets/sprites/m07/` & `assets/sprites/m06/`)
    m07_dir = REPO_ROOT / "assets" / "sprites" / "m07"
    m06_dir = REPO_ROOT / "assets" / "sprites" / "m06"
    disk_candidates: List[Path] = []
    if pose_l in ("idle", "front_calm", "base"):
        disk_candidates.extend(
            [
                m07_dir / f"{actor_l}_neutral.png",
                m07_dir / f"{actor_l}.png",
                m07_dir / f"{actor_l}_{pose_l}.png",
                m06_dir / f"{actor_l}_neutral.png",
            ]
        )
    else:
        disk_candidates.extend(
            [
                m07_dir / f"{actor_l}_{pose_l}.png",
                m07_dir / f"{actor_l}_neutral.png",
                m07_dir / f"{actor_l}.png",
                m06_dir / f"{actor_l}_{pose_l}.png",
            ]
        )
    for cand in disk_candidates:
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
    return None


def audit_missing_assets(script: Dict[str, Any], catalog: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    from drive_asset_bank import resolve_asset_to_local

    char_specs = script.get("character_specs") or {}
    ep_id = str(script.get("episode_id") or "SHADIAN_AUTO").strip()
    missing_items: List[Dict[str, Any]] = []
    summary_lines: List[str] = []
    seen_keys: set = set()
    order_no = 1

    base_style = (
        "2D Chinese shadian comic / flat cel-shaded cartoon character sticker, bold clean black ink outlines, "
        "isolated full-body cutout on a PURE SOLID WHITE (#FFFFFF) background, no text, no watermark, no floor background"
    )

    actors_needed: Dict[str, List[str]] = {}
    for sc in script.get("scenes") or []:
        for ac in sc.get("actors") or []:
            if not isinstance(ac, dict):
                continue
            name = re.sub(r"[^a-z0-9_]+", "_", str(ac.get("name") or "").strip().lower()).strip("_")
            pose = re.sub(r"[^a-z0-9_]+", "_", str(ac.get("pose") or "front_calm").strip().lower()).strip("_")
            if not name:
                continue
            actors_needed.setdefault(name, [])
            if pose not in actors_needed[name]:
                actors_needed[name].append(pose)

    chars_in_cat = catalog.get("characters") or {}
    for actor, poses in actors_needed.items():
        has_any_base = (actor in chars_in_cat and bool(chars_in_cat[actor])) or (
            REPO_ROOT / "assets" / "sprites" / "m07" / f"{actor}.png"
        ).is_file() or (
            REPO_ROOT / "assets" / "sprites" / "m07" / f"{actor}_neutral.png"
        ).is_file()
        ordered_poses = list(poses)
        if not has_any_base and "front_calm" not in ordered_poses and "idle" not in ordered_poses:
            ordered_poses.insert(0, "front_calm")

        desc = str(char_specs.get(actor) or f"expressive 2D comic character named {actor}")
        for pose in ordered_poses:
            if _resolve_shadian_actor_sprite(actor, pose, catalog):
                continue
            frame_name = f"{actor}__{pose}"
            if frame_name in seen_keys:
                continue
            seen_keys.add(frame_name)

            is_base = pose in ("front_calm", "idle", "base") and not has_any_base
            if is_base:
                pr = f"Generate {base_style}. Character design: {desc}. Standing full body front 3/4 view, calm expression."
            else:
                pr = (
                    f"Keep the EXACT character from the attached reference image (100% identical face, hair, outfit, colors). "
                    f"Pose/Angle: {pose.replace('_', ' ')}. {base_style}."
                )
            missing_items.append({
                "episode_id": ep_id,
                "order_no": order_no,
                "char_id": actor,
                "frame_name": frame_name,
                "prompt": pr,
                "status": "PENDING",
            })
            summary_lines.append(f"🎭 ตัวละครขาด: {frame_name}")
            order_no += 1

    for sc in script.get("scenes") or []:
        fg = str(sc.get("fg_prop") or "").strip()
        if not fg or fg.lower() in ("null", "none"):
            continue
        if resolve_asset_to_local(fg, catalog, category="props"):
            continue
        fg_name = Path(fg).name
        if (
            (REPO_ROOT / "assets" / "props" / fg_name).is_file()
            or (REPO_ROOT / "assets" / "asset_bank" / "props" / fg_name).is_file()
        ):
            continue
        stem = re.sub(r"^prop[_-]+", "", Path(fg).stem.lower())
        frame_name = f"prop__{stem}"
        if frame_name in seen_keys:
            continue
        seen_keys.add(frame_name)
        missing_items.append({
            "episode_id": ep_id,
            "order_no": order_no,
            "char_id": "prop",
            "frame_name": frame_name,
            "prompt": (
                f"2D anime cartoon foreground prop: front-facing {stem.replace('_', ' ')}, "
                "bold clean black ink outlines, flat cel shading, isolated on a PURE SOLID WHITE (#FFFFFF) background, no characters, no text."
            ),
            "status": "PENDING",
        })
        summary_lines.append(f"🪑 Prop บังหน้าขาด: {frame_name}")
        order_no += 1

    return missing_items, summary_lines


def push_missing_to_gas_queue(items: List[Dict[str, Any]]) -> bool:
    gas_url = (
        os.environ.get("DHARMA_GAS_URL", "").strip()
        or os.environ.get("GAS_URL", "").strip()
        or os.environ.get("SHEET_GAS_URL", "").strip()
    )
    if not gas_url or not items:
        return False
    try:
        r = requests.post(gas_url, json={"action": "enqueue_chars", "items": items}, timeout=25)
        if r.status_code == 200:
            data = r.json()
            print(f"📤 [GAS Queue] ส่งตัวละครที่ขาดเข้าแท็บ char_gen_queue สำเร็จ! (เพิ่ม {data.get('added', len(items))} รายการ)", flush=True)
            return True
    except Exception as ex:
        print(f"⚠️ [GAS Queue] ส่งคิวไม่สำเร็จ: {str(ex)[:80]}", flush=True)
    return False


def _img_to_data_uri(p: Optional[Path]) -> str:
    if not p or not p.exists():
        return ""
    ext = p.suffix.lower()
    mime = "image/svg+xml" if ext == ".svg" else ("image/jpeg" if ext in (".jpg", ".jpeg") else "image/png")
    return f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"


def _generate_empty_bg_with_flux(bg_prompt: str, out_path: Path) -> bool:
    import shared_media_core as smc

    safe_prompt = (
        f"2D anime cartoon background scenery, empty location, clean cel shading, vertical 9:16 composition, "
        f"{bg_prompt}, vibrant cinematic lighting, no text, no watermark, no letters"
    )
    fallback_p = (
        "2D anime cartoon minimalist room background scenery, sunlit wooden window, calm empty interior, "
        "clean cel shading, vertical 9:16 composition, no text, no watermark, no letters"
    )
    try:
        return bool(
            smc.generate_flux_image_failfast(
                safe_prompt,
                out_path,
                target_size=(1080, 1920),
                shot_idx=1,
                fallback_safe_prompt=fallback_p,
                mode="07",
                aspect_ratio="9:16",
            )
        )
    except Exception as ex:
        print(f"⚠️ [Shadian BG FLUX] {str(ex)[:90]}", flush=True)
    return False

def _build_master_audio_wav(
    out_dir: Path,
    audio_dir: Path,
    total_dur: float,
    bgm_vol: float = 0.13,
    sfx_events: Optional[List[Tuple[float, str]]] = None,
) -> Path:
    # สร้าง _hf_project/master_audio.wav (44.1kHz stereo WAV) ตามสเปกของ hf_render_runner.mjs เป๊ะๆ
    master_wav = out_dir / "master_audio.wav"
    voice_src = audio_dir / "episode_voice_master.mp3"

    if not voice_src.exists():
        seg_files = sorted(audio_dir.glob("s*.mp3"))
        if seg_files:
            lst = audio_dir / "_concat_list.txt"
            lst.write_text("\n".join(f"file '{p.resolve()}'" for p in seg_files), encoding="utf-8")
            voice_src = audio_dir / "_concat_voice.mp3"
            subprocess.run(
                ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c:a", "libmp3lame", "-b:a", "160k", str(voice_src)],
                check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

    bgm_path: Optional[Path] = None
    chosen_txt = out_dir / "chosen_bgm.txt"
    cand_bgm = ""
    if chosen_txt.exists():
        cand_bgm = chosen_txt.read_text(encoding="utf-8", errors="ignore").strip()
    if not cand_bgm:
        cand_bgm = os.environ.get("CHOSEN_BGM_PATH", "").strip()
    if cand_bgm:
        bp = Path(cand_bgm)
        if not bp.is_absolute():
            bp = REPO_ROOT / bp
        if bp.exists():
            bgm_path = bp
    if bgm_path is None:
        kit_comedy = REPO_ROOT / "assets" / "bgm" / "comedy" / "bgm_comedy_01_Happy_Whistling_Ukulele.mp3"
        if kit_comedy.is_file() and kit_comedy.stat().st_size > 10000:
            bgm_path = kit_comedy

    if voice_src.exists() and bgm_path and bgm_path.exists():
        import audio_mastering as _am

        eff_vol = _am.get_default_bgm_volume("07")
        fc = _am.build_ducking_and_master_filter(
            duration_sec=float(total_dur),
            target_lufs=-14.5,
            true_peak_db=-1.5,
            bgm_volume=eff_vol,
            fade_in_sec=1.2,
            fade_out_sec=1.5,
        )
        r = subprocess.run(
            ["ffmpeg", "-y", "-i", str(voice_src), "-stream_loop", "-1", "-i", str(bgm_path),
             "-filter_complex", fc, "-map", "[aout]", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(master_wav)],
            capture_output=True, text=True,
        )
        if r.returncode == 0 and master_wav.exists() and master_wav.stat().st_size > 4000:
            if sfx_events:
                _am.mix_sfx_events_into_wav(master_wav, sfx_events, sfx_gain_db=-7.5)
            print(f"🔊 [Master WAV] มิกซ์เสียงพากย์ + Voice-First Ducking BGM ({bgm_path.name}, vol={eff_vol}) -> {master_wav.name}", flush=True)
            return master_wav

    if voice_src.exists():
        af_pad = f"apad=whole_dur={max(0.5, float(total_dur)):.3f}" if float(total_dur or 0.0) > 0.5 else "anull"
        r = subprocess.run(
            ["ffmpeg", "-y", "-i", str(voice_src), "-af", af_pad, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(master_wav)],
            capture_output=True, text=True,
        )
        if r.returncode == 0 and master_wav.exists():
            if sfx_events:
                try:
                    import audio_mastering as _am

                    _am.mix_sfx_events_into_wav(master_wav, sfx_events, sfx_gain_db=-7.5)
                except Exception:
                    pass
            print(f"🔊 [Master WAV] แปลงเสียงพากย์ล้วน -> {master_wav.name} ({total_dur:.2f}s)", flush=True)
            return master_wav

    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", f"{max(3.0, total_dur):.2f}", "-c:a", "pcm_s16le", str(master_wav)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print(f"⚠️ [Master WAV] สร้างแทร็กเงียบกัน FFmpeg พัง ({total_dur:.1f}s)", flush=True)
    return master_wav


def _log_shadian_to_sheet(script: Dict[str, Any]) -> None:
    gas_url = os.environ.get("DHARMA_GAS_URL", "").strip()
    if not gas_url:
        return
    try:
        spoken = "\n".join(str(sc.get("narration") or "").strip() for sc in (script.get("scenes") or []))
        requests.post(
            gas_url,
            json={
                "action": "log_dharma_episode",
                "episode_code": script.get("episode_id", "SHADIAN_EP"),
                "status": "ผลิตแล้ว",
                "story_mode": "SHADIAN_ASSET_DIRECTOR",
                "idea": script.get("title", ""),
                "spoken_script": spoken,
                "voices_cast": "Shadian Multi-Voice",
                "review_status": "รอตรวจ",
            },
            timeout=20,
        )
    except Exception:
        pass


def _resolve_shadian_expected_gender(spk_key: str, prof: Dict[str, str]) -> str:
    """Resolve acoustic F0 gender gate for Mode 07 speakers (adult/teen male <= 165 Hz, female >= 155 Hz)."""
    key_l = str(spk_key or "").strip().lower()
    if key_l == "nen":
        # Child novice character intentionally uses a higher-pitched youth voice
        return ""
    g = str(prof.get("gender") or "male").strip().lower()
    return g if g in ("male", "female") else "male"


def _postprocess_and_qc_scene_audio(
    raw_src: Path,
    proc_wav: Path,
    clean_text: str,
    *,
    trim_silence: bool = True,
    speed: float = 1.08,
    pad_tail: float = 0.12,
    expected_gender: str = "",
) -> Tuple[bool, str, float]:
    """Route raw TTS audio through Mode 01 proven Thai filter chain and verify via _analyze_wav_health."""
    from shared_media_core import build_thai_tts_audio_filter, postprocess_tts_to_wav
    from audiobook_qc_agent import _analyze_wav_health

    af = build_thai_tts_audio_filter(
        trim_silence=trim_silence,
        speed=speed,
        pad_tail=pad_tail,
        highpass_hz=80,
        fade_in_sec=0.015,
        loudnorm=True,
    )
    postprocess_tts_to_wav(raw_src, proc_wav, af_filter=af, sample_rate=44100, channels=2)
    return _analyze_wav_health(
        proc_wav,
        clean_text,
        qc_profile="MODE07",
        expected_gender=expected_gender,
    )


def _synthesize_scene_voice_mp3(text: str, out_mp3: Path, speaker: str = "narrator") -> Tuple[bool, str]:
    """
    Synthesize a single Mode 07 scene line using the Mode 01 proven standard (ZERO English prompt leak):
    1) Primary: Pure Thai text -> `shared_media_core.gemini_tts_with_cooldown` -> `build_thai_tts_audio_filter`
       -> `audiobook_qc_agent._analyze_wav_health(..., qc_profile='MODE07', expected_gender=...)`.
       - If a male line fails `median_f0_hz > 165.0 Hz`, automatically retries once with a grounded male
         voice (`Charon` or `Orus`).
    2) Fallback: Edge-TTS (`th-TH-NiwatNeural` / `th-TH-PremwadeeNeural`) -> `build_thai_tts_audio_filter`
       -> `_analyze_wav_health`.
    """
    txt = str(text or "").strip()
    if not txt:
        return False, "empty"
    try:
        from thai_tts_normalizer import normalize_for_tts

        txt = normalize_for_tts(txt, mode="ANIME")
    except Exception:
        pass
    txt = txt.strip()

    from audiobook_qc_agent import estimate_median_f0_hz

    spk_key, prof = resolve_shadian_speaker_voice(speaker)
    gem_voice = str(prof.get("voice") or prof.get("gemini_voice") or "Puck")
    expected_gender = _resolve_shadian_expected_gender(spk_key, prof)
    grounded_male_voice = "Orus" if gem_voice == "Charon" else "Charon"
    raw_wav = out_mp3.with_suffix(".raw.wav")
    proc_wav = out_mp3.with_suffix(".proc.wav")
    last_reason = "tts_failed"

    # 1) Primary: Pure Thai Gemini TTS (zero English "Voice lock:" prefix!) + filter + Audio/F0 QC
    cur_voice = gem_voice
    for attempt in range(1, 3):
        try:
            from shared_media_core import gemini_tts_with_cooldown

            if gemini_tts_with_cooldown(txt, cur_voice, raw_wav) and raw_wav.exists() and raw_wav.stat().st_size > 2000:
                ok_qc, qc_reason, qc_dur = _postprocess_and_qc_scene_audio(
                    raw_wav,
                    proc_wav,
                    txt,
                    trim_silence=True,
                    speed=1.08,
                    pad_tail=0.12,
                    expected_gender=expected_gender,
                )
                f0_hz = estimate_median_f0_hz(proc_wav) if proc_wav.exists() else 0.0
                raw_wav.unlink(missing_ok=True)
                if ok_qc:
                    r = subprocess.run(
                        ["ffmpeg", "-y", "-v", "error", "-i", str(proc_wav), "-ar", "44100", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "160k", str(out_mp3)],
                        capture_output=True, text=True, timeout=30,
                    )
                    proc_wav.unlink(missing_ok=True)
                    if r.returncode == 0 and out_mp3.exists() and out_mp3.stat().st_size > 2000:
                        print(
                            f"  🎙️ [Shadian Multi-Voice] speaker={spk_key} -> Gemini({cur_voice}) | {qc_dur:.2f}s | median_f0_hz={f0_hz:.1f}Hz | QC=OK",
                            flush=True,
                        )
                        return True, f"gemini:{cur_voice}"
                    last_reason = "mp3_encode_failed"
                else:
                    last_reason = qc_reason
                    proc_wav.unlink(missing_ok=True)
                    is_male_pitch_fail = expected_gender == "male" and (f0_hz > 165.0 or "F0=" in qc_reason)
                    if attempt == 1 and is_male_pitch_fail:
                        print(
                            f"  ⚠️ [Shadian Pitch Gate] speaker={spk_key} ({cur_voice}) median_f0_hz={f0_hz:.1f}Hz > 165.0Hz -> retrying grounded male voice ({grounded_male_voice})",
                            flush=True,
                        )
                        cur_voice = grounded_male_voice
                    else:
                        print(
                            f"  ⚠️ [Shadian Audio QC] speaker={spk_key} ({cur_voice}) attempt {attempt}/2 rejected (median_f0_hz={f0_hz:.1f}Hz): {qc_reason}",
                            flush=True,
                        )
            else:
                raw_wav.unlink(missing_ok=True)
                break
        except Exception as ex:
            last_reason = str(ex)[:90]
            print(f"  ⚠️ [Shadian Gemini TTS {spk_key}] {last_reason}", flush=True)
            raw_wav.unlink(missing_ok=True)
            proc_wav.unlink(missing_ok=True)
            break

    # 2) Fallback: Edge-TTS -> Thai filter -> Audio/F0 QC
    edge_raw = out_mp3.with_suffix(".edge.mp3")
    edge_voice = "th-TH-NiwatNeural" if expected_gender == "male" else prof["edge_voice"]
    try:
        from shared_media_core import synthesize_edge_tts_safe

        ok_e = synthesize_edge_tts_safe(
            txt,
            edge_raw,
            voice=edge_voice,
            rate=prof["edge_rate"],
            pitch=prof["edge_pitch"],
            timeout=40,
            min_bytes=2000,
            fallback_silence=False,
            run_fn=subprocess.run,
        )
        if ok_e and edge_raw.exists() and edge_raw.stat().st_size > 2000:
            ok_qc, qc_reason, qc_dur = _postprocess_and_qc_scene_audio(
                edge_raw,
                proc_wav,
                txt,
                trim_silence=True,
                speed=1.0,
                pad_tail=0.12,
                expected_gender=expected_gender,
            )
            f0_edge = estimate_median_f0_hz(proc_wav) if proc_wav.exists() else 0.0
            edge_raw.unlink(missing_ok=True)
            if ok_qc:
                r = subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-i", str(proc_wav), "-ar", "44100", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "160k", str(out_mp3)],
                    capture_output=True, text=True, timeout=30,
                )
                proc_wav.unlink(missing_ok=True)
                if r.returncode == 0 and out_mp3.exists() and out_mp3.stat().st_size > 2000:
                    print(
                        f"  🎙️ [Shadian Multi-Voice Fallback] speaker={spk_key} -> Edge({edge_voice} {prof['edge_pitch']}) | {qc_dur:.2f}s | median_f0_hz={f0_edge:.1f}Hz | QC=OK",
                        flush=True,
                    )
                    return True, f"edge:{edge_voice}"
            else:
                last_reason = qc_reason
                proc_wav.unlink(missing_ok=True)
                print(
                    f"  ❌ [Shadian Audio QC] speaker={spk_key} Edge fallback rejected (median_f0_hz={f0_edge:.1f}Hz): {qc_reason}",
                    flush=True,
                )
    except Exception as ex:
        last_reason = str(ex)[:90]
        print(f"  ⚠️ [Shadian Edge TTS {spk_key}] {last_reason}", flush=True)
        edge_raw.unlink(missing_ok=True)
        proc_wav.unlink(missing_ok=True)

    out_mp3.unlink(missing_ok=True)
    return False, f"qc_failed:{last_reason}"


def _fallback_scene_tts_mp3(text: str, out_mp3: Path, gender: str = "MALE") -> bool:
    spk = "may" if str(gender or "MALE").strip().upper().startswith("F") else "narrator"
    ok, _ = _synthesize_scene_voice_mp3(text, out_mp3, speaker=spk)
    return ok


FINAL_TAIL_PAD_SEC = 0.6


def _concat_scene_mp3s_with_gaps(
    audio_paths: List[Path],
    master_mp3: Path,
    gap_sec: float = 0.18,
    tail_pad_sec: float = 0.0,
) -> bool:
    """Concatenate distinct per-scene speaker MP3s into episode_voice_master.mp3 with crisp turn gaps and optional tail padding."""
    valid = [p for p in audio_paths if p.is_file() and p.stat().st_size > 500]
    if not valid:
        return False
    gap_mp3 = master_mp3.with_name("_turn_gap.mp3")
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", f"{max(0.05, float(gap_sec)):.2f}",
            "-c:a", "libmp3lame", "-b:a", "160k", str(gap_mp3),
        ],
        check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    tail_mp3 = master_mp3.with_name("_tail_pad.mp3")
    if float(tail_pad_sec or 0.0) > 0.01:
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-t", f"{float(tail_pad_sec):.2f}",
                "-c:a", "libmp3lame", "-b:a", "160k", str(tail_mp3),
            ],
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    list_lines: List[str] = []
    for idx, p in enumerate(valid):
        list_lines.append(f"file '{p.resolve()}'")
        if idx < len(valid) - 1 and gap_mp3.is_file():
            list_lines.append(f"file '{gap_mp3.resolve()}'")
    if tail_mp3.is_file():
        list_lines.append(f"file '{tail_mp3.resolve()}'")
    lst_path = master_mp3.with_name("_multivoice_concat.txt")
    lst_path.write_text("\n".join(list_lines) + "\n", encoding="utf-8")
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst_path), "-ar", "44100", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "160k", str(master_mp3)],
        capture_output=True, text=True, timeout=90,
    )
    gap_mp3.unlink(missing_ok=True)
    tail_mp3.unlink(missing_ok=True)
    return r.returncode == 0 and master_mp3.is_file() and master_mp3.stat().st_size > 2000


def normalize_thai_subtitle_spacing(text: str) -> str:
    """
    Normalize Thai subtitle punctuation and spacing cleanly for Mode 07 karaoke & SRT:
    - Removes zero-width noise and collapses repeated whitespace
    - Strips stray spaces before `!`, `?`, `,`, `…`, or Thai combining marks
    - Ensures a single clean space after `!` or `?` before Thai/alphanumeric text
    """
    s = str(text or "")
    s = re.sub(r"[\u200b\u200c\u200d\ufeff]+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""
    # Remove stray space before punctuation or Thai combining vowels/tone marks
    s = re.sub(r"\s+([!?,…])", r"\1", s)
    s = re.sub(r"\s+([\u0E30-\u0E3A\u0E47-\u0E4E])", r"\1", s)
    # Ensure a single space after ! or ? when immediately followed by Thai/Latin/digit text
    s = re.sub(r"([!?]+)([\u0E00-\u0E7FA-Za-z0-9])", r"\1 \2", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def _tokenize_thai_segment_for_subtitles(segment: str) -> List[str]:
    """Tokenize a single space-free Thai/mixed segment into word units without breaking combining marks."""
    if not segment:
        return []
    raw_tokens: List[str] = []
    try:
        from pythainlp.tokenize import word_tokenize as _th_tok

        raw_tokens = [t for t in _th_tok(segment, engine="newmm", keep_whitespace=False) if t]
    except Exception:
        # Clean fallback when pythainlp is unavailable (e.g. minimal CI runner):
        # keep punctuation attached and split long runs only on Thai base-character clusters.
        raw_tokens = re.findall(r"[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*|[\u0E40-\u0E44]?[\u0E01-\u0E2E][\u0E30-\u0E3A\u0E47-\u0E4E]*|\S", segment)

    # Merge orphan punctuation or combining marks back onto the preceding unit
    merged: List[str] = []
    for tok in raw_tokens:
        if merged and (
            re.fullmatch(r"[!?,….\"'ๆฯ)\]]+", tok)
            or re.match(r"^[\u0E30-\u0E3A\u0E47-\u0E4E]", tok)
        ):
            merged[-1] += tok
        else:
            merged.append(tok)
    return merged


def split_thai_subtitle_pages(text: str, max_chars: int = 48) -> List[str]:
    """
    Split a scene's Thai narration into short, balanced 1-2 line plain subtitle pages:
    - Preserves punctuation & spacing via `normalize_thai_subtitle_spacing`
    - Respects Thai word boundaries (never splits combining marks or injects phantom spaces)
    """
    clean = normalize_thai_subtitle_spacing(text)
    if not clean:
        return []
    limit = max(20, int(max_chars))
    if len(clean) <= limit:
        return [clean]

    # Preserve original real spaces by attaching trailing space to the last word of each segment
    segments = clean.split(" ")
    units: List[str] = []
    for seg_idx, seg in enumerate(segments):
        toks = _tokenize_thai_segment_for_subtitles(seg)
        if not toks:
            continue
        if seg_idx < len(segments) - 1:
            toks[-1] = toks[-1] + " "
        units.extend(toks)

    if not units:
        return [clean]

    num_pages = max(1, (len(clean) + limit - 1) // limit)
    target = max(18, (len(clean) + num_pages - 1) // num_pages)

    pages: List[str] = []
    cur = ""
    total_len = sum(len(u) for u in units)
    consumed = 0
    for tok in units:
        cand = cur + tok
        cand_stripped = cand.strip()
        cur_stripped = cur.strip()
        remaining_after = total_len - consumed

        if cur_stripped and len(cand_stripped) > limit:
            pages.append(cur_stripped)
            cur = tok.lstrip()
        elif (
            cur_stripped
            and len(pages) < num_pages - 1
            and len(cur_stripped) >= target
            and (cur.endswith(" ") or cur_stripped.endswith(("!", "?", "…", ",")))
            and remaining_after >= 8
        ):
            pages.append(cur_stripped)
            cur = tok.lstrip()
        elif (
            cur_stripped
            and len(pages) < num_pages - 1
            and len(cand_stripped) > target + 4
            and len(cur_stripped) >= int(target * 0.7)
            and remaining_after >= 8
        ):
            pages.append(cur_stripped)
            cur = tok.lstrip()
        else:
            cur = cand
        consumed += len(tok)

    if cur.strip():
        pages.append(cur.strip())
    pages = pages or [clean]
    try:
        from thai_tts_normalizer import rebalance_thai_subtitle_orphans

        pages = rebalance_thai_subtitle_orphans(pages, max_chars=limit) or pages
    except Exception:
        pass
    return pages


def build_plain_subtitle_cues(timings: List[Dict[str, Any]], *, max_chars: int = 48) -> List[Dict[str, Any]]:
    """Build timed plain subtitle pages distributed proportionally across each scene's speech window,
    holding the final cue visible through the scene's full padded `end`."""
    cues: List[Dict[str, Any]] = []
    for tm in timings:
        if not isinstance(tm, dict):
            continue
        raw_text = str(tm.get("narration") or "")
        pages = split_thai_subtitle_pages(raw_text, max_chars=max_chars)
        if not pages:
            continue
        s_t = float(tm.get("start") or 0.0)
        e_t = float(tm.get("end") or s_t)
        speech_e = float(tm.get("speech_end") or e_t)
        speech_e = min(e_t, max(s_t + 0.05, speech_e))
        dur = max(0.05, speech_e - s_t)
        weights = [max(1, len(p.replace(" ", ""))) for p in pages]
        tot_w = sum(weights)
        cur = s_t
        for p_idx, (pg, w) in enumerate(zip(pages, weights)):
            nxt = e_t if p_idx == len(pages) - 1 else round(cur + dur * (w / tot_w), 3)
            cues.append(
                {
                    "start": round(cur, 3),
                    "end": round(max(cur + 0.05, nxt), 3),
                    "text": pg,
                }
            )
            cur = nxt
    return cues


def build_shadian_html_and_meta(script: Dict[str, Any], catalog: Dict[str, Any], out_dir: Path) -> Path:
    from drive_asset_bank import resolve_asset_to_local, register_new_background
    from single_shot_tts import _probe_duration
    from beat_analyzer import pick_and_lock_episode_bgm

    casting_mode = os.environ.get("CASTING_MODE", "USE_EXISTING_ONLY").strip().upper()
    script = normalize_shadian_cast_and_scenes(script, catalog, casting_mode=casting_mode)

    out_dir.mkdir(parents=True, exist_ok=True)
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    scenes = script.get("scenes") or []
    texts: List[str] = []
    inline_sfx_by_scene: List[List[Dict[str, Any]]] = []
    try:
        import audio_mastering as _am_sfx
    except Exception:
        _am_sfx = None

    for sc in scenes:
        raw_narr = str(sc.get("narration") or "")
        if _am_sfx is not None:
            stripped_narr, inl_ev = _am_sfx.extract_inline_sfx_tags(raw_narr)
        else:
            stripped_narr, inl_ev = raw_narr, []
        clean_t = normalize_thai_subtitle_spacing(stripped_narr)
        sc["narration"] = clean_t
        texts.append(clean_t)
        inline_sfx_by_scene.append(inl_ev)

    # Per-scene multi-voice synthesis (strict speaker separation, pure-Thai TTS + Audio QC hard block)
    turn_gap_sec = 0.18
    timings: List[Dict[str, Any]] = []
    audio_paths: List[Path] = []
    sfx_events: List[Tuple[float, str]] = [(0.08, "whoosh_in")]
    t_cur = 0.0
    voices_summary: Dict[str, str] = {}
    qc_failures: List[str] = []
    for i, (sc, txt) in enumerate(zip(scenes, texts), start=1):
        fname = f"s{i:02d}.mp3"
        ap = audio_dir / fname
        spk_key, spk_prof = resolve_shadian_speaker_voice(
            str(sc.get("speaker") or ""),
            scene_actors=sc.get("actors") or [],
        )
        _v_name = str(spk_prof.get("voice") or spk_prof.get("gemini_voice") or "Puck")
        ok_tts, eng_lbl = _synthesize_scene_voice_mp3(txt, ap, speaker=spk_key)
        voices_summary[spk_key] = _v_name
        has_audio = ok_tts and ap.exists() and ap.stat().st_size > 500
        if not has_audio:
            qc_failures.append(f"scene#{i}({spk_key}): {eng_lbl}")
            continue
        dur = _probe_duration(ap)
        sc_start = round(t_cur, 3)
        sc_speech_end = round(t_cur + dur, 3)
        shot_sfx = str(sc.get("sfx") or "").strip().lower()
        if shot_sfx and shot_sfx != "none":
            sfx_events.append((sc_start + 0.08, shot_sfx))
        for inl in inline_sfx_by_scene[i - 1]:
            cue_id = str(inl.get("sfx") or "").strip().lower()
            if cue_id and cue_id != "none":
                sfx_events.append((sc_start + dur * float(inl.get("position_ratio", 0.0)), cue_id))
        timings.append(
            {
                "id": i,
                "speaker": spk_key,
                "speaker_label": spk_prof["label"],
                "voice_name": _v_name,
                "tts_engine": eng_lbl,
                "narration": txt,
                "start": sc_start,
                "speech_end": sc_speech_end,
                "end": sc_speech_end,
                "dur": round(dur, 3),
                "audio": f"audio/{fname}",
            }
        )
        audio_paths.append(ap)
        t_cur += dur + (turn_gap_sec if i < len(scenes) else 0.0)

    if qc_failures:
        raise RuntimeError(
            "❌ [Mode 07 Audio QC BLOCK] เสียงไม่ผ่านเกณฑ์ความปลอดภัย (ป้องกัน prompt-leak/เสียงพังหลุดเข้า Telegram): "
            + "; ".join(qc_failures)
        )

    # Zero-black-frame transition lock: abut consecutive visual scene boundaries seamlessly
    # so `timings[i]["end"] == timings[i + 1]["start"]` (ZERO gap / opacity-0 flash between scenes)
    for t_idx in range(len(timings) - 1):
        next_start = float(timings[t_idx + 1]["start"])
        timings[t_idx]["end"] = round(next_start, 3)
        timings[t_idx]["dur"] = round(max(0.05, next_start - float(timings[t_idx]["start"])), 3)

    master_mp3_p = audio_dir / "episode_voice_master.mp3"
    _concat_scene_mp3s_with_gaps(
        audio_paths,
        master_mp3_p,
        gap_sec=turn_gap_sec,
        tail_pad_sec=FINAL_TAIL_PAD_SEC if timings else 0.0,
    )
    master_dur = _probe_duration(master_mp3_p) if master_mp3_p.is_file() else 0.0
    speech_end_dur = round(t_cur, 3)
    padded_target = round(t_cur + (FINAL_TAIL_PAD_SEC if timings else 0.0), 3)
    total_dur = round(max(padded_target, master_dur), 3) if master_dur > 0.5 else padded_target
    if timings and total_dur > timings[-1]["start"] + 0.1:
        timings[-1]["speech_end"] = round(max(timings[-1]["speech_end"], speech_end_dur), 3)
        timings[-1]["end"] = round(total_dur, 3)
        timings[-1]["dur"] = round(max(0.05, total_dur - timings[-1]["start"]), 3)

    rendered_scenes_html = []
    scene_bg_paths: List[str] = []
    missing_assets_found: List[Dict[str, Any]] = []

    def _resolve_scene_bg(sc_item: Dict[str, Any], idx_num: int) -> Optional[Path]:
        bg_q = str(sc_item.get("bg") or "NEW").strip()
        save_q = str(sc_item.get("bg_save_name") or "").strip()
        hit_p = resolve_asset_to_local(bg_q, catalog, category="backgrounds")
        if hit_p is None and save_q:
            hit_p = resolve_asset_to_local(save_q, catalog, category="backgrounds")
        return hit_p

    pre_resolved_bgs: List[Optional[Path]] = [
        _resolve_scene_bg(sc, idx) for idx, sc in enumerate(scenes, start=1)
    ]
    _needs_new_bg = any(p is None for p in pre_resolved_bgs)
    if _needs_new_bg:
        import visual_bank as _vb

        _vb.preflight_image_quota_check(mode="07", aspect_ratio="9:16", raise_on_block=True)
    for idx, (sc, tm) in enumerate(zip(scenes, timings), start=1):
        bg_path = pre_resolved_bgs[idx - 1]
        if bg_path is None:
            bg_path = _resolve_scene_bg(sc, idx)
        if bg_path is None:
            tmp_bg = out_dir / f"bg_gen_{idx:02d}.jpg"
            bg_prompt_str = str(sc.get("bg_prompt") or "cozy anime room")
            save_nm = str(sc.get("bg_save_name") or f"bg_scene_{idx:02d}.jpg")
            if _generate_empty_bg_with_flux(bg_prompt_str, tmp_bg):
                bg_path = register_new_background(tmp_bg, save_nm, repo_root=REPO_ROOT, catalog_path=CATALOG_PATH)
            else:
                # Fallback: try matching visual bank backgrounds by prompt keywords before flagging missing
                bg_path = resolve_asset_to_local(bg_prompt_str, catalog, category="backgrounds")
                if bg_path is None:
                    bg_target_rel = f"assets/asset_bank/backgrounds/{save_nm}"
                    if not (REPO_ROOT / bg_target_rel).is_file():
                        missing_assets_found.append(
                            {
                                "mode": "07",
                                "asset_type": "bg",
                                "name": Path(save_nm).stem,
                                "target_path": bg_target_rel,
                                "style_prompt": f"2D anime vertical 9:16 empty background scene, {bg_prompt_str}, no people, no text, no watermark, no letters",
                            }
                        )

        scene_bg_paths.append(str(bg_path) if bg_path is not None else "")
        bg_uri = _img_to_data_uri(bg_path)
        bg_style = f"background-image:url('{bg_uri}');" if bg_uri else "background:linear-gradient(180deg,#1e293b,#0f172a);"

        active_spk = str(tm.get("speaker") or "narrator")
        spk_badge_lbl = str(tm.get("speaker_label") or "")
        scene_narr = str(tm.get("narration") or sc.get("narration") or "")
        scene_monk_speech = _scene_has_monk_speech(scene_narr)

        mid_html, fg_html = [], []
        speaker_side = "left"
        for ac in sc.get("actors") or []:
            if not isinstance(ac, dict):
                continue
            a_name = str(ac.get("name") or "").strip().lower()
            a_pose = str(ac.get("pose") or "idle").strip().lower()
            slot = str(ac.get("slot") or "center_mid").strip().lower()
            motion = str(ac.get("motion") or "pop").strip().lower()

            # Active speaker uses talk/emotion sprite when available; listener dims cleanly
            is_active = (active_spk == a_name)
            if is_active:
                speaker_side = "right" if "right" in slot else ("left" if "left" in slot else "center")
            pose_try = a_pose
            use_monk_robe = (a_name in ("monk", "m06_monk")) or (a_name == "dharma" and scene_monk_speech)
            ap_img = _resolve_shadian_actor_sprite(a_name, pose_try, catalog, monk_speech=use_monk_robe)
            if not ap_img and is_active:
                ap_img = _resolve_shadian_actor_sprite(a_name, "talk", catalog, monk_speech=use_monk_robe)
            if not ap_img:
                ap_img = _resolve_shadian_actor_sprite(a_name, "idle", catalog, monk_speech=use_monk_robe)
            a_uri = _img_to_data_uri(ap_img)
            if not a_uri:
                if a_name:
                    sprite_target_rel = (
                        f"assets/sprites/m07/{a_name}_{a_pose}.png"
                        if a_pose != "idle"
                        else f"assets/sprites/m07/{a_name}.png"
                    )
                    if not (REPO_ROOT / sprite_target_rel).is_file():
                        missing_assets_found.append(
                            {
                                "mode": "07",
                                "asset_type": "sprite",
                                "name": f"{a_name}_{a_pose}",
                                "target_path": sprite_target_rel,
                                "style_prompt": f"2D anime Thai character sprite '{a_name}' pose '{a_pose}', clean transparent PNG cutout, dark ink outline, no white sticker border",
                            }
                        )
                continue

            focus_cls = "is-speaking" if is_active else ("is-listening" if active_spk != "narrator" else "is-neutral")
            tag = (
                f'<img class="actor-sprite slot-{slot} motion-{motion} {focus_cls}" '
                f'data-actor="{a_name}" data-pose="{a_pose}" src="{a_uri}" />'
            )
            if "fg" in slot or "closeup" in slot:
                fg_html.append(tag)
            else:
                mid_html.append(tag)

        fg_prop_html = ""
        fg_prop_name = str(sc.get("fg_prop") or "").strip()
        if fg_prop_name and fg_prop_name.lower() not in ("null", "none") and _prop_matches_dialogue(fg_prop_name, scene_narr):
            p_path = resolve_asset_to_local(fg_prop_name, catalog, category="props")
            p_uri = _img_to_data_uri(p_path)
            if p_uri:
                fg_prop_html = f'<img class="fg-prop" src="{p_uri}" />'

        safe_spk_lbl = spk_badge_lbl.replace('"', "&quot;") if active_spk != "narrator" else ""
        init_cls = " active" if idx == 1 else ""
        rendered_scenes_html.append(
            f'<section class="shadian-scene{init_cls}" id="scene-{idx}" data-speaker="{active_spk}" data-speaker-side="{speaker_side}" data-speaker-label="{safe_spk_lbl}" data-start="{tm["start"]}" data-end="{tm["end"]}">\n'
            f'  <div class="camera-world">\n'
            f'    <div class="bg-layer" style="{bg_style}"></div>\n'
            f'    <div class="scene-scrim"></div>\n'
            f'    <div class="mid-actors">{"".join(mid_html)}</div>\n'
            f'    <div class="stage-fg-bar"></div>\n'
            f'    {fg_prop_html}\n'
            f'    <div class="fg-actors">{"".join(fg_html)}</div>\n'
            f'  </div>\n'
            f'</section>'
        )

    if missing_assets_found:
        try:
            import missing_assets_queue as _maq

            _maq.record_and_notify_missing_assets(missing_assets_found, mode="07")
        except Exception:
            pass

    show_subs = os.environ.get("SHOW_SUBTITLES", "true").strip().lower() not in ("false", "0", "no", "off")
    subtitle_cues = build_plain_subtitle_cues(timings, max_chars=48) if show_subs else []
    subtitle_cues_json = json.dumps(subtitle_cues, ensure_ascii=False).replace("</", "<\\/")
    subtitle_dock_html = (
        '<div id="subtitle-dock" class="subtitle-dock">'
        '<div id="active-speaker-pill" class="speaker-pill"></div>'
        '<div id="plain-subtitle-bar" class="plain-subtitle-bar"></div>'
        '</div>'
        if show_subs
        else ""
    )

    title_txt = str(script.get("title") or "Shadian 2D Story")
    hanging_card_html = (
        f'<div id="hanging-title-card" class="hanging-title-card">'
        f'<div class="hanging-string"></div>'
        f'<div class="hanging-badge">SHADIAN 2.5D</div>'
        f'<div class="hanging-title">{title_txt}</div>'
        f'</div>'
    )
    html_str = f"""<!doctype html>
<html lang="th">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=1080,height=1920,initial-scale=1" />
<title>{title_txt}</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/gsap/3.12.5/gsap.min.js"></script>
<style>
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  html, body {{ width:1080px; height:1920px; overflow:hidden; background:#090d16; font-family:'Kanit','Loma',sans-serif; }}
  .shadian-scene {{ position:fixed; inset:0; width:1080px; height:1920px; opacity:0; visibility:hidden; z-index:1; }}
  .shadian-scene.active {{ opacity:1; visibility:visible; z-index:5; }}
  .camera-world {{ position:absolute; inset:0; transform-origin:center center; will-change:transform; }}
  .bg-layer {{ position:absolute; inset:-48px; background-size:cover; background-position:center; z-index:10; }}
  .scene-scrim {{ position:absolute; inset:0; z-index:14; pointer-events:none; background:linear-gradient(to top, rgba(8,12,22,0.90) 0%, rgba(8,12,22,0.42) 22%, rgba(8,12,22,0.0) 44%); }}
  .mid-actors {{ position:absolute; inset:0; z-index:20; pointer-events:none; }}
  /* Universal 9:16 Safe-Zone (1080x1920 native): bottom>=380px, right>=155px, top>=210px, right cast>=12.5% */
  .stage-fg-bar {{
    position:absolute; left:0; right:0; bottom:534px; height:18px; z-index:26; pointer-events:none;
    background:linear-gradient(180deg, rgba(217,175,112,0.92) 0%, rgba(118,78,38,0.96) 55%, rgba(44,28,16,0.98) 100%);
    border-top:2px solid rgba(255,238,200,0.68);
    box-shadow:0 -8px 20px rgba(8,12,22,0.42), 0 6px 14px rgba(0,0,0,0.52);
  }}
  /* Compact floating prop badge strictly ABOVE character heads (top:270px = 14.1%, max-width:220px) — clears top & right safe zones */
  .fg-prop {{ position:absolute; left:45%; top:270px; bottom:auto; transform:translateX(-50%) scale(0.95); max-width:220px; max-height:180px; width:auto; height:auto; padding:12px; border-radius:22px; background:rgba(15,23,42,0.72); border:1.5px solid rgba(250,204,21,0.48); object-fit:contain; z-index:28; filter:drop-shadow(0 10px 20px rgba(0,0,0,0.42)); }}
  .fg-actors {{ position:absolute; inset:0; z-index:35; pointer-events:none; }}
  /* Characters anchored directly above lifted subtitle box (bottom:544px > 385px) so subtitles NEVER overlap bodies */
  .actor-sprite {{ position:absolute; bottom:544px; object-fit:contain; object-position:bottom center; transform-origin:bottom center; will-change:transform; opacity:1; transition:filter 0.2s ease; }}
  .actor-sprite.is-speaking {{ z-index:32; opacity:1; filter:brightness(1.0) saturate(1.03) drop-shadow(0 10px 16px rgba(0,0,0,0.28)); }}
  .actor-sprite.is-listening {{ z-index:18; opacity:1; filter:brightness(0.72) saturate(0.85) drop-shadow(0 8px 14px rgba(0,0,0,0.28)); }}
  .actor-sprite.is-neutral {{ z-index:24; opacity:1; filter:drop-shadow(0 10px 16px rgba(0,0,0,0.28)); }}
  .slot-center_mid {{ left:45%; transform:translateX(-50%); height:35%; max-width:66%; }}
  .slot-left_mid {{ left:4%; height:33%; max-width:40%; }}
  .slot-right_mid {{ right:12.5%; height:33%; max-width:40%; }}
  .slot-left_fg {{ left:4%; bottom:544px; height:35%; max-width:41%; }}
  .slot-right_fg {{ right:12.5%; bottom:544px; height:35%; max-width:41%; }}
  .slot-closeup_center {{ left:45%; bottom:544px; transform:translateX(-50%); height:38%; max-width:68%; }}
  .hanging-title-card {{
    position:fixed; top:220px; left:48px; right:155px; z-index:68;
    width:auto; padding:20px 24px; border-radius:20px;
    background:rgba(255, 250, 240, 0.94); border:2px solid rgba(217, 169, 86, 0.85);
    box-shadow:0 16px 36px rgba(8, 12, 22, 0.45); text-align:center; pointer-events:none;
    transform-origin:top center;
  }}
  .hanging-string {{ position:absolute; top:-220px; left:50%; width:3px; height:220px; background:rgba(217,169,86,0.85); transform:translateX(-50%); }}
  .hanging-badge {{ display:inline-block; padding:4px 16px; border-radius:999px; background:#0f172a; color:#fde047; font-size:20px; font-weight:700; letter-spacing:1.5px; margin-bottom:10px; }}
  .hanging-title {{ color:#1e293b; font-size:34px; font-weight:700; line-height:1.3; }}
  /* Universal 9:16 Safe-Zone subtitle dock (bottom:380px, left:48px, right:155px — clears TikTok bottom 20% & right buttons) */
  .subtitle-dock {{
    position:fixed; left:48px; right:155px; bottom:380px;
    width:auto; z-index:60; pointer-events:none;
    display:flex; flex-direction:column; align-items:flex-start;
  }}
  /* Speaker name pill docked strictly to the subtitle box edge matching the speaking character's side */
  .speaker-pill {{
    position:relative; z-index:65; align-self:flex-start;
    margin-left:14px; margin-bottom:-8px;
    padding:4px 20px; border-radius:12px 12px 12px 4px;
    background:rgba(15,23,42,0.95); color:#fde047;
    border:2px solid rgba(250,204,21,0.82);
    font-size:22px; font-weight:700; letter-spacing:0.4px;
    box-shadow:0 6px 16px rgba(0,0,0,0.48);
    display:none;
  }}
  .speaker-pill.side-right {{
    align-self:flex-end; margin-left:0; margin-right:14px;
    border-radius:12px 12px 4px 12px;
  }}
  .speaker-pill.visible {{ display:inline-flex; align-items:center; }}
  .plain-subtitle-bar {{
    width:100%; z-index:60; pointer-events:none;
    background:rgba(12, 16, 28, 0.88);
    border:1.5px solid rgba(255, 255, 255, 0.16);
    border-radius:18px; padding:12px 22px 11px;
    box-shadow:0 8px 24px rgba(0,0,0,0.48);
    color:#ffffff; font-size:32px; font-weight:700; line-height:1.34;
    text-align:center; text-shadow:0 2px 6px rgba(0,0,0,0.65);
    text-wrap:balance; word-break:keep-all; overflow-wrap:break-word;
    display:none;
  }}
  .plain-subtitle-bar.visible {{ display:block; }}
</style>
</head>
<body>
  <div id="ep_stage" data-composition-id="ep_stage" data-expect-characters="true" data-start="0" data-duration="{total_dur}" style="position:fixed;inset:0;width:1080px;height:1920px;overflow:hidden;">{"".join(rendered_scenes_html)}{hanging_card_html}{subtitle_dock_html}</div>
  <script>
    (function () {{
      var scenes = Array.from(document.querySelectorAll(".shadian-scene"));
      var subtitleCues = {subtitle_cues_json};
      var subBar = document.getElementById("plain-subtitle-bar");
      var spkPill = document.getElementById("active-speaker-pill");
      var hangCard = document.getElementById("hanging-title-card");
      var totalDur = {total_dur};
      function resolveActiveSceneIndex(t) {{
        if (!scenes.length) return -1;
        var chosen = 0;
        for (var i = 0; i < scenes.length; i++) {{
          var s = Number(scenes[i].dataset.start || 0);
          var e = Number(scenes[i].dataset.end || 0);
          if (t >= s && t < e) {{
            return i;
          }}
          if (t >= s) {{
            chosen = i;
          }}
        }}
        return chosen;
      }}
      function syncScene(t) {{
        window.__HF_TIME__ = t;
        var activeIdx = resolveActiveSceneIndex(t);
        var activeScene = activeIdx >= 0 ? scenes[activeIdx] : null;
        for (var i = 0; i < scenes.length; i++) {{
          var sc = scenes[i];
          var s = Number(sc.dataset.start || 0);
          var e = Number(sc.dataset.end || 0);
          var on = (i === activeIdx);
          sc.classList.toggle("active", on);
          if (on) {{
            var localT = Math.max(0, t - s);
            var dur = Math.max(0.5, e - s);
            var p = Math.min(1, localT / dur);
            var world = sc.querySelector(".camera-world");
            if (world) {{
              // Subtle, organic camera drift (no chaotic screen shake)
              var camScale = 1.0 + 0.025 * p;
              var camX = Math.sin(t * 0.65) * 5.0;
              var camY = Math.cos(t * 0.48) * 3.5;
              world.style.transform = "translate3d(" + camX.toFixed(2) + "px," + camY.toFixed(2) + "px,0) scale(" + camScale.toFixed(4) + ")";
            }}
            var spkSprites = sc.querySelectorAll(".actor-sprite.is-speaking");
            for (var k = 0; k < spkSprites.length; k++) {{
              // Ultra-slow 5.0s GPU-composited sine breathing ONLY (scaleY 1.000 -> 1.006), zero vertical jitter
              var breathY = 1.0 + 0.003 * (1 - Math.cos(localT * Math.PI / 2.5));
              var isCenter = spkSprites[k].className.indexOf("center") !== -1;
              spkSprites[k].style.transform = (isCenter ? "translateX(-50%) " : "") + "scaleX(1.03) scaleY(" + (1.03 * breathY).toFixed(4) + ")";
            }}
            var lstSprites = sc.querySelectorAll(".actor-sprite.is-listening");
            for (var m = 0; m < lstSprites.length; m++) {{
              // Listening character stays completely still (0px movement)
              var isCenterL = lstSprites[m].className.indexOf("center") !== -1;
              lstSprites[m].style.transform = (isCenterL ? "translateX(-50%) " : "") + "scale(0.985)";
            }}
            var propEl = sc.querySelector(".fg-prop");
            if (propEl) {{
              var popP = Math.min(1, localT / 0.28);
              var popScale = 0.88 + 0.12 * (1 - Math.pow(1 - popP, 3));
              propEl.style.transform = "translateX(-50%) scale(" + popScale.toFixed(3) + ")";
            }}
          }}
        }}
        if (hangCard) {{
          if (t <= 2.9) {{
            var fadeIn = Math.min(1, t / 0.25);
            var fadeOut = t > 2.4 ? Math.max(0, 1 - (t - 2.4) / 0.5) : 1;
            var sway = Math.sin(t * 3.4) * (3.2 * Math.exp(-t * 0.6));
            hangCard.style.opacity = (fadeIn * fadeOut).toFixed(3);
            hangCard.style.transform = "rotate(" + sway.toFixed(2) + "deg)";
            hangCard.style.visibility = "visible";
          }} else {{
            hangCard.style.opacity = "0";
            hangCard.style.visibility = "hidden";
          }}
        }}
        var activeSub = "";
        if (subBar) {{
          for (var sIdx = 0; sIdx < subtitleCues.length; sIdx++) {{
            var cue = subtitleCues[sIdx];
            var isLastCue = (sIdx === subtitleCues.length - 1);
            if ((t >= cue.start && t < cue.end) || (isLastCue && t >= cue.start && t <= Math.max(cue.end, totalDur) + 0.05)) {{
              activeSub = cue.text || "";
              break;
            }}
          }}
          if (activeSub) {{
            if (subBar.textContent !== activeSub) subBar.textContent = activeSub;
            subBar.classList.add("visible");
          }} else {{
            if (subBar.textContent !== "") subBar.textContent = "";
            subBar.classList.remove("visible");
          }}
        }}
        if (spkPill) {{
          var spkKey = activeScene ? String(activeScene.dataset.speaker || "narrator") : "narrator";
          var spkSide = activeScene ? String(activeScene.dataset.speakerSide || "left") : "left";
          var spkLbl = activeScene ? String(activeScene.dataset.speakerLabel || "") : "";
          if (activeSub && spkLbl && spkKey !== "narrator") {{
            if (spkPill.textContent !== spkLbl) spkPill.textContent = spkLbl;
            spkPill.dataset.speaker = spkKey;
            spkPill.dataset.speakerSide = spkSide;
            spkPill.classList.toggle("side-right", spkSide === "right");
            spkPill.classList.add("visible");
          }} else {{
            spkPill.textContent = "";
            spkPill.classList.remove("visible");
            spkPill.classList.remove("side-right");
          }}
        }}
      }}
      window.__timelines = window.__timelines || {{}};
      var _state = {{ t: 0 }};
      if (window.gsap) {{
        var _tl = window.gsap.timeline({{ paused: true }});
        _tl.to(_state, {{
          t: totalDur,
          duration: totalDur,
          ease: "none",
          onUpdate: function () {{ syncScene(_state.t); }}
        }}, 0);
        window.__timelines["ep_stage"] = _tl;
      }} else {{
        var _curT = 0;
        window.__timelines["ep_stage"] = {{
          pause: function (v) {{ if (typeof v === "number") {{ _curT = v; syncScene(_curT); }} return this; }},
          play: function () {{ return this; }},
          duration: function () {{ return totalDur; }},
          totalDuration: function () {{ return totalDur; }},
          time: function (v) {{ if (typeof v === "number") {{ _curT = v; syncScene(_curT); return this; }} return _curT; }},
          totalTime: function (v) {{ if (typeof v === "number") {{ _curT = v; syncScene(_curT); return this; }} return _curT; }},
          seek: function (v) {{ _curT = Number(v) || 0; syncScene(_curT); return this; }},
          progress: function (p) {{ if (typeof p === "number") {{ _curT = p * totalDur; syncScene(_curT); return this; }} return totalDur > 0 ? (_curT / totalDur) : 0; }}
        }};
      }}
      window.__renderAt = syncScene;
      syncScene(0);
    }})();
  </script>
</body>
</html>
"""
    html_path = out_dir / "index.html"
    html_path.write_text(html_str, encoding="utf-8")

    # Keep visual FX clean (NO comic lightning / speedline / danmaku / karaoke sweep) while locking local BGM
    os.environ["COMIC_ACTION_FX"] = "false"
    os.environ["ENABLE_V92_MOTION_FX"] = "false"
    try:
        pick_and_lock_episode_bgm(out_dir, category="comedy", html_path=html_path, fx_mode="clean")
    except Exception as _be:
        print(f"⚠️ [Shadian BGM] skip: {str(_be)[:80]}", flush=True)

    master_wav_path = _build_master_audio_wav(out_dir, audio_dir, total_dur, bgm_vol=0.14)
    if sfx_events and master_wav_path and Path(master_wav_path).is_file():
        try:
            import audio_mastering as _am_sfx

            _am_sfx.mix_sfx_events_into_wav(master_wav_path, sfx_events, sfx_gain_db=-7.5)
        except Exception as _se:
            print(f"⚠️ [Shadian SFX overlay] skip: {str(_se)[:80]}", flush=True)
    ep_code = str(script.get("episode_id") or "SHADIAN_EP").strip()
    fps_val = int(os.environ.get("FPS", "24") or "24")
    safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", ep_code).strip("_.") or "episode"
    script_json_path = out_dir / f"{safe_ep}_script.json"
    try:
        script_json_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

    bgm_rel = ""
    chosen_bgm_f = out_dir / "chosen_bgm.txt"
    if chosen_bgm_f.is_file():
        try:
            bgm_rel = chosen_bgm_f.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            bgm_rel = ""

    srt_path_str = ""
    cache_segs: List[Dict[str, Any]] = []
    try:
        import segment_cache as _sc
        import thai_tts_normalizer as _norm

        safe_ep = _sc.safe_episode_slug(ep_code)
        for idx, (sc, txt, tm, ap) in enumerate(zip(scenes, texts, timings, audio_paths), start=1):
            try:
                tts_t = _norm.normalize_for_tts(txt, mode="ANIME")
            except Exception:
                tts_t = txt
            bg_p = scene_bg_paths[idx - 1] if (idx - 1) < len(scene_bg_paths) else ""
            cache_segs.append(
                {
                    "line_id": idx,
                    "speaker": str(tm.get("speaker") or "narrator"),
                    "voice_name": str(tm.get("voice_name") or "Puck"),
                    "text_display": str(txt).strip(),
                    "text_tts": str(tts_t).strip(),
                    "audio_path": str(ap) if ap.is_file() else "",
                    "scene_image_path": bg_p,
                    "image_prompt": str(sc.get("bg_prompt") or ""),
                    "start_sec": float(tm["start"]),
                    "end_sec": max(float(tm["start"]) + 0.05, float(tm.get("speech_end") or tm["end"])),
                }
            )
        srt_file = out_dir / f"{safe_ep}.srt"
        _sc.write_srt_from_manifest({"segments": cache_segs}, srt_file)
        srt_path_str = str(srt_file.resolve())
        _sc.save_segment_cache(
            REPO_ROOT / "_segment_cache",
            mode="07",
            episode_id=ep_code,
            segments=cache_segs,
            bgm_path=bgm_rel,
            title=title_txt,
            aspect_ratio="9:16",
            width=1080,
            height=1920,
            fps=fps_val,
            voice_name="Puck",
            voice_gender="MULTI",
        )
    except Exception as _sc_ex:
        print(f"⚠️ [SegmentCache] Mode 07 บันทึกแคชข้าม (ไม่กระทบเรนเดอร์): {str(_sc_ex)[:120]}", flush=True)

    meta_obj = {
        "episode_id": ep_code,
        "episode_code": ep_code,
        "mode_code": "07",
        "story_mode": "SHADIAN_ASSET_DIRECTOR",
        "expect_characters": True,
        "aspect_ratio": "9:16",
        "title": title_txt,
        "duration": total_dur,
        "total_duration": total_dur,
        "fps": fps_val,
        "voices_cast": voices_summary,
        "audio_wav": str(master_wav_path.resolve()),
        "final_mp4": str((REPO_ROOT / "dharma_hf_out.mp4").resolve()),
        "srt_path": srt_path_str,
        "script_path": str(script_json_path.resolve()) if script_json_path.is_file() else "",
        "bgm_path": bgm_rel,
        "width": 1080,
        "height": 1920,
        "audio_master": "audio/episode_voice_master.mp3" if (audio_dir / "episode_voice_master.mp3").exists() else "",
        "scene_images": [
            str(Path(s["scene_image_path"]).resolve())
            for s in cache_segs
            if s.get("scene_image_path") and Path(s["scene_image_path"]).is_file()
        ],
        "timings": timings,
        "scenes": timings,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    gh_env = os.environ.get("GITHUB_ENV", "").strip()
    if gh_env:
        try:
            with open(gh_env, "a", encoding="utf-8") as _ef:
                _ef.write(f"SAFE_EP={safe_ep}\n")
        except OSError:
            pass

    _log_shadian_to_sheet(script)
    print(f"🎬✨ [Shadian Asset Director] ประกอบ _hf_project/index.html สำเร็จ ({len(scenes)} ซีน, {len(voices_summary)} เสียง, {total_dur:.1f}s)!", flush=True)
    return html_path


def main() -> None:
    from drive_asset_bank import build_asset_catalog

    casting_mode = os.environ.get("CASTING_MODE", "SCRIPT_FIRST_CASTING").strip().upper()
    exec_stage = os.environ.get("EXECUTION_STAGE", "FULL_VIDEO").strip().upper()
    custom_prompt = os.environ.get("CUSTOM_PROMPT", "").strip()
    try:
        from channel_profile_loader import active_profile, apply_profile_to_topic
        _prof = active_profile()
    except Exception:
        _prof = {}
    if _prof:  # CHANNEL_PROFILE set: topic guidance + default casting (unset -> unchanged)
        custom_prompt = apply_profile_to_topic(_prof, custom_prompt)
        if not os.environ.get("CASTING_MODE", "").strip() and _prof.get("casting_mode"):
            casting_mode = str(_prof["casting_mode"]).strip().upper()
        if _prof.get("use_github_characters"):
            os.environ.setdefault("USE_GITHUB_CHARACTERS", "true")
    force_new_script = os.environ.get("FORCE_NEW_SCRIPT", "false").strip().lower() in ("true", "1", "yes")

    print(f"🚀 [V9.3-D Shadian Asset Director] เริ่มทำงาน | casting_mode={casting_mode} | stage={exec_stage}", flush=True)
    catalog = build_asset_catalog(repo_root=REPO_ROOT, out_path=CATALOG_PATH)

    script: Optional[Dict[str, Any]] = None
    if SAVED_SCRIPT_PATH.exists() and not force_new_script and not custom_prompt:
        try:
            script = json.loads(SAVED_SCRIPT_PATH.read_text(encoding="utf-8"))
            print(f"📄 [Resume Draft] หยิบบทที่คิดค้างไว้มาเช็กความพร้อมตัวละคร: {SAVED_SCRIPT_PATH.relative_to(REPO_ROOT)}", flush=True)
        except Exception:
            script = None

    if script is None:
        prompt_text = build_director_prompt(catalog, casting_mode=casting_mode, custom_prompt=custom_prompt)
        script = _call_gemini_storyboard(prompt_text)
        SAVED_SCRIPT_PATH.parent.mkdir(parents=True, exist_ok=True)
        SAVED_SCRIPT_PATH.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
        _disp_p = SAVED_SCRIPT_PATH.relative_to(REPO_ROOT) if SAVED_SCRIPT_PATH.is_relative_to(REPO_ROOT) else SAVED_SCRIPT_PATH
        print(f"💾 บันทึกบทสตอรีบอร์ดไว้ที่ {_disp_p}", flush=True)

    if casting_mode == "SCRIPT_FIRST_CASTING":
        missing_items, summary_lines = audit_missing_assets(script, catalog)
        if missing_items or exec_stage == "SCRIPT_ONLY_REVIEW":
            print("\n━━━━━━━━━━ 🛑 AUTO-CASTING GATE: หยุดรอปั้นตัวละครที่ขาด (Script-First) ━━━━━━━━━━", flush=True)
            for ln in summary_lines:
                print("  " + ln, flush=True)
            if missing_items:
                push_missing_to_gas_queue(missing_items)
            meta_p = HF_PROJECT_DIR / "meta.json"
            if meta_p.exists():
                meta_p.unlink()
            print("💡 เปิด Gemini + Tampermonkey V2.3 กด '🔄 โหลด' แล้ว '▶ รันคิวอัตโนมัติ' ปั้นตัวละครที่ขาด -> ไดคัตเสร็จแล้วกดรัน Workflow ซ้ำเพื่อเรนเดอร์ทันที!", flush=True)
            return

    if exec_stage == "SCRIPT_ONLY_REVIEW":
        meta_p = HF_PROJECT_DIR / "meta.json"
        if meta_p.exists():
            meta_p.unlink()
        print("📝 [Mode 07 SCRIPT_ONLY_REVIEW] บันทึกบทสตอรีบอร์ดเรียบร้อยแล้ว หยุดก่อนเรนเดอร์ตามสั่ง", flush=True)
        return

    build_shadian_html_and_meta(script, catalog, HF_PROJECT_DIR)
    if SAVED_SCRIPT_PATH.exists():
        try:
            SAVED_SCRIPT_PATH.unlink()
        except Exception:
            pass


if __name__ == "__main__":
    main()
