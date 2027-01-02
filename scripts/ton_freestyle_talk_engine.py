# -*- coding: utf-8 -*-
# Anime-Studio-Factory V12.2 — TON_FREESTYLE_TALK (Anti-AI-Slop + Direct Script Mode + Grounded Bust-Up Dialogue)
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import html as html_lib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import requests
from PIL import Image

if "__file__" in globals():
    REPO_ROOT = Path(__file__).resolve().parent.parent
elif Path("/content/Anime-Studio-Factory").exists():
    REPO_ROOT = Path("/content/Anime-Studio-Factory").resolve()
else:
    REPO_ROOT = Path.cwd().resolve()

SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import dharma_hybrid_engine as core

HF_PROJECT_DIR = REPO_ROOT / "_hf_project"
HF_W, HF_H, HF_FPS = 1080, 1920, 24

COZY_CLEAN_BG_STYLE = (
    "clean minimalist 2D lo-fi anime scenery illustration, soft warm pastel morning sunlight, gentle shallow depth of field bokeh, "
    "peaceful modern minimalist university walkway or cozy sunlit wooden desk interior, uncluttered wide composition, vertical 9:16, no text, no watermark, no letters"
)

PRONUNCIATION_MAP = {
    "DEE": "ดี-อี-อี",
    "dee": "ดี-อี-อี",
    "CRRU": "ซี-อาร์-อาร์-ยู",
    "MS CRRU": "เอ็ม-เอส ซี-อาร์-อาร์-ยู",
    "บธ.บ.": "บอ-ทอ-บอ",
    "มรภ.": "มอ-รอ-พอ",
    "Startup": "สตาร์ทอัพ",
    "startup": "สตาร์ทอัพ",
    "E-Commerce": "อี-คอมเมิร์ซ",
    "E-commerce": "อี-คอมเมิร์ซ",
    "Content Creator": "คอนเทนต์ ครีเอเตอร์",
    "Learning by Doing": "เลิร์นนิง บาย ดูอิง",
    "Career Paths": "คาเรียร์ พาธส์",
    "Facebook": "เฟซบุ๊ก",
    "AI": "เอ-ไอ",
    "www.ms.crru.ac.th": "เว็บไซต์คณะวิทยาการจัดการ",
}

_CF_DEAD_LOCK = threading.Lock()
_CF_DEAD_INDICES: set = set()


def normalize_freestyle_tts(text: str) -> str:
    s = str(text or "").strip()
    for k, v in PRONUNCIATION_MAP.items():
        if re.fullmatch(r"[A-Za-z0-9.\- ]+", k):
            s = re.sub(r"(?<![A-Za-z0-9])" + re.escape(k) + r"(?![A-Za-z0-9])", v, s)
        else:
            s = s.replace(k, v)
    try:
        from thai_tts_normalizer import normalize_for_tts

        s = normalize_for_tts(s, mode="DHARMA")
    except Exception:
        pass
    return re.sub(r"\s+", " ", s).strip()


def _get_gemini_keys() -> List[str]:
    from gemini_client import get_free_gemini_keys

    return get_free_gemini_keys(shuffle=True)


def _parse_json_obj(raw: str) -> Dict[str, Any]:
    from gemini_client import parse_json_object

    return parse_json_object(raw, "JSON สคริปต์ TON_FREESTYLE_TALK")


def _load_ton_friend_b64() -> Dict[str, str]:
    use_gh = os.environ.get("USE_GITHUB_CHARACTERS", "false").strip().lower() in ("true", "1", "yes", "on")
    cdir = REPO_ROOT / "assets" / "characters_github" / "active_rig" if (use_gh and (REPO_ROOT / "assets/characters_github/active_rig/ton.png").exists()) else (REPO_ROOT / "assets" / "sprites" / "m07")
    if not cdir.exists():
        cdir = REPO_ROOT / "assets" / "sprites" / "m07"
    out: Dict[str, str] = {}
    if cdir.exists():
        for p in sorted(cdir.glob("*.png")):
            if p.stat().st_size > 1500:
                out[p.stem] = "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode("ascii")
    missing_entries = []
    for req_stem in ("ton", "ton_talk", "friend", "friend_talk"):
        if req_stem not in out:
            missing_entries.append(
                {
                    "mode": "05",
                    "asset_type": "sprite",
                    "name": req_stem,
                    "target_path": f"assets/sprites/m07/{req_stem}.png",
                    "style_prompt": f"2D chibi Thai character sprite '{req_stem}' clean transparent PNG cutout, dark brown lineart, no white sticker border",
                }
            )
    if missing_entries:
        try:
            import missing_assets_queue as _maq

            _maq.record_and_notify_missing_assets(missing_entries, mode="05")
        except Exception:
            pass
    return out


def _detect_bg_mode(custom_prompt: str) -> str:
    low = custom_prompt.lower()
    if any(w in low for w in ("ฉากเขียว", "green screen", "greenscreen", "chroma")):
        return "GREEN_SCREEN"
    return "AI_ANIME_BG"


def parse_direct_dialogue(raw_prompt: str) -> List[Tuple[str, str]]:
    turns: List[Tuple[str, str]] = []
    for ln in str(raw_prompt or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(?:[-*•]\s*)?(เพื่อน|น้อง|friend|พี่ต้น|ต้น|ton)\s*[:：]\s*(.+)$", s, flags=re.IGNORECASE)
        if m:
            raw_spk = m.group(1).strip().lower()
            spk = "friend" if raw_spk in ("เพื่อน", "น้อง", "friend") else "ton"
            txt = m.group(2).strip().strip('"“”')
            if txt:
                turns.append((spk, txt))
    return turns if len(turns) >= 2 else []


def _enrich_direct_script(turns: List[Tuple[str, str]], ep_id: str, raw_prompt: str) -> Dict[str, Any]:
    keys = _get_gemini_keys()
    lines_preview = "\n".join(f"{i}. [{spk}] {txt}" for i, (spk, txt) in enumerate(turns, start=1))
    prompt = (
        "คุณคือผู้กำกับภาพ (Visual Director) สำหรับคลิปแอนิเมชัน 2D โทน Lo-Fi สบายตา\n"
        "ผู้ใช้เขียนบทพูดมาครบแล้ว ห้ามแก้ข้อความบทพูดแม้แต่คำเดียว!\n"
        "หน้าที่ของคุณคือคิด metadata ภาพสำหรับแต่ละท่อนด้านล่าง:\n"
        "- badge: ป้ายหัวข้อสั้น 2-4 คำ (เช่น MS CRRU • DEE)\n"
        "- title: ชื่อคลิปสั้นๆ\n"
        "- hashtags: แฮชแท็ก 3-4 อัน\n"
        "- scenes: อาร์เรย์จำนวนเท่ากับท่อนบทพูดพอดี แต่ละอันมี mood (question|warm|epiphany|calm|tense), "
        "caption_pop (สั้นๆ ถ้ามี bullet_card), bullet_card (0 หรือ 2-3 ข้อสั้นๆ เฉพาะท่อนที่เป็นข้อมูลสำคัญ), "
        "และ shot_en (พรอมพ์ฉากหลังภาษาอังกฤษ 1 ประโยค เฉพาะสถานที่เรียบๆ สบายตา ห้ามมีคน ห้ามมีป้ายตัวอักษร ห้ามวัดหรือโดม)\n\n"
        f"บทพูดต้นฉบับ ({len(turns)} ท่อน):\n{lines_preview}\n\n"
        "ตอบกลับเป็น JSON OBJECT เดียว:\n"
        '{"badge":"...","title":"...","hashtags":"...","scenes":[{"id":1,"mood":"question","caption_pop":"","bullet_card":[],"shot_en":"..."}]}'
    )

    from gemini_client import generate_content_with_rotation

    meta_scenes: List[Dict[str, Any]] = []
    badge, title, hashtags = "พี่ต้น & เพื่อน", turns[0][1][:45], "#พี่ต้นและเพื่อน"

    def _validate_direct_meta(raw_t: str) -> Tuple[bool, Any, str]:
        obj = _parse_json_obj(raw_t)
        if isinstance(obj.get("scenes"), list) and len(obj["scenes"]) >= len(turns):
            return True, obj, ""
        return False, None, "insufficient_scenes"

    _, meta = generate_content_with_rotation(
        prompt,
        models=("gemini-4-helium", "gemini-2.5-flash", "gemini-3.1-flash-lite"),
        keys=keys,
        max_keys_per_model=5,
        temperature=0.4,
        response_mime_type="application/json",
        timeout=45,
        validator=_validate_direct_meta,
    )
    if meta.get("ok") and isinstance(meta.get("value"), dict):
        obj = meta["value"]
        badge = str(obj.get("badge") or badge)
        title = str(obj.get("title") or title)
        hashtags = str(obj.get("hashtags") or hashtags)
        meta_scenes = obj["scenes"]

    default_bgs = [
        "Sunlit university campus pathway with green trees and soft morning sky bokeh",
        "Cozy sunlit modern cafe wooden desk with coffee cup and notebook, blurred background",
        "Bright modern minimalist studio room with warm afternoon window light",
        "Clean modern library corner with wooden shelves and soft daylight",
    ]

    final_scenes: List[Dict[str, Any]] = []
    for i, (spk, txt) in enumerate(turns):
        ms = meta_scenes[i] if i < len(meta_scenes) and isinstance(meta_scenes[i], dict) else {}
        shot_en = str(ms.get("shot_en") or default_bgs[i % len(default_bgs)]).strip()
        final_scenes.append({
            "id": i + 1,
            "speaker": spk,
            "mood": str(ms.get("mood") or ("question" if "?" in txt or "เหรอ" in txt or "ป่ะ" in txt else "warm")).lower(),
            "text": txt,
            "caption_pop": str(ms.get("caption_pop") or ""),
            "bullet_card": [str(b).strip() for b in (ms.get("bullet_card") or []) if str(b).strip()][:3],
            "shots": [shot_en],
        })

    print(f"✍️ [DIRECT_SCRIPT MODE] ใช้บทพูดที่ผู้ใช้พิมพ์เองเป๊ะ 100% ({len(final_scenes)} ท่อน)!", flush=True)
    return {
        "episode_id": ep_id,
        "story_mode": "TON_FREESTYLE_TALK",
        "badge": badge,
        "title": title,
        "hashtags": hashtags,
        "scenes": final_scenes,
    }


def generate_freestyle_script(topic: str) -> Dict[str, Any]:
    now_th = datetime.now(timezone(timedelta(hours=7)))
    ep_id = "TONFREE-" + now_th.strftime("%m%d-%H%M")

    direct_turns = parse_direct_dialogue(topic)
    if direct_turns:
        return _enrich_direct_script(direct_turns, ep_id, topic)

    keys = _get_gemini_keys()
    if not topic.strip():
        topic = (
            "เด็ก ม.6 กังวลว่าอยากมีธุรกิจของตัวเองแต่กลัวเรียนบริหารแล้วน่าเบื่อต้องท่องแต่สไลด์ "
            "พี่ต้นเลยเล่าเรื่องแขนงวิชาผู้ประกอบการยุคเศรษฐกิจดิจิทัล (DEE) คณะวิทยาการจัดการ มรภ.เชียงราย "
            "วุฒิ บธ.บ. หลักสูตรปรับปรุง 2568 เน้นลงมือทำจริง 4 สายอาชีพ และชวนไปดูที่ www.ms.crru.ac.th"
        )

    prompt = (
        "คุณคือครีเอเตอร์ TikTok ตัวท็อปของไทยที่เขียนบทพูดให้คนจริงคุยกันแบบโคตรธรรมชาติ ลื่นหู และมีจังหวะรับ-ส่ง (ไม่ใช่โบรชัวร์และไม่ใช่เสียง AI)\n"
        "ตัวละคร 2 คน:\n"
        "- friend (เพื่อน/รุ่นน้อง): ปากไว ขี้สงสัย ชอบบ่นปัญหาจริงแบบวัยรุ่นไทย (เช่น เอ้ออ พี่ต้น ถามจริงดิ..., เฮ้ย จริงป่ะเนี่ย, แล้วจบไปจะตกงานป่ะ)\n"
        "- ton (พี่ต้น/รุ่นพี่): ใจเย็น กวนนิดๆ พูดตรงๆ ไม่อวยเว่อร์ ชอบหักมุมความเชื่อผิดๆ แล้วอธิบายให้เห็นภาพจริง\n\n"
        f"โจทย์จากผู้ใช้: {topic}\n\n"
        "คำต้องห้ามเด็ดขาด (AI Slop Ban List — ห้ามโผล่แม้แต่คำเดียว!):\n"
        "- ห้ามพูด: คำถามนี้น่าสนใจมาก, น้องรัก, สบายใจได้เลย, ครบเครื่อง, ที่โลกกำลังต้องการ, รุ่งทุกสาย, รับรองไม่ผิดหวังแน่นอน, ในยุคปัจจุบัน, ห้ามพลาด, เท่ๆ เลย, ธรรมใกล้ใจ\n"
        "- ห้ามให้ตัวละครพูดชื่อคณะ+มหาวิทยาลัย+สาขาเต็มยศในประโยคเดียวเด็ดขาด! ให้ทยอยพูดแบบธรรมชาติ\n\n"
        "สูตรโครงสร้างบท 8 ท่อนสั้นๆ (รวม ~45-55 วินาที, ห้ามร่ายยาวเกินท่อนละ 20 คำ!):\n"
        "- ท่อน 1 (friend): เปิดด้วย Pain Point หรือความกลัวจริงๆ ของคนดู (3-4 วิ)\n"
        "- ท่อน 2 (ton): แซวหรือหักมุมความเข้าใจผิดนั้นทันที (4-5 วิ)\n"
        "- ท่อน 3 (friend): สงสัย/ถามจี้ต่อแบบสั้นๆ (2-3 วิ)\n"
        "- ท่อน 4 (ton): เล่าจุดเด่นแรกแบบจับต้องได้จริง ไม่ใช่ศัพท์โบรชัวร์ (5-7 วิ) + ใส่ bullet_card 2 ข้อ\n"
        "- ท่อน 5 (friend): แทรกถามต่อเรื่องความทันสมัยหรือสิ่งที่กังวลข้อสอง (3-4 วิ)\n"
        "- ท่อน 6 (ton): ตอบตรงจุด + ยกตัวอย่างชัดๆ (5-7 วิ) + ใส่ bullet_card 2-3 ข้อ\n"
        "- ท่อน 7 (friend): รีแอ็กชันจริงใจ + ถามทิ้งท้ายสั้นๆ (3-4 วิ)\n"
        "- ท่อน 8 (ton): ปิดจบนุ่มๆ เป็นกันเอง ชวนไปดูข้อมูลต่อแบบไม่ฮาร์ดเซล (4-6 วิ)\n\n"
        "กฎฉากหลัง (shots): ท่อนละ 1 ช็อตภาษาอังกฤษ เน้นฉากเรียบๆ สบายตา (เช่น warm sunlit walkway, cozy wood desk with coffee, bright minimalist room) "
        "ห้ามมีคน ห้ามมีป้ายข้อความ ห้ามมีวัดหรือโดมเด็ดขาด!\n\n"
        "ตอบเป็น JSON OBJECT เดียวตามโครงสร้างนี้เท่านั้น:\n"
        "{\n"
        f'  "episode_id": "{ep_id}",\n'
        '  "badge": "ป้ายหัวข้อสั้นๆ เช่น MS CRRU • DEE",\n'
        '  "title": "ชื่อคลิปสั้นๆ สไตล์ TikTok",\n'
        '  "hashtags": "#แฮชแท็ก3ถึง4อัน",\n'
        '  "scenes": [\n'
        "    {\n"
        '      "id": 1,\n'
        '      "speaker": "friend หรือ ton",\n'
        '      "mood": "question | warm | epiphany | calm | tense",\n'
        '      "text": "บทพูดธรรมชาติสั้นๆ 1 ประโยค (ห้ามคำต้องห้าม AI)",\n'
        '      "caption_pop": "หัวข้อการ์ดสั้นๆ (เฉพาะท่อนที่มี bullet_card)",\n'
        '      "bullet_card": [],\n'
        '      "shots": ["clean minimalist 2D lo-fi background scenery without people or text or signs"]\n'
        "    }\n"
        "  ]\n"
        "}\n"
    )

    from gemini_client import generate_content_with_rotation

    def _validate_freestyle(raw_t: str) -> Tuple[bool, Any, str]:
        data = _parse_json_obj(raw_t)
        if isinstance(data.get("scenes"), list) and len(data["scenes"]) >= 4:
            return True, data, ""
        return False, None, "insufficient_scenes"

    _, meta = generate_content_with_rotation(
        prompt,
        models=("gemini-4-helium", "gemini-2.5-flash", "gemini-3.1-flash-lite"),
        keys=keys,
        max_keys_per_model=6,
        temperature=0.72,
        response_mime_type="application/json",
        timeout=55,
        validator=_validate_freestyle,
        on_attempt=lambda mdl, k_i, _tot: print(
            f"💬 [TON_FREESTYLE V12.2] กำลังเขียนบทสไตล์คนจริงด้วย {mdl} (Key#{k_i})...", flush=True
        ),
    )
    if meta.get("ok") and isinstance(meta.get("value"), dict):
        data = meta["value"]
        data["episode_id"] = ep_id
        data["story_mode"] = "TON_FREESTYLE_TALK"
        return data

    return _enrich_direct_script(
        [
            ("friend", "เอ้ออ พี่ต้น ถามจริงเหอะ อยากมีธุรกิจของตัวเอง แต่กลัวเรียนบริหารแล้วต้องมานั่งท่องแต่สไลด์จนหลับอ่ะ"),
            ("ton", "เฮ้ย นั่นมันภาพจำเก่าแล้ว! ถ้ามาอยู่สาขาผู้ประกอบการ DEE ที่ราชภัฏเชียงรายนะ เค้าให้ลองทำจริงเลย"),
            ("friend", "จริงดิพี่? แล้วต่างจากบริหารทั่วไปยังไงอ่ะ"),
            ("ton", "ที่นี่ไม่ได้สอนแค่ทฤษฎีแห้งๆ แต่จับทำตั้งแต่คิดไอเดีย วางแผนการตลาด ดูตัวเลขการเงิน ยันใช้เครื่องมือดิจิทัลขายของจริง"),
            ("friend", "แล้วหลักสูตรมันไม่อัปเดตช้าเหรอพี่ โลกออนไลน์มันเปลี่ยนไวจะตาย"),
            ("ton", "เพิ่งปรับปรุงหลักสูตร บธ.บ. ใหม่ปี 2568 เลยครับ เนื้อหาอัปเดตตามยุคดิจิทัลตอนนี้เป๊ะ"),
            ("friend", "เออค่อยน่าเรียนหน่อย แล้วถ้าไม่ได้เปิดร้านเอง จบไปทำอะไรได้บ้างอ่ะ"),
            ("ton", "ได้ทั้งสายการตลาดดิจิทัล ครีเอเตอร์ นักวิเคราะห์ข้อมูลธุรกิจ ยันสายอีคอมเมิร์ซ ลองไปส่องรายละเอียดที่เพจสาขาหรือเว็บคณะได้เลย!"),
        ],
        ep_id,
        topic,
    )


def _wav_rms(wav_path: Path) -> float:
    if not wav_path.exists() or wav_path.stat().st_size < 1000:
        return 0.0
    try:
        with wave.open(str(wav_path), "rb") as wf:
            raw = wf.readframes(wf.getnframes())
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
            return float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0
    except Exception:
        return 0.0


def _probe_duration(p: Path) -> float:
    import shared_media_core as _smc

    return _smc.probe_media_duration(p, default=4.0, min_dur=1.0)


def _write_raw_audio_to_wav(raw_bytes: bytes, mime: str, out_wav: Path) -> None:
    import shared_media_core as _smc

    _smc.write_raw_audio_to_wav(raw_bytes, mime, out_wav)


def _try_gemini_tts(text_th: str, voice_name: str, keys: List[str], out_wav: Path) -> bool:
    from shared_media_core import gemini_tts_with_cooldown
    return gemini_tts_with_cooldown(text_th, voice_name, out_wav, keys=keys) and (_wav_rms(out_wav) > 120.0)

def _tts_edge_to_wav(text_th: str, speaker: str, out_wav: Path) -> bool:
    import shared_media_core as _smc

    pitch = "+0Hz" if speaker == "ton" else "+14Hz"
    rate = "+8%" if speaker == "ton" else "+12%"
    tmp_mp3 = out_wav.with_suffix(".mp3")
    ok = _smc.synthesize_edge_tts_safe(
        text_th,
        tmp_mp3,
        voice="th-TH-NiwatNeural",
        rate=rate,
        pitch=pitch,
        timeout=45,
        min_bytes=1000,
        run_fn=subprocess.run,
    )
    if ok and tmp_mp3.exists() and tmp_mp3.stat().st_size > 200:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(tmp_mp3), "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", str(out_wav)],
            check=True,
        )
        tmp_mp3.unlink(missing_ok=True)
        return _wav_rms(out_wav) > 100.0 or out_wav.stat().st_size > 1000
    return False


def _synthesize_scene_voice_verified(text: str, speaker: str, out_wav: Path, keys: List[str], idx: int) -> Tuple[float, str]:
    import shared_media_core as _smc

    try:
        from audiobook_qc_agent import _analyze_wav_health as _check_wav_health
    except Exception:
        _check_wav_health = None

    tts_txt = normalize_freestyle_tts(text)
    voice_name = "Charon" if speaker == "ton" else "Puck"
    raw_wav = out_wav.with_name(out_wav.stem + "_raw.wav")
    rot_keys = keys[(idx - 1) % len(keys) :] + keys[: (idx - 1) % len(keys)] if keys else []

    af = _smc.build_thai_tts_audio_filter(
        trim_silence=True,
        speed=1.0,
        pad_tail=0.20,
        highpass_hz=75,
        fade_in_sec=0.0,
        lead_silence_sec=0.03,
        tail_silence_sec=0.08,
    )

    engine = "GeminiTTS"
    got_healthy = False
    if rot_keys:
        for att in range(1, 3):
            att_keys = rot_keys if att == 1 else (rot_keys[1:] + rot_keys[:1])
            ok_gem = _try_gemini_tts(tts_txt, voice_name, att_keys, raw_wav)
            if not ok_gem or not raw_wav.exists():
                break
            _smc.postprocess_tts_to_wav(raw_wav, out_wav, af_filter=af)
            raw_wav.unlink(missing_ok=True)
            if _check_wav_health is None:
                got_healthy = True
                break
            ok_h, reason_h, dur_h = _check_wav_health(out_wav, tts_txt, qc_profile="THAI_DIALOGUE")
            if ok_h:
                got_healthy = True
                break
            print(f"  ⚠️ [Mode 05 TTS QC] ซีน {idx} attempt {att}/2 ไม่ผ่าน ({reason_h}, {dur_h:.2f}s)", flush=True)

    if not got_healthy:
        engine = "EdgeTTS"
        ok = _tts_edge_to_wav(tts_txt, speaker, raw_wav)
        assert ok and raw_wav.exists(), f"❌ สร้างเสียงพากย์ซีน {idx} ไม่สำเร็จ"
        _smc.postprocess_tts_to_wav(raw_wav, out_wav, af_filter=af)
        raw_wav.unlink(missing_ok=True)
        if _check_wav_health is not None and out_wav.exists():
            ok_eh, reason_eh, dur_eh = _check_wav_health(out_wav, tts_txt, qc_profile="THAI_DIALOGUE")
            if not ok_eh:
                print(f"  ⚠️ [Mode 05 Edge TTS QC WARNING] ซีน {idx}: {reason_eh} ({dur_eh:.2f}s)", flush=True)

    rms = _wav_rms(out_wav)
    dur = _probe_duration(out_wav)
    print(f"🎙️ [ท่อน {idx}] {speaker} ({engine}, {dur:.2f}s, RMS={rms:.0f}): {tts_txt[:46]}...", flush=True)
    assert rms > 120.0, f"❌ เสียงท่อน {idx} เงียบ (RMS={rms:.1f})"
    return dur, engine


FINAL_TAIL_PAD_SEC = 0.70
WALK_POSE_HOLD_SEC = 2.50

COMIC_SFX_BY_MOOD = {
    "question": "pop_boing",
    "epiphany": "sparkle_ding",
    "tense": "dun_dun",
    "shock": "gasp_hit",
}


def pick_comic_sfx_events(
    scenes: List[Dict[str, Any]],
    starts: List[float],
    durs: List[float],
    raw_inline_sfx: Optional[List[List[Dict[str, Any]]]] = None,
) -> List[Tuple[float, str]]:
    """Build timestamped comic SFX events from inline `[sfx=...]` tags plus tasteful mood cues."""
    events: List[Tuple[float, str]] = []
    if starts:
        events.append((0.08, "whoosh_in"))
    last_auto_t = -99.0
    for idx, (sc, st, du) in enumerate(zip(scenes, starts, durs)):
        explicit_sfx = str(sc.get("sfx") or "").strip().lower()
        inline_list = (raw_inline_sfx[idx] if raw_inline_sfx and idx < len(raw_inline_sfx) else []) or []
        had_explicit = False
        if explicit_sfx and explicit_sfx != "none":
            events.append((round(st + 0.08, 3), explicit_sfx))
            had_explicit = True
        for ev in inline_list:
            cue = str(ev.get("sfx") or "").strip().lower()
            if cue and cue != "none":
                ratio = max(0.0, min(1.0, float(ev.get("position_ratio", 0.5))))
                events.append((round(st + du * ratio, 3), cue))
                had_explicit = True
        if not had_explicit and (st - last_auto_t) >= 6.5:
            mood = str(sc.get("mood") or "warm").strip().lower()
            cue = COMIC_SFX_BY_MOOD.get(mood)
            if cue:
                events.append((round(st + 0.12, 3), cue))
                last_auto_t = st
    return events


def _synthesize_cozy_bgm(dur_sec: float, out_wav: Path) -> bool:
    repo_root = Path(__file__).resolve().parent.parent
    cands: List[Path] = []
    # 1) Prefer unified CC0 audio kit (`assets/bgm/comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3`)
    try:
        import audio_mastering as _am

        kit_bgm = _am.resolve_audio_kit_bgm("comedy_light")
        if kit_bgm and kit_bgm.is_file() and kit_bgm.stat().st_size > 20_000:
            cands.append(kit_bgm)
    except Exception:
        pass
    # 2) Shared mood selector (automatically handles fallbacks & missing-asset queue)
    if not cands:
        try:
            import shared_media_core as _smc

            picked = _smc.select_bgm_for_mood("comedy", mode="05", min_tracks=1)
            if picked and Path(picked).is_file() and Path(picked).stat().st_size > 20_000:
                cands.append(Path(picked))
        except Exception:
            pass
    # 3) Local repo directories
    if not cands:
        for d in (repo_root / "assets" / "bgm" / "comedy", repo_root / "assets" / "bgm" / "dharma", repo_root / "assets" / "bgm"):
            if d.exists():
                cands.extend(
                    p for p in sorted(d.iterdir())
                    if p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a") and p.stat().st_size > 20_000
                )
            if cands:
                break
    if not cands:
        return False
    src = random.choice(cands)
    r = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-stream_loop", "-1", "-i", str(src),
            "-t", f"{max(1.0, float(dur_sec) + 1.0):.3f}",
            "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True, text=True,
    )
    return r.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 4000


def _build_master_audio(
    scene_wavs: List[Path],
    out_wav: Path,
    work_dir: Path,
    sfx_events: Optional[List[Tuple[float, str]]] = None,
) -> Tuple[List[float], List[float], float]:
    import shared_media_core as _smc

    durs = [_probe_duration(w) for w in scene_wavs]
    starts: List[float] = []
    cur = 0.0
    for d in durs:
        starts.append(cur)
        cur += d
    total_dur = max(2.0, cur + FINAL_TAIL_PAD_SEC)

    voice_only = work_dir / "voice_concat.wav"
    _smc.concat_wav_files(scene_wavs, voice_only, list_file=work_dir / "concat_list.txt", channels=2)
    # Pad final voice audio cleanly by +0.70s tail hold so the last Thai syllable is never clipped
    voice_padded = work_dir / "voice_concat_padded.wav"
    try:
        r_pad = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(voice_only),
                "-af", f"apad=pad_dur={FINAL_TAIL_PAD_SEC:.2f}",
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                str(voice_padded),
            ],
            capture_output=True, text=True, timeout=60,
        )
        if r_pad.returncode == 0 and voice_padded.is_file() and voice_padded.stat().st_size > 4000:
            voice_only = voice_padded
    except Exception:
        pass

    bgm_used = False
    bgm_path = work_dir / "cozy_bgm.wav"
    if _synthesize_cozy_bgm(total_dur, bgm_path) and bgm_path.exists() and bgm_path.stat().st_size > 4000:
        import audio_mastering as _am

        fc = _am.build_ducking_and_master_filter(
            duration_sec=total_dur,
            target_lufs=-14.5,
            true_peak_db=-1.5,
            bgm_volume=_am.get_default_bgm_volume("05"),
            fade_in_sec=0.8,
            fade_out_sec=1.4,
        )
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(voice_only), "-i", str(bgm_path), "-filter_complex", fc, "-map", "[aout]", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(out_wav)],
            check=True,
        )
        bgm_used = True
    else:
        print("ℹ️ [Ton Freestyle] ไม่พบไฟล์ BGM จริงใน assets/bgm/ -> คงเสียงพากย์ล้วน (ไม่สร้าง sine drone)", flush=True)
        shutil.copyfile(voice_only, out_wav)

    sfx_mixed = 0
    if sfx_events:
        try:
            import audio_mastering as _am

            if _am.mix_sfx_events_into_wav(out_wav, list(sfx_events), sfx_gain_db=-7.0):
                sfx_mixed = len(sfx_events)
        except Exception as _sx:
            print(f"⚠️ [Mode 05 SFX overlay] skip: {str(_sx)[:90]}", flush=True)

    m_rms = _wav_rms(out_wav)
    print(
        f"🔊 [Master Audio Verified] {out_wav.name} | {total_dur:.2f}s (+{FINAL_TAIL_PAD_SEC:.2f}s tail) | BGM={bgm_used} | SFX={sfx_mixed} | RMS={m_rms:.0f}",
        flush=True,
    )
    assert m_rms > 120.0, f"❌ Master audio เงียบผิดปกติ (RMS={m_rms:.1f})"
    return starts, durs, total_dur


def _fit_cover_rgb(im: Image.Image, target_w: int, target_h: int) -> Image.Image:
    import shared_media_core as _smc

    return _smc.fit_cover_image(im, target_w, target_h)


def _generate_clean_bg_shot(prompt_en: str, out_jpg: Path, shot_idx: int) -> bool:
    from shared_media_core import generate_flux_image_failfast
    cleaned = re.sub(
        r"\b(?:no\s+)?(people|person|man|woman|student|students|boy|girl|crowd|face|sign|signage|text|logo|temple|dome|mosque|pagoda|thai|thailand)\b",
        "", str(prompt_en or ""), flags=re.IGNORECASE,
    ).strip(" ,.")
    if len(cleaned) < 12:
        cleaned = "Sunlit modern campus walkway lined with green trees and soft golden morning sky"
    full_p = f"{cleaned}, {COZY_CLEAN_BG_STYLE}"
    safe_p = f"Cozy minimalist wooden cafe desk beside warm sunlit window, {COZY_CLEAN_BG_STYLE}"
    return generate_flux_image_failfast(
        full_p,
        out_jpg,
        target_size=(HF_W, HF_H),
        shot_idx=shot_idx,
        fallback_safe_prompt=safe_p,
        mode="05",
        aspect_ratio="9:16",
    )

def _split_sub_cues(text: str, start_s: float, dur_s: float) -> List[Dict[str, Any]]:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return []
    try:
        from pythainlp.tokenize import word_tokenize
        words = word_tokenize(clean, engine="newmm")
    except Exception:
        words = list(clean)
    lines: List[str] = []
    buf = ""
    for w in words:
        if buf and len(buf) + len(w) > 22:
            lines.append(buf.strip())
            buf = w
        else:
            buf += w
    if buf.strip():
        lines.append(buf.strip())
    if len(lines) >= 2 and len(lines[-1]) <= 4 and len(lines[-2]) + len(lines[-1]) <= 26:
        lines[-2] = lines[-2] + lines[-1]
        lines.pop()

    try:
        from thai_tts_normalizer import rebalance_thai_subtitle_orphans

        lines = rebalance_thai_subtitle_orphans(lines, max_chars=24) or lines
    except Exception:
        pass

    pairs = ["<br/>".join(lines[i : i + 2]) for i in range(0, len(lines), 2)] or [clean]
    weights = [max(4, len(re.sub(r"<[^>]+>|\s+", "", p))) for p in pairs]
    tot = float(sum(weights))
    cues: List[Dict[str, Any]] = []
    cur = start_s
    usable = max(0.45, dur_s - 0.16)
    for p, w in zip(pairs, weights):
        seg = usable * (w / tot)
        cues.append({"s": round(cur, 3), "e": round(cur + seg, 3), "html": p})
        cur += seg
    return cues


def build_freestyle_walk_html(
    script: Dict[str, Any],
    timeline_scenes: List[Dict[str, Any]],
    total_dur: float,
    chars_b64: Dict[str, str],
    bg_mode: str = "AI_ANIME_BG",
) -> str:
    title_safe = html_lib.escape(str(script.get("title") or "พี่ต้น & เพื่อน"))
    badge_safe = html_lib.escape(str(script.get("badge") or "พี่ต้น & เพื่อน"))
    is_green = (bg_mode == "GREEN_SCREEN")

    payload_json = json.dumps(
        {
            "title": str(script.get("title") or ""),
            "badge": str(script.get("badge") or ""),
            "pose_hold_sec": WALK_POSE_HOLD_SEC,
            "tail_hold_sec": FINAL_TAIL_PAD_SEC,
            "total_dur": round(total_dur, 3),
            "is_green": is_green,
            "scenes": timeline_scenes,
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")
    chars_json = json.dumps(chars_b64, ensure_ascii=False).replace("</", "<\\/")

    tpl = r"""<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=1080, height=1920, initial-scale=1.0" />
  <title>__TITLE__</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Thai:wght@500;600;700&family=Kanit:wght@500;600;700&display=swap" rel="stylesheet" />
  <script src="https://cdn.jsdelivr.net/npm/gsap@3/dist/gsap.min.js"></script>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body {
      width: 1080px; height: 1920px; overflow: hidden;
      background: __ROOT_BG__;
      font-family: "Loma", "IBM Plex Sans Thai", "Kanit", sans-serif;
      -webkit-font-smoothing: antialiased;
    }
    #stage { position: relative; width: 720px; height: 1280px; transform: scale(1.5); transform-origin: top left; overflow: hidden; background: __ROOT_BG__; }
    #camera-rig { position: absolute; inset: 0; transform-origin: center center; will-change: transform; }
    #shots-layer { position: absolute; inset: 0; z-index: 1; display: __BG_DISP__; }
    .clip { position: absolute; inset: 0; overflow: hidden; }
    .scene-inner { position: absolute; inset: 0; opacity: 0; visibility: hidden; }
    .shot-img { position: absolute; inset: -6%; width: 112%; height: 112%; object-fit: cover; filter: saturate(1.06) brightness(0.95); }
    #scrim {
      position: absolute; inset: 0; z-index: 8; pointer-events: none; display: __BG_DISP__;
      background:
        linear-gradient(to bottom, rgba(10, 14, 24, 0.42) 0%, rgba(10, 14, 24, 0.0) 16%),
        linear-gradient(to top, rgba(8, 12, 22, 0.92) 0%, rgba(8, 12, 22, 0.60) 22%, rgba(8, 12, 22, 0.0) 44%);
    }
    /* Universal 9:16 Safe-Zone (720x1280 stage @ 1.5x = 1080x1920): top >= 210px, right >= 155px, bottom >= 380px */
    #top-progress-track {
      position: absolute; top: 142px; left: 32px; right: 104px; height: 4px;
      background: rgba(255, 255, 255, 0.24); z-index: 15; overflow: hidden; border-radius: 4px; display: __BG_DISP__;
    }
    #top-progress-bar { width: 100%; height: 100%; background: linear-gradient(90deg, #facc15, #fef08a); transform-origin: left center; }
    #topic-pill {
      position: absolute; top: 154px; left: 32px; max-width: 584px; z-index: 16; display: __BG_DISP__;
      padding: 6px 18px; border-radius: 999px;
      background: rgba(15, 23, 42, 0.76); backdrop-filter: blur(10px);
      border: 1.5px solid rgba(250, 204, 21, 0.60);
      color: #fde047; font-size: 18px; font-weight: 700;
    }
    #cards-layer {
      position: absolute; top: 198px; left: 32px; right: 104px; z-index: 22; pointer-events: none; display: __BG_DISP__;
    }
    .glass-card {
      position: absolute; top: 0; left: 0; width: 100%; height: auto; max-height: 295px;
      padding: 14px 18px 10px; border-radius: 20px;
      background: rgba(253, 250, 244, 0.92);
      backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
      border: 2px solid rgba(234, 179, 8, 0.78);
      box-shadow: 0 14px 32px rgba(8, 12, 24, 0.34);
      opacity: 0; visibility: hidden;
    }
    .gc-head {
      font-size: 20px; font-weight: 700; color: #0f172a;
      padding-bottom: 6px; border-bottom: 2px solid rgba(234, 179, 8, 0.42); margin-bottom: 8px;
    }
    .gc-item { display: flex; align-items: center; gap: 10px; margin-bottom: 6px; }
    .gc-num {
      min-width: 28px; height: 28px; border-radius: 8px;
      background: #facc15; color: #0f172a; font-size: 14px; font-weight: 800;
      display: flex; align-items: center; justify-content: center; flex-shrink: 0;
    }
    .gc-txt { font-size: 18px; line-height: 1.28; font-weight: 600; color: #1e293b; }
    /* Unified 2.5D dialogue layout: characters anchored directly above lifted subtitle box & right >= 12.2% clear of TikTok buttons */
    #walk-stage {
      position: absolute; left: 0; right: 0; bottom: 364px; height: 350px;
      z-index: 20; pointer-events: none;
      display: flex; align-items: flex-end; justify-content: space-between;
      padding: 0 88px 0 22px;
    }
    #walk-fg-bar {
      position: absolute; left: 32px; right: 104px; bottom: 356px; height: 14px;
      z-index: 26; pointer-events: none; display: __BG_DISP__; border-radius: 6px;
      background: linear-gradient(180deg, rgba(226, 186, 120, 0.92) 0%, rgba(120, 78, 36, 0.96) 55%, rgba(56, 34, 16, 0.98) 100%);
      border-top: 2px solid rgba(255, 236, 194, 0.72);
      box-shadow: 0 -6px 18px rgba(8, 10, 16, 0.45), 0 4px 12px rgba(0, 0, 0, 0.55);
    }
    .walk-actor {
      position: relative; width: 285px; height: 350px; transform-origin: center bottom;
      transition: filter 0.25s ease;
    }
    .walk-actor.is-speaking {
      z-index: 26;
      filter: brightness(1.03) saturate(1.04) drop-shadow(0 0 14px rgba(250, 204, 21, 0.26));
    }
    .walk-actor.is-listening {
      z-index: 16;
      filter: brightness(0.72) saturate(0.86);
    }
    .walk-actor.face-right .sprite-frame { transform: scaleX(-1); }
    .sprite-stack { position: relative; width: 100%; height: 100%; transform-origin: center bottom; }
    .sprite-frame {
      position: absolute; inset: 0; width: 100%; height: 100%;
      object-fit: contain; object-position: bottom center;
      filter: drop-shadow(0 14px 20px rgba(0,0,0,0.40));
    }
    .emote-pop {
      position: absolute; top: 10px; right: 24px; font-size: 40px;
      opacity: 0; transform: scale(0.4); filter: drop-shadow(0 4px 10px rgba(0,0,0,0.45));
    }
    /* Bottom dark subtitle box in Universal 9:16 Safe-Zone (bottom:254px stage = 381px @ 1080x1920, left:48px, right:156px) */
    #sub-layer {
      position: absolute; left: 32px; right: 104px; width: auto; bottom: 254px; min-height: 76px;
      display: flex; flex-direction: column; justify-content: flex-end; align-items: stretch;
      z-index: 45; pointer-events: none;
    }
    .sub-block {
      position: absolute; bottom: 0; left: 0; right: 0;
      display: flex; flex-direction: column; align-items: flex-start;
      opacity: 0; visibility: hidden;
    }
    .sub-block.side-left { align-items: flex-start; }
    .sub-block.side-right { align-items: flex-end; }
    .sub-speaker {
      position: relative; z-index: 48;
      display: inline-flex; align-items: center;
      padding: 4px 16px; margin-bottom: -8px;
      background: rgba(15, 23, 42, 0.95); color: #fde047;
      border: 1.5px solid rgba(250, 204, 21, 0.78);
      font-size: 16px; font-weight: 700;
      box-shadow: 0 4px 12px rgba(0, 0, 0, 0.45);
    }
    .sub-block.side-left .sub-speaker {
      align-self: flex-start; margin-left: 10px; border-radius: 10px 10px 10px 4px;
    }
    .sub-block.side-right .sub-speaker {
      align-self: flex-end; margin-right: 10px; border-radius: 10px 10px 4px 10px;
    }
    .sub-text {
      width: 100%; max-width: 100%;
      font-family: "IBM Plex Sans Thai", "Noto Sans Thai", "Kanit", sans-serif;
      font-size: 23px; font-weight: 600; line-height: 1.36; color: #ffffff;
      text-align: center;
      text-shadow: 0 2px 8px rgba(0, 0, 0, 0.90);
      background: rgba(10, 14, 24, 0.88);
      border: 1px solid rgba(250, 204, 21, 0.28);
      border-radius: 14px;
      padding: 12px 15px 10px;
      box-shadow: 0 8px 24px rgba(0, 0, 0, 0.50);
      word-break: keep-all; overflow-wrap: break-word;
    }
    #end-fade-curtain {
      position: absolute; inset: 0; z-index: 90; pointer-events: none;
      background: #0a0e18; opacity: 0; display: __BG_DISP__;
    }
  </style>
</head>
<body>
  <div id="stage" data-composition-id="ep_stage" data-expect-characters="true" data-start="0" data-duration="__DUR__" data-width="1080" data-height="1920">
    <div id="camera-rig">
      <div id="shots-layer"></div>
      <div id="scrim"></div>
      <div id="walk-stage"></div>
      <div id="walk-fg-bar"></div>
    </div>
    <div id="top-progress-track"><div id="top-progress-bar"></div></div>
    <div id="topic-pill">__BADGE__</div>
    <div id="cards-layer"></div>
    <div id="sub-layer"></div>
    <div id="end-fade-curtain"></div>
  </div>
  <script>
    const DATA = __PAYLOAD__;
    const CHAR_PNG_MAP = __CHARS__;
    const cameraRig = document.getElementById("camera-rig");
    const shotsLayer = document.getElementById("shots-layer");
    const cardsLayer = document.getElementById("cards-layer");
    const subLayer = document.getElementById("sub-layer");
    const walkStage = document.getElementById("walk-stage");
    const EMOTE_BY_MOOD = { tense: "💢", sad: "💧", calm: "✨", warm: "✨", epiphany: "💡", question: "❓" };

    function renderActorHtml(kind) {
      const baseSrc = CHAR_PNG_MAP[kind] || "";
      const talkSrc = CHAR_PNG_MAP[kind + "_talk"] || "";
      const blinkSrc = CHAR_PNG_MAP[kind + "_blink"] || "";
      let imgs = '<img class="sprite-frame sp-base" src="' + baseSrc + '" style="opacity:1;" />';
      if (talkSrc) imgs += '<img class="sprite-frame sp-talk" src="' + talkSrc + '" style="opacity:0;" />';
      if (blinkSrc) imgs += '<img class="sprite-frame sp-blink" src="' + blinkSrc + '" style="opacity:0;z-index:5;" />';
      return '<div class="actor-bob sprite-stack" style="will-change:transform;transform-origin:bottom center;">' + imgs + '<div class="emote-pop">✨</div></div>';
    }

    const leftActor = document.createElement("div");
    leftActor.className = "walk-actor face-right";
    leftActor.innerHTML = renderActorHtml("friend");
    const rightActor = document.createElement("div");
    rightActor.className = "walk-actor";
    rightActor.innerHTML = renderActorHtml("ton");
    walkStage.appendChild(leftActor);
    walkStage.appendChild(rightActor);

    function applyOrganicCameraDrift(t) {
      if (!cameraRig || DATA.is_green) return;
      const total = Math.max(1, Number(DATA.total_dur || 1));
      const p = Math.min(1, Math.max(0, t / total));
      // Ported from Mode 12: multi-harmonic living drift + subtle speaker bias, zero HUD shake
      let spkBiasX = 0;
      for (const sc of (DATA.scenes || [])) {
        const s0 = Number(sc.start || 0);
        const s1 = s0 + Number(sc.dur || 0);
        if (t >= s0 && t <= s1) {
          spkBiasX = (sc.speaker === "friend") ? 5.5 : -5.5;
          break;
        }
      }
      const driftX = spkBiasX + Math.sin(t * 0.58) * 4.2 + Math.cos(t * 0.27) * 2.1;
      const driftY = Math.cos(t * 0.46) * 3.0 + Math.sin(t * 0.21) * 1.6;
      const breathScale = 1.012 + 0.014 * Math.sin(t * 0.34) + 0.012 * p;
      cameraRig.style.transform =
        "translate3d(" + driftX.toFixed(2) + "px," + driftY.toFixed(2) + "px,0) scale(" + breathScale.toFixed(4) + ")";
    }

    window.__timelines = window.__timelines || {};
    const tl = gsap.timeline({
      paused: true,
      onUpdate: function () { applyOrganicCameraDrift(tl.time()); }
    });

    if (!DATA.is_green) {
      tl.fromTo("#top-progress-bar", { scaleX: 0 }, { scaleX: 1, duration: DATA.total_dur, ease: "none" }, 0);
    }

    const talkWindows = [[], []];
    (DATA.scenes || []).forEach((sc) => {
      const s0 = Number(sc.start || 0);
      const s1 = s0 + Number(sc.dur || 0);
      if (sc.speaker === "friend") talkWindows[0].push([s0 - 0.04, s1 + 0.04]);
      if (sc.speaker === "ton") talkWindows[1].push([s0 - 0.04, s1 + 0.04]);
    });
    const isTalkingAt = (ai, t) => talkWindows[ai].some(([a, b]) => t >= a && t <= b);

    [leftActor, rightActor].forEach((act, ai) => {
      const spBlink = act.querySelector(".sp-blink");
      if (spBlink) {
        for (let bt = 1.5 + ai * 1.2; bt < DATA.total_dur - 0.3; bt += 3.3) {
          if (isTalkingAt(ai, bt)) continue;
          tl.set(spBlink, { opacity: 1 }, bt);
          tl.set(spBlink, { opacity: 0 }, bt + 0.13);
        }
      }
    });

    let shotCounter = 0;
    (DATA.scenes || []).forEach((sc, scIdx) => {
      const scStart = Number(sc.start || 0);
      const scDur = Number(sc.dur || 3.5);
      const isLeftSpk = (sc.speaker === "friend");
      const isRightSpk = (sc.speaker === "ton");

      // Active Speaker Focus (ported from Mode 12): bright active pop + subtle listener dim
      tl.call(() => {
        leftActor.classList.toggle("is-speaking", isLeftSpk);
        leftActor.classList.toggle("is-listening", isRightSpk);
        rightActor.classList.toggle("is-speaking", isRightSpk);
        rightActor.classList.toggle("is-listening", isLeftSpk);
      }, null, scStart);
      tl.to(leftActor, { scale: isLeftSpk ? 1.08 : 0.91, opacity: isRightSpk ? 0.86 : 1.0, y: isLeftSpk ? -10 : 12, duration: 0.24, ease: "back.out(1.4)" }, scStart);
      tl.to(rightActor, { scale: isRightSpk ? 1.08 : 0.91, opacity: isLeftSpk ? 0.86 : 1.0, y: isRightSpk ? -10 : 12, duration: 0.24, ease: "back.out(1.4)" }, scStart);

      const talkAct = isLeftSpk ? leftActor : rightActor;
      const bobEl = talkAct.querySelector(".actor-bob");
      const emoteEl = talkAct.querySelector(".emote-pop");
      const spBase = talkAct.querySelector(".sp-base");
      const spTalk = talkAct.querySelector(".sp-talk");

      if (emoteEl && (sc.mood === "question" || sc.mood === "epiphany" || sc.mood === "tense")) {
        tl.set(emoteEl, { textContent: EMOTE_BY_MOOD[sc.mood] || "✨" }, scStart);
        tl.fromTo(emoteEl, { opacity: 0, scale: 0.4, y: 12 }, { opacity: 1, scale: 1.08, y: -4, duration: 0.26, ease: "back.out(2)" }, scStart + 0.05);
        tl.to(emoteEl, { opacity: 0, y: -16, duration: 0.26, ease: "power2.in" }, scStart + Math.min(scDur - 0.15, 1.5));
      }

      // Calm pose-hold cadence (2.2-3.0s hold, max 1-2 switches per shot) + subtle breathing (scaleY 1.00 -> 1.012)
      const POSE_HOLD_SEC = Math.max(2.2, Math.min(3.0, Number(DATA.pose_hold_sec || 2.5)));
      const maxSwitches = Math.min(2, Math.floor((scDur - 0.8) / POSE_HOLD_SEC));
      if (spTalk) {
        tl.set(spTalk, { opacity: 1 }, scStart);
        if (spBase) tl.set(spBase, { opacity: 0 }, scStart);
        for (let sw = 1; sw <= maxSwitches; sw++) {
          const swT = scStart + sw * POSE_HOLD_SEC;
          if (swT + 0.45 < scStart + scDur) {
            const showTalk = (sw % 2 === 0);
            tl.set(spTalk, { opacity: showTalk ? 1 : 0 }, swT);
            if (spBase) tl.set(spBase, { opacity: showTalk ? 0 : 1 }, swT);
          }
        }
      }
      if (bobEl) {
        const BREATH_CYCLE_SEC = 5.0;
        const breathHalf = BREATH_CYCLE_SEC / 2.0;
        const breathCycles = Math.max(1, Math.floor(scDur / BREATH_CYCLE_SEC));
        for (let bc = 0; bc < breathCycles; bc++) {
          const bt0 = scStart + bc * BREATH_CYCLE_SEC;
          if (bt0 + 0.6 >= scStart + scDur) break;
          const upDur = Math.min(breathHalf, (scStart + scDur - bt0) * 0.5);
          tl.to(bobEl, { scaleY: 1.006, y: 0, rotation: 0, duration: upDur, ease: "sine.inOut" }, bt0);
          tl.to(bobEl, { scaleY: 1.0, y: 0, rotation: 0, duration: upDur, ease: "sine.inOut" }, bt0 + upDur);
        }
      }
      const isLastSceneTalk = (scIdx === DATA.scenes.length - 1);
      const settleAt = isLastSceneTalk ? Math.min(DATA.total_dur, scStart + scDur + 0.15) : (scStart + scDur);
      if (spTalk) {
        tl.set(spTalk, { opacity: 0 }, settleAt);
        if (spBase) tl.set(spBase, { opacity: 1 }, settleAt);
      }
      if (bobEl) tl.to(bobEl, { scaleY: 1.0, y: 0, rotation: 0, duration: 0.25 }, settleAt);

      if (!DATA.is_green) {
        const shots = sc.shots || [];
        const nSh = Math.max(1, shots.length);
        let acc = 0;
        shots.forEach((src, shIdx) => {
          const clip = document.createElement("div");
          clip.className = "clip";
          const inner = document.createElement("div");
          inner.className = "scene-inner";
          const img = document.createElement("img");
          img.className = "shot-img";
          img.src = src;
          inner.appendChild(img);
          clip.appendChild(inner);
          shotsLayer.appendChild(clip);

          const shDur = scDur / nSh;
          const sStart = scStart + acc;
          const sEnd = sStart + shDur;
          acc += shDur;
          const mv = (shotCounter++) % 4;
          if (mv === 0) tl.fromTo(img, { scale: 1.03, x: 0, y: 0 }, { scale: 1.09, x: -6, y: -4, duration: shDur + 0.35, ease: "sine.inOut" }, sStart);
          else if (mv === 1) tl.fromTo(img, { scale: 1.09, x: 6, y: -4 }, { scale: 1.03, x: -4, y: 4, duration: shDur + 0.35, ease: "sine.inOut" }, sStart);
          else if (mv === 2) tl.fromTo(img, { scale: 1.06, x: -14, y: 0 }, { scale: 1.06, x: 14, y: -3, duration: shDur + 0.35, ease: "sine.inOut" }, sStart);
          else tl.fromTo(img, { scale: 1.06, x: 14, y: -4 }, { scale: 1.04, x: -12, y: 4, duration: shDur + 0.35, ease: "sine.inOut" }, sStart);

          if (scIdx === 0 && shIdx === 0) {
            tl.set(inner, { autoAlpha: 1 }, 0);
          } else {
            tl.fromTo(inner, { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.34, ease: "power2.out" }, Math.max(0, sStart - 0.14));
          }
          const isLastEver = (scIdx === DATA.scenes.length - 1 && shIdx === nSh - 1);
          if (!isLastEver) tl.set(inner, { autoAlpha: 0 }, sEnd + 0.36);
        });

        if (sc.bullet_card && sc.bullet_card.length) {
          const card = document.createElement("div");
          card.className = "glass-card";
          const head = document.createElement("div");
          head.className = "gc-head";
          head.textContent = sc.caption_pop || DATA.badge || "สรุปสั้นๆ";
          card.appendChild(head);
          sc.bullet_card.slice(0, 3).forEach((btxt, bi) => {
            const row = document.createElement("div");
            row.className = "gc-item";
            const num = document.createElement("div");
            num.className = "gc-num";
            num.textContent = String(bi + 1).padStart(2, "0");
            const txt = document.createElement("div");
            txt.className = "gc-txt";
            txt.textContent = btxt;
            row.appendChild(num);
            row.appendChild(txt);
            card.appendChild(row);
          });
          cardsLayer.appendChild(card);
          tl.fromTo(card, { y: 16, scale: 0.96, autoAlpha: 0 }, { y: 0, scale: 1, autoAlpha: 1, duration: 0.32, ease: "power3.out" }, scStart + 0.08);
          if (!isLastSceneTalk) {
            tl.to(card, { y: -10, autoAlpha: 0, duration: 0.28, ease: "power2.in" }, Math.max(scStart + 0.7, scStart + scDur - 0.26));
          }
        }
      }

      const spkLabel = isLeftSpk ? "เพื่อน" : "พี่ต้น";
      const sideCls = isLeftSpk ? "side-left" : "side-right";
      (sc.subtitles || []).forEach((sub) => {
        const block = document.createElement("div");
        block.className = "sub-block " + sideCls;
        const spkEl = document.createElement("div");
        spkEl.className = "sub-speaker";
        spkEl.dataset.speakerSide = isLeftSpk ? "left" : "right";
        spkEl.textContent = spkLabel;
        const txtEl = document.createElement("div");
        txtEl.className = "sub-text";
        txtEl.innerHTML = sub.html;
        block.appendChild(spkEl);
        block.appendChild(txtEl);
        subLayer.appendChild(block);

        const st = Number(sub.s || 0);
        const et = Number(sub.e || st + 1);
        const sd = Math.max(0.22, et - st);
        const fi = Math.min(0.14, sd * 0.24);
        const fo = Math.min(0.14, sd * 0.22);
        tl.fromTo(block, { y: 0, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: Math.min(0.08, fi), ease: "none" }, st);
        tl.to(block, { y: 0, autoAlpha: 0, duration: Math.min(0.08, fo), ease: "none" }, Math.max(st + 0.08, et - Math.min(0.08, fo)));
      });
    });

    if (!DATA.is_green) {
      const endFadeDur = Math.min(0.55, Math.max(0.35, Number(DATA.tail_hold_sec || 0.7) * 0.78));
      const endFadeAt = Math.max(0, Number(DATA.total_dur || 1) - endFadeDur);
      tl.fromTo("#end-fade-curtain", { opacity: 0 }, { opacity: 1, duration: endFadeDur, ease: "power2.inOut" }, endFadeAt);
    }
    tl.to({}, { duration: 0.01 }, DATA.total_dur);
    window.__timelines["ep_stage"] = tl;
    if (!window.__HYPERFRAMES__) tl.play();
  </script>
</body>
</html>
"""
    return (
        tpl.replace("__TITLE__", title_safe)
        .replace("__BADGE__", badge_safe)
        .replace("__DUR__", f"{total_dur:.3f}")
        .replace("__ROOT_BG__", "#00FF00" if is_green else "#0a0e18")
        .replace("__BG_DISP__", "none" if is_green else "block")
        .replace("__PAYLOAD__", payload_json)
        .replace("__CHARS__", chars_json)
    )


def build_freestyle_bundle(script: Dict[str, Any], out_dir: Path, bg_mode: str = "AI_ANIME_BG") -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = out_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    work_dir = REPO_ROOT / "_tonfree_work"
    work_dir.mkdir(parents=True, exist_ok=True)

    ep_code = str(script.get("episode_id") or "TONFREE_EP").strip()
    scenes = script.get("scenes") or []
    assert scenes, "ไม่มีซีนในสคริปต์ TON_FREESTYLE_TALK"
    keys = _get_gemini_keys()

    scene_wavs: List[Path] = []
    engines: List[str] = []
    raw_inline_sfx: List[List[Dict[str, Any]]] = []
    for idx, sc in enumerate(scenes, start=1):
        spk = "friend" if str(sc.get("speaker") or "").lower().startswith("f") else "ton"
        sc["speaker"] = spk
        raw_txt = str(sc.get("text") or "")
        inline_evs: List[Dict[str, Any]] = []
        try:
            import audio_mastering as _am_sfx

            raw_txt, inline_evs = _am_sfx.extract_inline_sfx_tags(raw_txt)
            sc["text"] = raw_txt
        except Exception:
            pass
        raw_inline_sfx.append(inline_evs)
        wp = work_dir / f"s{idx:02d}_{spk}.wav"
        _, eng = _synthesize_scene_voice_verified(raw_txt, spk, wp, keys, idx)
        scene_wavs.append(wp)
        engines.append(eng)

    # Pre-compute scene starts/durations for comic inline + mood SFX stingers
    est_durs = [_probe_duration(w) for w in scene_wavs]
    est_starts: List[float] = []
    _cur = 0.0
    for _d in est_durs:
        est_starts.append(_cur)
        _cur += _d
    sfx_events = pick_comic_sfx_events(scenes, est_starts, est_durs, raw_inline_sfx=raw_inline_sfx)

    master_wav = out_dir / "master_audio.wav"
    starts, durs, total_dur = _build_master_audio(scene_wavs, master_wav, work_dir, sfx_events=sfx_events)

    shot_jobs: List[Tuple[int, int, str]] = []
    g_i = 0
    for sc_i, sc in enumerate(scenes, start=1):
        raw_shots = sc.get("shots") if isinstance(sc.get("shots"), list) else []
        prompts = [str(p).strip() for p in raw_shots if str(p).strip()][:1] or [
            "Sunlit modern campus walkway lined with green trees and soft golden morning sky"
        ]
        for pr in prompts:
            g_i += 1
            shot_jobs.append((g_i, sc_i, pr))

    shot_files: Dict[int, Path] = {}
    if bg_mode != "GREEN_SCREEN":
        import visual_bank as _vb

        _vb.preflight_image_quota_check(mode="05", aspect_ratio="9:16", raise_on_block=True)
        print(f"🎨 [TON_FREESTYLE V12.2] กำลังเจนฉากหลัง Clean Lo-Fi {len(shot_jobs)} ภาพ...", flush=True)
        with ThreadPoolExecutor(max_workers=min(6, max(1, len(shot_jobs)))) as pool:
            futs = {pool.submit(_generate_clean_bg_shot, pr, assets_dir / f"bg_{gi:02d}.jpg", gi): gi for (gi, _, pr) in shot_jobs}
            for fut in as_completed(futs):
                gi = futs[fut]
                try:
                    if fut.result():
                        shot_files[gi] = assets_dir / f"bg_{gi:02d}.jpg"
                except Exception:
                    pass

    timeline_scenes: List[Dict[str, Any]] = []
    for sc_i, (sc, st, du) in enumerate(zip(scenes, starts, durs), start=1):
        sc_shots = []
        for (gi, owner_sc, _) in shot_jobs:
            if owner_sc == sc_i and gi in shot_files and shot_files[gi].exists():
                sc_shots.append("data:image/jpeg;base64," + base64.b64encode(shot_files[gi].read_bytes()).decode("ascii"))
        timeline_scenes.append({
            "id": sc_i,
            "speaker": sc["speaker"],
            "mood": str(sc.get("mood") or "warm").lower(),
            "start": round(st, 3),
            "dur": round(du, 3),
            "caption_pop": str(sc.get("caption_pop") or ""),
            "bullet_card": [str(b).strip() for b in (sc.get("bullet_card") or []) if str(b).strip()],
            "shots": sc_shots,
            "subtitles": _split_sub_cues(str(sc.get("text") or ""), st, du),
        })

    chars_b64 = _load_ton_friend_b64()
    html_str = build_freestyle_walk_html(script, timeline_scenes, total_dur, chars_b64=chars_b64, bg_mode=bg_mode)
    (out_dir / "index.html").write_text(html_str, encoding="utf-8")

    final_mp4_path = REPO_ROOT / f"{ep_code}.mp4"
    caption = (
        f"💬 [{ep_code}] {script.get('title', 'พี่ต้น & เพื่อน')}\n"
        f"✨ โหมด: พี่ต้น & เพื่อน ฟรีสไตล์ V12.2\n\n"
        f"{script.get('hashtags', '#พี่ต้นและเพื่อน')}"
    )

    profile_u = os.environ.get("CHANNEL_PROFILE", "").strip().upper()
    mode_code = str(os.environ.get("MODE_CODE") or ("05" if profile_u == "PSYCH_COMEDY" else "05")).strip()
    if mode_code.isdigit() and len(mode_code) == 1:
        mode_code = mode_code.zfill(2)
    safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", ep_code).strip("_.") or "episode"
    script_json_path = out_dir / f"{safe_ep}_script.json"
    try:
        script_json_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

    srt_path_str = ""
    try:
        import segment_cache as _sc

        safe_ep = _sc.safe_episode_slug(ep_code)
        cache_segs: List[Dict[str, Any]] = []
        for sc_i, (sc, st, du, wav_p) in enumerate(zip(scenes, starts, durs, scene_wavs), start=1):
            raw_txt = str(sc.get("text") or "").strip()
            img_p = ""
            for (gi, owner_sc, _) in shot_jobs:
                if owner_sc == sc_i and gi in shot_files and shot_files[gi].exists():
                    img_p = str(shot_files[gi])
                    break
            cache_segs.append(
                {
                    "line_id": sc_i,
                    "text_display": raw_txt,
                    "text_tts": normalize_freestyle_tts(raw_txt),
                    "audio_path": str(wav_p),
                    "scene_image_path": img_p,
                    "start_sec": round(st, 3),
                    "end_sec": round(st + max(0.05, du - 0.20), 3),
                }
            )
        # Align final SRT cue cleanly with actual audible audio end on master_wav (prevents BGM tail drift >200ms)
        if cache_segs and master_wav.is_file():
            try:
                import qc_gate as _qcg

                actual_end = _qcg.detect_actual_speech_end_sec(master_wav, total_duration=total_dur)
                if actual_end and actual_end > cache_segs[-1]["start_sec"] + 0.15:
                    cache_segs[-1]["end_sec"] = round(min(total_dur, float(actual_end)), 3)
            except Exception:
                pass
        srt_file = out_dir / f"{safe_ep}.srt"
        _sc.write_srt_from_manifest({"segments": cache_segs}, srt_file)
        srt_path_str = str(srt_file.resolve())
        _sc.save_segment_cache(
            REPO_ROOT / "_segment_cache",
            mode=mode_code,
            episode_id=ep_code,
            segments=cache_segs,
            title=str(script.get("title") or ep_code),
            aspect_ratio="9:16",
            width=HF_W,
            height=HF_H,
            fps=HF_FPS,
            voice_name="Charon",
        )
    except Exception as _sc_ex:
        print(f"⚠️ [SegmentCache] Mode {mode_code} บันทึกแคชข้าม (ไม่กระทบเรนเดอร์): {str(_sc_ex)[:120]}", flush=True)

    meta = {
        "episode_id": ep_code,
        "episode_code": ep_code,
        "mode_code": mode_code,
        "story_mode": "TON_FREESTYLE_TALK",
        "expect_characters": True,
        "aspect_ratio": "9:16",
        "title": str(script.get("title") or ep_code),
        "hashtags": str(script.get("hashtags") or "#พี่ต้นและเพื่อน"),
        "caption": caption,
        "width": HF_W,
        "height": HF_H,
        "fps": HF_FPS,
        "total_duration": round(total_dur, 3),
        "audio_wav": str(master_wav.resolve()),
        "final_mp4": str(final_mp4_path.resolve()),
        "srt_path": srt_path_str,
        "script_path": str(script_json_path.resolve()) if script_json_path.is_file() else "",
        "bg_mode": bg_mode,
        "bg_shots_ok": len(shot_files),
        "sfx_events_count": len(sfx_events),
        "scene_images": [
            str(shot_files[k].resolve())
            for k in sorted(shot_files)
            if shot_files[k] and shot_files[k].is_file()
        ],
        "timings": [
            {
                "id": sc_i,
                "speaker": str(sc.get("speaker") or "ton"),
                "narration": str(sc.get("text") or "").strip(),
                "start": round(st, 3),
                "end": round(st + du, 3),
                "dur": round(du, 3),
                "audio": str(wav_p.resolve()),
            }
            for sc_i, (sc, st, du, wav_p) in enumerate(zip(scenes, starts, durs, scene_wavs), start=1)
        ],
        "voice_engines": sorted(set(engines)),
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        core.write_gh_env_multiline("SAFE_EP", safe_ep)
        core.write_gh_env_multiline("DHARMA_MP4", str(final_mp4_path.resolve()))
        core.write_gh_env_multiline("DHARMA_CAPTION", caption)
    except Exception:
        pass
    print(f"✅ [TON_FREESTYLE V12.2] พร้อมเรนเดอร์: {ep_code} | {total_dur:.2f}s | ฉากหลัง {len(shot_files)}/{len(shot_jobs)} ภาพ", flush=True)
    return meta


def main() -> None:
    custom_prompt = (os.environ.get("CUSTOM_PROMPT") or os.environ.get("INPUT_CUSTOM_PROMPT") or "").strip()
    ep_query = (os.environ.get("EP_QUERY") or os.environ.get("INPUT_EP_QUERY") or "").strip()
    exec_stage = (os.environ.get("EXECUTION_STAGE") or os.environ.get("INPUT_EXECUTION_STAGE") or "FULL_VIDEO").strip().upper()
    topic = custom_prompt or ep_query
    from channel_profile_loader import active_profile, apply_profile_to_topic
    _prof = active_profile()
    if _prof:  # CHANNEL_PROFILE set: apply topic guidance (empty env -> behavior unchanged)
        topic = apply_profile_to_topic(_prof, topic)
        print(f"📺 [CHANNEL_PROFILE] {os.environ.get('CHANNEL_PROFILE')} | {_prof.get('label', '')}", flush=True)
    bg_mode = _detect_bg_mode(topic)
    script = generate_freestyle_script(topic)
    if exec_stage == "SCRIPT_ONLY_REVIEW":
        HF_PROJECT_DIR.mkdir(parents=True, exist_ok=True)
        ep_code = str(script.get("episode_id") or "TONFREE_DRAFT").strip()
        safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", ep_code).strip("_.") or "draft"
        draft_p = HF_PROJECT_DIR / f"{safe_ep}_draft_script.json"
        draft_p.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
        meta_p = HF_PROJECT_DIR / "meta.json"
        if meta_p.exists():
            meta_p.unlink()
        print(f"📝 [Mode 05 SCRIPT_ONLY_REVIEW] บันทึกร่างสคริปต์แล้ว ({draft_p.name}) หยุดก่อนเรนเดอร์ตามสั่ง", flush=True)
        return
    build_freestyle_bundle(script, HF_PROJECT_DIR, bg_mode=bg_mode)


if __name__ == "__main__":
    main()
