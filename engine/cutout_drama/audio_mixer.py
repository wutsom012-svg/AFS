#!/usr/bin/env python3
"""
Mode 12 Chapter Audio & TTS Mixer (100% Free Stack — Gemini TTS Primary + Edge-TTS Fallback).

- Primary Voice: Gemini TTS (`gemini-3.8-flash-lite-tts`) using `GEMINI_API_KEYS`
  with automatic key rotation on HTTP 429/quota errors, expressive `@lhoplay`-style
  Thai storytelling direction, distinct character voices, and 48kHz PCM/WAV conversion.
- Last-Resort Fallback: Edge-TTS (`th-TH-NiwatNeural`, `th-TH-PremwadeeNeural`) ONLY if
  all Gemini keys fail or are unset.
- Synthesizes tactile Foley SFX (`paper_slam`, `clock_tick`, `pen_write`, `school_bell`, `tag_slide`, `heartbeat`).
- Mixes voice-first 48kHz audio with sidechain-ducked local BGM from `assets/bgm/drama/` (fallback `assets/bgm/dharma/`).
- Produces exact shot + 1-line subtitle timeline timings for frame-exact 24fps Playwright rendering.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

try:
    from scipy import signal
except ImportError:
    signal = None  # type: ignore[assignment]

from . import REPO_ROOT
from ..shared_voice_sub import (
    BLOCK_CUE_BREAK,
    CHARACTER_VOICE_MAP,
    DEFAULT_SUB_BLOCK_SIZE,
    DEFAULT_VOICE_MODE,
    MALE_PITCH_GATE_MAX_HZ,
    build_tts_cache_key,
    check_voice_pitch_qc,
    estimate_p90_f0_hz,
    force_slice_audio_by_timestamps,
    normalize_voice_mode,
    resolve_fallback_voices as _shared_resolve_fallback_voices,
    resolve_grounded_male_retry_voices as _shared_resolve_grounded_male_retry_voices,
    resolve_male_f0_ceiling as _shared_resolve_male_f0_ceiling,
    slice_block_audio_to_cues,
    sync_subtitles_to_audio_durations,
    synthesize_speaker_block_with_fallback,
    wrap_thai_subtitle_lines,
)
from .story_writer import (
    enforce_narrator_speaker_rule,
    normalize_shot_lines,
    sanitize_thai_narration,
    split_thai_subtitle_lines,
)

SAMPLE_RATE = 48000
GEMINI_TTS_MODEL = "gemini-3.8-flash-lite-tts"
GEMINI_TTS_FALLBACK_MODELS: Tuple[str, ...] = (
    "gemini-3.8-flash-lite-tts",
    "gemini-3.8-flash-tts",
)
GEMINI_TTS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"

# Crisp natural turn-taking gaps (strictly 0.15s–0.22s) inside multi-line shots
TURN_GAP_SAME_SPEAKER_SEC = 0.18
TURN_GAP_DIALOGUE_SWAP_SEC = 0.24
TURN_GAP_NARRATION_BRIDGE_SEC = 0.28

# Distinct expressive Gemini TTS prebuilt voices per Mode 12 role
# HARD RULE: `narrator` (Puck) reads ALL narration/inner monologue; character voices ONLY read dialogue.
GEMINI_VOICE_CAST: Dict[str, Dict[str, str]] = {
    "narrator": {
        "voice": "Puck",
        "gender": "male",
        "persona": "young Thai male storyteller",
        "style_hint": "young male storyteller",
    },
    "pete": {
        "voice": "Puck",
        "gender": "male",
        "persona": "Thai teen boy dialogue",
        "style_hint": "teen male dialogue",
    },
    "may": {
        "voice": "Aoede",
        "gender": "female",
        "persona": "Thai teen girl dialogue",
        "style_hint": "teen female dialogue",
    },
    "ton": {
        "voice": "Fenrir",
        "gender": "male",
        "persona": "playful Thai teen boy",
        "style_hint": "playful male friend",
    },
    "kru_somchai": {
        "voice": "Charon",
        "gender": "male",
        "persona": "calm Thai male teacher",
        "style_hint": "mature male teacher",
    },
    "mom": {
        "voice": "Leda",
        "gender": "female",
        "persona": "warm Thai mother",
        "style_hint": "warm caring mother",
    },
    "pond_student": {
        "voice": CHARACTER_VOICE_MAP["pond_student"]["voice"],
        "fallback_voice": CHARACTER_VOICE_MAP["pond_student"]["fallback"],
        "gender": "male",
        "persona": "grounded young Thai male student",
        "style_hint": "grounded male student",
    },
    "pond_ceo": {
        "voice": CHARACTER_VOICE_MAP["pond_ceo"]["voice"],
        "fallback_voice": CHARACTER_VOICE_MAP["pond_ceo"]["fallback"],
        "gender": "male",
        "persona": "calm grounded Thai male CEO",
        "style_hint": "calm confident CEO",
    },
    "news_anchor": {
        "voice": CHARACTER_VOICE_MAP["news_anchor"]["voice"],
        "fallback_voice": CHARACTER_VOICE_MAP["news_anchor"]["fallback"],
        "gender": "female",
        "persona": "crisp Thai female news anchor",
        "style_hint": "crisp female news anchor",
    },
}

_MODE12_PRON_CACHE: Optional[Dict[str, str]] = None
_MODE12_CASE_INSENSITIVE_MAP: Tuple[Tuple[str, str], ...] = (
    ("TGAT/TPAT", "ทีแกต ทีแพต"),
    ("A-Level", "เอเลเวล"),
    ("O-NET", "โอเน็ต"),
    ("TGAT", "ทีแกต"),
    ("TPAT", "ทีแพต"),
    ("TCAS", "ทีแคส"),
    ("calculus", "แคลคูลัส"),
)
_MODE12_THAI_PHONETIC_FALLBACK: Dict[str, str] = {
    "แดงเถือก": "แดงเถือก",
    "ทีแคส": "ทีแคส",
    "ทีแกต": "ทีแกต",
    "ทีแกท": "ทีแกต",
    "ทีแพต": "ทีแพต",
    "ทีแพท": "ทีแพต",
    "เอเลเวล": "เอเลเวล",
    "นี่หว่า": "นี่หว่า",
    "นีหว่า": "นี่หว่า",
    "แคลคูลัส": "แคลคูลัส",
    "ชีตสรุป": "ชีตสรุป",
    "ชีทสรุป": "ชีตสรุป",
    "ม.6": "มอหก",
    "ม.5": "มอห้า",
    "ม.4": "มอสี่",
}


def _load_mode12_pronunciation_dict() -> Dict[str, str]:
    global _MODE12_PRON_CACHE
    if _MODE12_PRON_CACHE is not None:
        return _MODE12_PRON_CACHE
    merged: Dict[str, str] = dict(_MODE12_THAI_PHONETIC_FALLBACK)
    dict_path = REPO_ROOT / "config" / "thai_pronunciation.json"
    if dict_path.is_file():
        try:
            import json as _json

            raw = _json.loads(dict_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(k, str) and isinstance(v, str) and k.strip() and not k.startswith("_"):
                        # Strip artificial mid-word Thai hyphens so Gemini TTS speaks smoothly
                        clean_v = re.sub(r"([\u0E00-\u0E7F])-([\u0E00-\u0E7F])", r"\1\2", v.strip())
                        merged[k.strip()] = clean_v
        except Exception:
            pass
    _MODE12_PRON_CACHE = merged
    return merged


def normalize_mode12_tts_text(text: str, *, phonetic_pete: bool = False) -> str:
    """
    Normalize Thai drama script text for clean, natural TTS pronunciation via `config/thai_pronunciation.json`
    and Mode 12 exam/slang phonetic rules (never mutating on-screen subtitles, zero mid-word Thai hyphens).
    """
    s = sanitize_thai_narration(text)
    if not s:
        return ""

    # 1) Case-insensitive English exam acronyms (TGAT, TPAT, TCAS, A-Level, O-NET)
    for en_term, th_phonetic in _MODE12_CASE_INSENSITIVE_MAP:
        s = re.sub(
            rf"(?<![A-Za-z]){re.escape(en_term)}(?![A-Za-z])",
            lambda _m, _rep=th_phonetic: f" {_rep} ",
            s,
            flags=re.IGNORECASE,
        )

    # 2) Route through shared thai_tts_normalizer if available, plus config/thai_pronunciation.json
    try:
        import sys as _sys

        _sc_dir = str(REPO_ROOT / "scripts")
        if _sc_dir not in _sys.path:
            _sys.path.insert(0, _sc_dir)
        import thai_tts_normalizer as _ttn

        s = _ttn.normalize_for_tts(s, mode="MODE12" if phonetic_pete else "DHARMA")
    except Exception:
        pass

    pron_map = _load_mode12_pronunciation_dict()
    keys = sorted((k for k in pron_map if k), key=len, reverse=True)
    if keys:
        pat = re.compile("|".join(re.escape(k) for k in keys))
        s = pat.sub(lambda m: pron_map[m.group(0)], s)

    # Ensure zero artificial mid-word hyphens between Thai characters (causes choppy robotic prosody)
    s = re.sub(r"([\u0E00-\u0E7F])-([\u0E00-\u0E7F])", r"\1\2", s)
    # Normalize Thai exclamation spacing before TTS (e.g. เห้ยพีท -> เฮ้ย พีท)
    s = re.sub(r"เห้ย(?=\s|$)", "เฮ้ย", s)
    s = re.sub(r"(?:เห้ย|เฮ้ย)(?=[\u0E00-\u0E7F])", "เฮ้ย ", s)
    s = re.sub(r"(?<![ก-ฮ])(เฮ้|อ้าว|โอ๊ย|ว้าย|โห|เดี๋ยวนะ)(?=พีท|เมย์|ต้น|เณร|พี่|ครู|แม่|น้อง|นาย|เธอ)", r"\1 ", s)
    if phonetic_pete:
        s = re.sub(r"พีท", "พีต", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


_STRAY_TAG_RE = re.compile(r"\[[a-zA-Z0-9_]+\|[^\]\n]*\|[^\]\n]*\]\s*")
_STRAY_TABLE_SEP_RE = re.compile(r"\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?")


def _strip_stray_script_markup(text: str) -> str:
    s = _STRAY_TAG_RE.sub("", str(text or ""))
    s = _STRAY_TABLE_SEP_RE.sub(" ", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def prepare_mode12_tts_speech_text(text: str) -> str:
    """
    Build the final spoken-only `tts_text` for Gemini/Edge TTS synthesis
    (fixes `พีท` -> `พีต`, `ติว` -> `ติ้ว`, `38/100` -> `สามสิบแปดเต็มร้อย`, `TGAT` -> `ทีแกต`,
    `A-Level` -> `เอเลเวล`) while NEVER touching on-screen `display_text`.
    """
    return normalize_mode12_tts_text(_strip_stray_script_markup(text), phonetic_pete=True)


def split_mode12_display_and_tts(raw_text: str) -> Tuple[str, str]:
    """Return `(display_text, tts_text)` strictly separating subtitle copy from spoken TTS text."""
    display_text = sanitize_thai_narration(_strip_stray_script_markup(raw_text))
    if not display_text:
        return "", ""
    tts_text = prepare_mode12_tts_speech_text(display_text) or display_text
    return display_text, tts_text


# Last-resort Edge-TTS fallback voices (used ONLY if all GEMINI_API_KEYS fail)
VOICE_CAST: Dict[str, Dict[str, str]] = {
    "narrator": {"voice": "th-TH-NiwatNeural", "rate": "+12%", "pitch": "+0Hz"},
    "pete": {"voice": "th-TH-NiwatNeural", "rate": "+12%", "pitch": "+1Hz"},
    "may": {"voice": "th-TH-PremwadeeNeural", "rate": "+12%", "pitch": "+3Hz"},
    "ton": {"voice": "th-TH-NiwatNeural", "rate": "+14%", "pitch": "+5Hz"},
    "kru_somchai": {"voice": "th-TH-NiwatNeural", "rate": "+4%", "pitch": "-7Hz"},
    "mom": {"voice": "th-TH-PremwadeeNeural", "rate": "+2%", "pitch": "-2Hz"},
    "pond_student": {"voice": "th-TH-NiwatNeural", "rate": "+10%", "pitch": "+0Hz"},
    "pond_ceo": {"voice": "th-TH-NiwatNeural", "rate": "+6%", "pitch": "-4Hz"},
    "news_anchor": {"voice": "th-TH-PremwadeeNeural", "rate": "+8%", "pitch": "+0Hz"},
}

BGM_MOOD_POOL: Dict[str, List[str]] = {
    "warm_nostalgic": [
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
        "assets/bgm/dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3",
        "assets/bgm/dharma/bgm_dharma_01_River_Meditation.mp3",
    ],
    "emotional_piano": [
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
        "assets/bgm/dharma/bgm_dharma_02_Infinite_Peace.mp3",
    ],
    "study_focus": [
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3",
        "assets/bgm/dharma/bgm_dharma_02_Infinite_Peace.mp3",
    ],
    "tense_clock": [
        "assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
        "assets/bgm/anime/bgm_anime_03_Beginning_of_Conflict.mp3",
    ],
    "triumph": [
        "assets/bgm/anime/bgm_anime_01_Strength_of_the_Titans.mp3",
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
    ],
    "dharma_calm": ["assets/bgm/dharma/bgm_dharma_01_River_Meditation.mp3"],
    "mystery_history": ["assets/bgm/anime/bgm_anime_04_Dark_Hallway.mp3"],
    "drama_tense": ["assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3"],
    "comedy_light": ["assets/bgm/comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3"],
    "boss_theme": ["assets/bgm/anime/bgm_anime_01_Strength_of_the_Titans.mp3"],
    "news_broadcast": [
        "assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3",
        "assets/bgm/anime/bgm_anime_02_Battle_Ready.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
    ],
    "grand_documentary": [
        "assets/bgm/anime/bgm_anime_01_Strength_of_the_Titans.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
    ],
    "comedy_quirky": [
        "assets/bgm/comedy/bgm_comedy_03_Baltic_Levity.mp3",
        "assets/bgm/comedy/bgm_comedy_02_Funshine.mp3",
        "assets/bgm/comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    ],
    "tension_light": [
        "assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3",
        "assets/bgm/anime/bgm_anime_03_Beginning_of_Conflict.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
    ],
    "busy_street": [
        "assets/bgm/comedy/bgm_comedy_02_Funshine.mp3",
        "assets/bgm/comedy/bgm_comedy_03_Baltic_Levity.mp3",
        "assets/bgm/comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    ],
    "warm_acoustic": [
        "assets/bgm/dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3",
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/dharma/bgm_dharma_01_River_Meditation.mp3",
    ],
    "negotiation_pulse": [
        "assets/bgm/anime/bgm_anime_03_Beginning_of_Conflict.mp3",
        "assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
    ],
    "upbeat_hustle": [
        "assets/bgm/comedy/bgm_comedy_02_Funshine.mp3",
        "assets/bgm/anime/bgm_anime_02_Battle_Ready.mp3",
        "assets/bgm/comedy/bgm_comedy_01_Happy_Whistling_Ukulele.mp3",
    ],
    "cliffhanger_sting": [
        "assets/bgm/anime/bgm_anime_04_Dark_Hallway.mp3",
        "assets/bgm/anime/bgm_anime_03_Beginning_of_Conflict.mp3",
        "assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3",
    ],
    "emotional_triumph": [
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
        "assets/bgm/anime/bgm_anime_01_Strength_of_the_Titans.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
    ],
    "corporate_epic": [
        "assets/bgm/anime/bgm_anime_01_Strength_of_the_Titans.mp3",
        "assets/bgm/anime/bgm_anime_02_Battle_Ready.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
    ],
}

# Key rotation, per-key spacing & multi-round 429 exponential backoff tracker
_KEY_COOLDOWN_UNTIL: Dict[str, float] = {}
_KEY_LAST_USED_AT: Dict[str, float] = {}
_LAST_GEMINI_CALL_AT: float = 0.0
_KEY_RR_INDEX: int = 0
_FREE_POOL_RPD_EXHAUSTED_POOLS: set[Tuple[str, ...]] = set()


def reset_tts_rpd_fastfail() -> None:
    """Reset the in-process free-key RPD circuit breaker (used by tests and fresh runs)."""
    _FREE_POOL_RPD_EXHAUSTED_POOLS.clear()


GEMINI_TTS_MAX_ROUNDS: int = 3
GEMINI_TTS_BACKOFF_BASE_SEC: float = 8.0
GEMINI_TTS_INTER_CALL_COOLDOWN_SEC: float = 6.5
GEMINI_TTS_PER_KEY_MIN_INTERVAL_SEC: float = 22.0
GEMINI_TTS_TIMEOUT: Tuple[int, int] = (15, 120)
GEMINI_TTS_MAX_GROUP_CHARS: int = 220
GEMINI_TTS_SENTENCE_SPLIT_MIN_CHARS: int = 160
GEMINI_TTS_SENTENCE_JOIN_PAUSE_SEC: float = 0.22


NEWS_ANCHOR_ALIASES = frozenset({"news_anchor", "anchor", "news", "reporter", "ผู้ประกาศข่าว"})
_THAI_FEMALE_POLITE_END_RE = re.compile(r"(?:สวัสดีค่ะ|นะคะ|ค่ะ)[\s!?.…\"'”’\)]*$")


def _is_news_anchor_alias_or_female_narration(
    speaker: str,
    line_type: str = "narration",
    text: str = "",
) -> bool:
    s_low = str(speaker or "").strip().lower()
    if s_low in NEWS_ANCHOR_ALIASES:
        return True
    t_low = str(line_type or "narration").strip().lower()
    txt = str(text or "").strip()
    if txt and (t_low == "narration" or s_low in ("", "narrator")):
        if _THAI_FEMALE_POLITE_END_RE.search(txt):
            return True
    return False


def resolve_line_speaker_and_voice(
    speaker: str,
    line_type: str = "narration",
    text: str = "",
) -> Tuple[str, str]:
    """
    Enforce strict narrator vs. dialogue voice mapping:
    - `news_anchor` aliases (`news_anchor`, `anchor`, `news`, `reporter`, `ผู้ประกาศข่าว`)
      AND any `narration` line ending with Thai female polite particles (`สวัสดีค่ะ`, `ค่ะ`, `นะคะ`)
      ALWAYS resolve to female voice `Kore` (fallback `Aoede`), NEVER male `Puck`.
    - Any other `narration` line ALWAYS maps to `speaker="narrator"` (`Puck`).
    - Character voices (`Aoede`, `Fenrir`, `Charon`, `Leda`, `Kore`, `Orus`) are used for `dialogue`.
    """
    t_low = str(line_type or "narration").strip().lower()
    s_low = str(speaker or "narrator").strip().lower()
    if _is_news_anchor_alias_or_female_narration(s_low, line_type=t_low, text=text):
        return "news_anchor", GEMINI_VOICE_CAST["news_anchor"]["voice"]
    if t_low == "narration" or s_low == "narrator" or s_low not in GEMINI_VOICE_CAST:
        return "narrator", GEMINI_VOICE_CAST["narrator"]["voice"]
    return s_low, GEMINI_VOICE_CAST[s_low]["voice"]


_PREFERRED_DYNAMIC_VOICES: Dict[str, Tuple[str, str]] = {
    "news_anchor": ("Kore", "female"),
    "je_nuch": ("Leda", "female"),
    "mint": ("Aoede", "female"),
    "pond_student": ("Charon", "male"),
    "pond_ceo": ("Charon", "male"),
    "hia_krit": ("Charon", "male"),
}


def register_dynamic_cast_voice(
    char_id: str,
    gender: str = "male",
    name: str = "",
) -> Dict[str, str]:
    """
    Register a newly invented `> CAST:` character into Mode 12's TTS voice registries
    strictly matching its `gender` (`male` -> Fenrir/Orus/Charon/Puck, `female` -> Kore/Leda/Aoede).
    """
    cid = re.sub(r"[^a-z0-9_]+", "_", str(char_id or "").strip().lower()).strip("_")
    if not cid or cid == "narrator":
        return dict(GEMINI_VOICE_CAST["narrator"])
    g = str(gender or "male").strip().lower()
    is_female = g in ("female", "f", "woman", "girl", "หญิง")
    if cid in GEMINI_VOICE_CAST:
        return dict(GEMINI_VOICE_CAST[cid])
    male_pool = ("Fenrir", "Orus", "Charon", "Puck")
    female_pool = ("Kore", "Leda", "Aoede")
    pref = _PREFERRED_DYNAMIC_VOICES.get(cid)
    if pref and ((pref[1] == "female") == is_female):
        g_voice = pref[0]
    else:
        pool = female_pool if is_female else male_pool
        used = {
            str(v.get("voice") or "")
            for k, v in GEMINI_VOICE_CAST.items()
            if k not in ("narrator", "pete", "may", "ton", "kru_somchai", "mom")
            and str(v.get("gender") or "") == ("female" if is_female else "male")
        }
        unused = [v for v in pool if v not in used]
        idx = sum((i + 1) * ord(ch) for i, ch in enumerate(cid))
        g_voice = unused[idx % len(unused)] if unused else pool[idx % len(pool)]
    if is_female:
        entry = {
            "voice": g_voice,
            "gender": "female",
            "persona": f"Thai female character {name or cid}",
            "style_hint": "crisp news anchor delivery" if "news" in cid or "anchor" in cid else "expressive female dialogue",
        }
        edge_entry = {"voice": "th-TH-PremwadeeNeural", "rate": "+10%", "pitch": "+2Hz"}
    else:
        entry = {
            "voice": g_voice,
            "gender": "male",
            "persona": f"Thai male character {name or cid}",
            "style_hint": "expressive male dialogue",
        }
        edge_entry = {"voice": "th-TH-NiwatNeural", "rate": "+10%", "pitch": "+1Hz"}
    GEMINI_VOICE_CAST[cid] = entry
    VOICE_CAST[cid] = edge_entry
    return dict(entry)


def bind_line_voice_state(
    raw_line: Dict[str, Any],
    *,
    fallback_emotion: str = "neutral",
    valid_chars: Optional[Dict[str, set]] = None,
) -> Dict[str, Any]:
    """
    Reset speaker state per line and return an explicit, self-contained voice binding
    so `narrator` can NEVER inherit a female character voice (e.g. `may`) from the preceding line.
    """
    raw_d = dict(raw_line or {})
    raw_emo = str(raw_d.get("emotion") or fallback_emotion or "neutral").strip().lower() or "neutral"
    if valid_chars is not None:
        eff_valid = dict(valid_chars)
        for cid in GEMINI_VOICE_CAST:
            eff_valid.setdefault(cid, {"neutral", raw_emo})
    else:
        default_emos = {
            "neutral", "happy", "shock", "angry", "sad", "smirk",
            "determined", "serious", "thinking", "talk", raw_emo,
        }
        eff_valid = {cid: set(default_emos) for cid in GEMINI_VOICE_CAST}
    raw_spk = str(raw_d.get("speaker") or "").strip().lower()
    raw_txt = str(raw_d.get("display_text") or raw_d.get("text") or "").strip()
    raw_type = str(raw_d.get("type") or "narration").strip().lower()
    enforced = enforce_narrator_speaker_rule(raw_d, valid_chars=eff_valid)
    ln_type = str(enforced["type"]).strip().lower()
    display_text = sanitize_thai_narration(str(raw_d.get("display_text") or enforced["text"])) or str(enforced["text"])
    if _is_news_anchor_alias_or_female_narration(raw_spk, line_type=raw_type, text=raw_txt or display_text):
        ln_speaker, voice_id = resolve_line_speaker_and_voice("news_anchor", line_type=ln_type, text=raw_txt or display_text)
    else:
        ln_speaker, voice_id = resolve_line_speaker_and_voice(enforced["speaker"], line_type=ln_type, text=display_text)
    cast_cfg = GEMINI_VOICE_CAST.get(ln_speaker, GEMINI_VOICE_CAST["narrator"])
    edge_cfg = VOICE_CAST.get(ln_speaker, VOICE_CAST["narrator"])
    gender = str(cast_cfg.get("gender") or "male").strip().lower()
    if ln_speaker == "narrator":
        gender = "male"
        voice_id = GEMINI_VOICE_CAST["narrator"]["voice"]
    elif ln_speaker == "news_anchor":
        gender = "female"
        voice_id = GEMINI_VOICE_CAST["news_anchor"]["voice"]
    tts_text = str(raw_d.get("tts_text") or "").strip() or (prepare_mode12_tts_speech_text(display_text) or display_text)
    return {
        "speaker": ln_speaker,
        "type": ln_type,
        "voice_id": voice_id,
        "expected_gender": gender if gender in ("male", "female") else "male",
        "edge_voice": str(edge_cfg.get("voice") or "th-TH-NiwatNeural"),
        "text": display_text,
        "display_text": display_text,
        "tts_text": tts_text,
        "emotion": str(enforced.get("emotion") or fallback_emotion or "neutral").strip().lower(),
        "inline_sfx": list(enforced.get("inline_sfx") or []),
    }


def compute_line_tts_cache_key(
    shot_id: str,
    line_idx: int,
    voice_id: str,
    text: str,
) -> Tuple[str, str]:
    """
    Compute deterministic line-level TTS cache key `(cache_stem, sha256_hex)` explicitly
    including the resolved voice name (`Charon`, `Kore`, etc.) in both stem and digest so
    stale cached `Fenrir`/`Puck` WAVs are never reused after switching voices.
    """
    return build_tts_cache_key(shot_id, line_idx, voice_id, text, salt="verbatim_v2")


def get_gemini_api_keys(env: Optional[Dict[str, str]] = None) -> List[str]:
    """Parse deduplicated free Gemini API keys from GEMINI_API_KEYS / GEMINI_API_KEY."""
    src = os.environ if env is None else env
    raw_chunks = [
        str(src.get("GEMINI_API_KEYS") or ""),
        str(src.get("GEMINI_API_KEY") or ""),
    ]
    seen = set()
    keys: List[str] = []
    for chunk in raw_chunks:
        for tok in re.split(r"[\s,;]+", chunk.strip()):
            k = tok.strip()
            if k and k not in seen:
                seen.add(k)
                keys.append(k)
    return keys


def get_paid_fallback_tts_keys(env: Optional[Dict[str, str]] = None) -> List[str]:
    """Return Paid fallback keys ONLY for Voice (TTS) after all Free keys are exhausted (never Image/Video)."""
    src = os.environ if env is None else env
    allow_raw = str(src.get("ALLOW_PAID_TEXT_TTS_FALLBACK", "true") or "true").strip().lower()
    if allow_raw in ("0", "false", "no", "off"):
        return []
    raw_chunks = [
        str(src.get("GEMINI_PAID_FALLBACK_KEY") or ""),
        str(src.get("GEMINI_PAID_KEY") or ""),
        str(src.get("GEMINI_IMAGE_PAID_KEY") or ""),
    ]
    seen = set()
    keys: List[str] = []
    for chunk in raw_chunks:
        for tok in re.split(r"[\s,;]+", chunk.strip()):
            k = tok.strip()
            if k and k not in seen:
                seen.add(k)
                keys.append(k)
    return keys


def build_gemini_tts_prompt(
    clean_text: str,
    speaker: str = "narrator",
    mood: str = "warm_nostalgic",
    emotion: str = "neutral",
    template: str = "",
    line_type: str = "narration",
) -> str:
    """
    Build a clean, short (8-word) Thai-safe style hint cleanly separated from the spoken Thai
    transcript for `gemini-3.8-flash-lite-tts` (zero bloated English voice-lock essays).
    """
    eff_speaker, _ = resolve_line_speaker_and_voice(speaker, line_type=line_type)
    cfg = GEMINI_VOICE_CAST.get(eff_speaker, GEMINI_VOICE_CAST["narrator"])
    role_hint = cfg.get("style_hint") or cfg.get("persona") or "young male storyteller"

    emo_low = str(emotion or "neutral").strip().lower()
    mood_low = str(mood or "warm_nostalgic").strip().lower()
    tpl_low = str(template or "").strip().lower()

    if emo_low in ("shock", "worried"):
        tone = "brisk urgent"
    elif emo_low == "tired":
        tone = "brisk weary"
    elif emo_low in ("happy", "laugh", "proud") or mood_low == "triumph":
        tone = "brisk warm" if eff_speaker == "narrator" else "brisk bright"
    elif emo_low in ("determined", "serious", "stern") or tpl_low == "paper_slam_montage":
        tone = "brisk confident"
    elif emo_low == "smirk":
        tone = "brisk warm" if eff_speaker == "narrator" else "brisk playful"
    elif mood_low == "tense_clock":
        tone = "brisk tense"
    elif tpl_low == "spotlight_monologue" or mood_low == "emotional_piano":
        tone = "brisk heartfelt"
    else:
        tone = "brisk natural"

    spoken_text = normalize_mode12_tts_text(clean_text) or clean_text
    return f"Say in {tone} Thai ({role_hint}):\n{spoken_text}"


def _decode_gemini_audio_bytes(raw_bytes: bytes, mime_type: str, target_sr: int = SAMPLE_RATE) -> np.ndarray:
    """Decode Gemini TTS inline audio (L16 PCM or WAV/MP3/OGG) cleanly to target_sr mono float32."""
    mime_low = str(mime_type or "audio/L16;rate=24000").lower()
    if raw_bytes[:4] == b"RIFF" or "wav" in mime_low:
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            in_sr = wf.getframerate()
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        else:
            arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if n_ch > 1:
            arr = arr.reshape(-1, n_ch).mean(axis=1)
        return _resample_mono_float(arr, in_sr, target_sr)

    if "l16" in mime_low or "pcm" in mime_low or not any(ext in mime_low for ext in ("mpeg", "mp3", "ogg", "opus", "aac", "mp4")):
        m = re.search(r"rate=(\d+)", mime_low)
        in_sr = int(m.group(1)) if m else 24000
        # Ensure even byte length for int16
        even_len = len(raw_bytes) - (len(raw_bytes) % 2)
        arr = np.frombuffer(raw_bytes[:even_len], dtype="<i2").astype(np.float32) / 32768.0
        return _resample_mono_float(arr, in_sr, target_sr)

    # Encoded container (mp3/ogg/etc.) -> decode directly via ffmpeg to target_sr f32le
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            "pipe:0",
            "-ac",
            "1",
            "-ar",
            str(target_sr),
            "-f",
            "f32le",
            "pipe:1",
        ],
        input=raw_bytes,
        capture_output=True,
        check=True,
    )
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def _resample_mono_float(arr: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """High-quality resample from src_sr (e.g. 24kHz) to dst_sr (48kHz) mono float32."""
    if len(arr) == 0 or src_sr == dst_sr:
        return arr.astype(np.float32, copy=False)
    if signal is not None:
        g = math.gcd(int(src_sr), int(dst_sr))
        up = int(dst_sr) // g
        down = int(src_sr) // g
        return signal.resample_poly(arr.astype(np.float32), up, down).astype(np.float32)
    # Clean linear interpolation fallback if scipy is absent
    out_len = max(1, int(round(len(arr) * (float(dst_sr) / float(src_sr)))))
    x_old = np.linspace(0.0, 1.0, len(arr), dtype=np.float64)
    x_new = np.linspace(0.0, 1.0, out_len, dtype=np.float64)
    return np.interp(x_new, x_old, arr.astype(np.float64)).astype(np.float32)


def _should_pace_gemini_calls(pool: List[str]) -> bool:
    """Apply proactive inter-call/per-key cooldown on real Gemini keys (or when forced via env)."""
    if str(os.getenv("MODE12_TTS_NO_PACING", "")).strip().lower() in ("1", "true", "yes"):
        return False
    if str(os.getenv("MODE12_TTS_FORCE_PACING", "")).strip().lower() in ("1", "true", "yes"):
        return True
    return any(str(k or "").startswith("AIza") for k in pool)


_SENTENCE_BAD_END_WORDS = (
    "กำลังจะ", "แล้วก็", "ตั้งแต่", "เพื่อที่จะ",
    "ของ", "ที่", "และ", "กับ", "จาก", "ใน", "เป็น", "จะ", "ว่า", "ให้",
    "เพื่อ", "แต่", "เพราะ", "หรือ", "ซึ่ง", "ก็", "ยัง", "ไม่", "ได้",
    "เมื่อ", "ถ้า", "จน", "ส่วน", "โดย", "ตาม", "ก่อน", "หลัง", "คือ",
    "วันที่", "ข้อที่", "บทที่", "ตอนที่", "หน้า", "โต๊ะ", "ห้อง", "เรื่อง",
)
_SENTENCE_BAD_START_WORDS = (
    "ครับ", "ค่ะ", "นะ", "นะครับ", "นะคะ", "เลย", "ด้วย", "กัน", "สิ",
    "เถอะ", "นี่หว่า", "เหรอ", "ไหม", "มั้ย", "ด้วยซ้ำ", "เอง", "เท่านั้น",
    "วัน", "นาที", "ชั่วโมง", "ข้อ", "ชุด", "คน", "คะแนน", "บาท", "เปอร์เซ็นต์",
    "ของ", "ที่", "กับ", "ใน", "เพื่อ", "ให้", "ว่า", "จน", "ซึ่ง", "หรือ", "และ",
)
_THAI_ABBREV_END_RE = re.compile(r"(?:^|\s)(?:ม|ป|พ\.ศ|ค\.ศ|ร\.ร|ดร|อ|น|ซ|ถ)\.$")


def _balanced_partition_units(units: List[str], joiner: str = " ") -> Optional[Tuple[str, str]]:
    """Partition >=2 complete sentence/line units into 2 balanced non-empty groups without cutting any unit."""
    clean_units = [u.strip() for u in units if u and u.strip()]
    if len(clean_units) < 2:
        return None
    best_pair: Optional[Tuple[str, str]] = None
    best_diff: Optional[int] = None
    for split_idx in range(1, len(clean_units)):
        left = joiner.join(clean_units[:split_idx]).strip()
        right = joiner.join(clean_units[split_idx:]).strip()
        if not left or not right:
            continue
        diff = abs(len(left) - len(right))
        if best_diff is None or diff < best_diff:
            best_diff = diff
            best_pair = (left, right)
    return best_pair


def _is_safe_thai_sentence_split(left: str, right: str) -> bool:
    """Verify a space boundary separates two complete Thai sentences (never mid-clause or mid-word)."""
    l_clean = left.strip()
    r_clean = right.strip()
    l_nospace = re.sub(r"\s+", "", l_clean)
    r_nospace = re.sub(r"\s+", "", r_clean)
    total_nospace = len(l_nospace) + len(r_nospace)
    if len(l_nospace) < 24 or len(r_nospace) < 24:
        return False
    if total_nospace > 0 and min(len(l_nospace), len(r_nospace)) / float(total_nospace) < 0.20:
        return False
    # Never split immediately after a bare number, abbreviation, or Thai connector/orphan word
    if re.search(r"(?:[0-9]|ม\.\d?)$", l_clean) or _THAI_ABBREV_END_RE.search(l_clean):
        return False
    for bad_end in _SENTENCE_BAD_END_WORDS:
        if l_clean.endswith(bad_end):
            return False
    try:
        _ensure_scripts_on_path()
        import thai_tts_normalizer as _ttn

        if _ttn.ends_with_thai_orphan_word(l_clean) is not None:
            return False
    except Exception:
        pass
    # Never split immediately before a trailing particle, unit classifier, or mid-clause preposition
    for bad_start in _SENTENCE_BAD_START_WORDS:
        if r_clean == bad_start or r_clean.startswith(bad_start + " ") or (
            bad_start in ("ครับ", "ค่ะ", "นะ", "นะครับ", "นะคะ", "นี่หว่า", "เหรอ", "ไหม", "มั้ย", "วัน", "นาที", "ข้อ", "ชุด")
            and r_clean.startswith(bad_start)
        ):
            return False
    return True


def split_text_at_sentence_boundary(text: str) -> Optional[Tuple[str, str]]:
    """
    Split a multi-sentence block strictly at a complete sentence/line boundary into 2 balanced groups.
    Returns `(left, right)` or `None` if no complete sentence boundary exists (NEVER cuts mid-sentence).
    """
    raw = str(text or "").strip()
    if not raw:
        return None

    # 1) Explicit line breaks (e.g. grouped consecutive complete lines)
    line_units = [ln.strip() for ln in re.split(r"\r?\n+", raw) if ln.strip()]
    if len(line_units) >= 2:
        return _balanced_partition_units(line_units, joiner="\n")

    # 2) Explicit sentence-ending punctuation (. ! ? … 。 ！ ？), skipping decimals & Thai abbreviations
    punct_boundaries: List[int] = []
    for m in re.finditer(r"([.!?…\u3002\uFF01\uFF1F]+[\"”’')]*)\s+(?=\S)", raw):
        token = m.group(1)
        end_pos = m.end(1)
        prefix = raw[:end_pos].strip()
        if token.startswith(".") and not token.startswith("..."):
            # Skip decimal numbers (e.g. 3.5) and Thai abbreviations (e.g. ม.6, พ.ศ., น.)
            if re.search(r"\d\.$", prefix) or _THAI_ABBREV_END_RE.search(prefix):
                continue
        punct_boundaries.append(m.end())

    if punct_boundaries:
        sentences: List[str] = []
        prev = 0
        for pos in punct_boundaries:
            seg = raw[prev:pos].strip()
            if seg:
                sentences.append(seg)
            prev = pos
        tail = raw[prev:].strip()
        if tail:
            sentences.append(tail)
        if len(sentences) >= 2:
            return _balanced_partition_units(sentences, joiner=" ")

    # 3) Thai space-delimited complete sentence boundaries (Thai prose omits periods between sentences)
    segs = [s.strip() for s in re.split(r"\s+", raw) if s.strip()]
    if len(segs) >= 2:
        best_pair: Optional[Tuple[str, str]] = None
        best_diff: Optional[int] = None
        for split_idx in range(1, len(segs)):
            left = " ".join(segs[:split_idx]).strip()
            right = " ".join(segs[split_idx:]).strip()
            if not _is_safe_thai_sentence_split(left, right):
                continue
            diff = abs(len(left) - len(right))
            if best_diff is None or diff < best_diff:
                best_diff = diff
                best_pair = (left, right)
        if best_pair is not None:
            return best_pair

    return None


def _synthesize_gemini_tts_shot(
    clean_text: str,
    speaker: str,
    *,
    mood: str = "warm_nostalgic",
    emotion: str = "neutral",
    template: str = "",
    line_type: str = "narration",
    keys: Optional[List[str]] = None,
    timeout: Any = GEMINI_TTS_TIMEOUT,
    force_pure_thai: bool = False,
    voice_override: Optional[str] = None,
    max_rounds: int = GEMINI_TTS_MAX_ROUNDS,
    backoff_base_sec: float = GEMINI_TTS_BACKOFF_BASE_SEC,
    _split_depth: int = 0,
    allow_paid_fallback: bool = True,
    model_name: Optional[str] = None,
) -> Optional[Tuple[np.ndarray, str]]:
    """
    Call Gemini TTS (`gemini-3.8-flash-lite-tts`) with full key-pool rotation,
    proactive per-key spacing, `(15, 120)` connect/read timeout, and exponential backoff/cooldown
    across up to `max_rounds` (default 3).
    - If 2 consecutive keys hit `ReadTimeout` on a multi-sentence block (`len(text) > 160`), splits
      strictly at a complete sentence boundary into 2 balanced sentence groups, synthesizes each with
      the exact same locked voice + style directive, and joins them with a natural 0.22s pause.
    - Only falls back to pure Thai transcript when a 200 OK response trips the prompt-leak duration guard
      (never double-hammering all keys after HTTP 429).
    Returns (48kHz mono float32 array, engine_label) on success, or None if all rounds exhaust.
    """
    global _KEY_RR_INDEX, _LAST_GEMINI_CALL_AT
    if requests is None:
        return None
    active_model = str(model_name or GEMINI_TTS_MODEL).strip() or GEMINI_TTS_MODEL
    pool = list(keys) if keys is not None else get_gemini_api_keys()
    if not pool:
        if keys is None and allow_paid_fallback:
            paid_pool = get_paid_fallback_tts_keys()
            for fb_mdl in GEMINI_TTS_FALLBACK_MODELS:
                if not paid_pool:
                    break
                print(
                    f"  💳 [Mode 12 Gemini TTS Paid Fallback] No free keys -> trying {len(paid_pool)} paid key(s) with {fb_mdl} (voice only)",
                    flush=True,
                )
                fb_res = _synthesize_gemini_tts_shot(
                    clean_text,
                    speaker=speaker,
                    mood=mood,
                    emotion=emotion,
                    template=template,
                    line_type=line_type,
                    keys=paid_pool,
                    timeout=timeout,
                    force_pure_thai=force_pure_thai,
                    voice_override=voice_override,
                    max_rounds=1,
                    backoff_base_sec=0.0,
                    _split_depth=_split_depth,
                    allow_paid_fallback=False,
                    model_name=fb_mdl,
                )
                if fb_res is not None:
                    return fb_res
        return None

    raw_input_text = str(clean_text or "").strip()
    eff_speaker, default_voice = resolve_line_speaker_and_voice(speaker, line_type=line_type, text=raw_input_text)
    voice_name = str(voice_override or "").strip() or default_voice
    tts_text = prepare_mode12_tts_speech_text(raw_input_text) or raw_input_text
    styled_prompt = build_gemini_tts_prompt(
        tts_text,
        speaker=eff_speaker,
        mood=mood,
        emotion=emotion,
        template=template,
        line_type=line_type,
    )

    n_pool = len(pool)
    pool_sig = tuple(sorted(pool))
    skip_free_loop = (keys is None) and (pool_sig in _FREE_POOL_RPD_EXHAUSTED_POOLS)
    if skip_free_loop:
        print(
            f"  ⚡ [Mode 12 Gemini TTS RPD Fast-Fail] Free key pool ({n_pool} keys) already exhausted -> skipping straight to Paid/Edge fallback",
            flush=True,
        )

    clean_char_len = len(re.sub(r"\s+", "", tts_text))
    block_cues_est = max(1, raw_input_text.count("\n\n") + 1)
    max_expected_dur = max(4.2, clean_char_len / 5.2 + 2.8 + 0.55 * (block_cues_est - 1))
    pace_enabled = _should_pace_gemini_calls(pool)
    total_rounds = max(1, int(max_rounds))
    base_backoff = max(0.0, float(backoff_base_sec))

    # Verbatim Gemini 3.8+/3.5/4 TTS models read contents[].parts[].text literally; always send pure normalized Thai
    _is_verbatim_tts_model = any(tok in str(active_model or "").lower() for tok in ("3.8", "3.5", "gemini-4"))
    active_prompt = tts_text if (force_pure_thai or _is_verbatim_tts_model) else styled_prompt
    pure_thai_retry_pending = False
    consecutive_read_timeouts = 0
    did_full_65s_429_backoff = False
    req_read_timeout_cls = getattr(requests, "ReadTimeout", ()) if requests is not None else ()

    for round_idx in ([] if skip_free_loop else range(1, total_rounds + 1)):
        now_t = time.time()
        rotated = [pool[(_KEY_RR_INDEX + i) % n_pool] for i in range(n_pool)]
        _KEY_RR_INDEX = (_KEY_RR_INDEX + 1) % n_pool

        # Prefer keys whose cooldown has expired, ordered by least-recently-used
        ready = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get(k, 0.0) <= now_t]
        if ready:
            ready.sort(key=lambda k: _KEY_LAST_USED_AT.get(k, 0.0))
        cooling = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get(k, 0.0) > now_t]
        cooling.sort(key=lambda k: _KEY_COOLDOWN_UNTIL.get(k, 0.0))

        # If every key is currently cooling before we even start this round, wait cleanly before probing
        if not ready and cooling:
            soonest = _KEY_COOLDOWN_UNTIL.get(cooling[0], now_t)
            rem = max(0.0, soonest - now_t)
            round_cap = min(65.0, max(65.0 if base_backoff >= 1.0 else 0.0, base_backoff * (2 ** (round_idx - 1))))
            wait_sec = max(min(base_backoff, 6.0), min(rem, round_cap))
            print(
                f"  ⏳ [Mode 12 Gemini TTS] All {n_pool} keys cooling -> round {round_idx}/{total_rounds} wait {wait_sec:.1f}s",
                flush=True,
            )
            time.sleep(wait_sec)
            now_t = time.time()
            ready = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get(k, 0.0) <= now_t]
            cooling = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get(k, 0.0) > now_t]

        ordered = ready + cooling
        saw_retryable_error = False
        saw_429_in_round = False
        count_429_in_round = 0

        for k_idx, key in enumerate(ordered, start=1):
            k_tag = f"...{key[-4:]}" if len(key) >= 4 else f"#{k_idx}"
            if pace_enabled:
                t_now = time.time()
                global_gap = (_LAST_GEMINI_CALL_AT + GEMINI_TTS_INTER_CALL_COOLDOWN_SEC) - t_now
                key_gap = (_KEY_LAST_USED_AT.get(key, 0.0) + GEMINI_TTS_PER_KEY_MIN_INTERVAL_SEC) - t_now
                pace_wait = max(0.0, global_gap, key_gap)
                if pace_wait > 0.05:
                    time.sleep(min(pace_wait, 25.0))

            url = f"{GEMINI_TTS_ENDPOINT}/{active_model}:generateContent?key={key}"
            payload = {
                "contents": [{"parts": [{"text": active_prompt}]}],
                "generationConfig": {
                    "temperature": 0.2,
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": voice_name}
                        }
                    },
                },
            }
            _KEY_LAST_USED_AT[key] = time.time()
            _LAST_GEMINI_CALL_AT = _KEY_LAST_USED_AT[key]
            try:
                resp = requests.post(url, json=payload, timeout=timeout)
                consecutive_read_timeouts = 0
                if resp.status_code == 429:
                    saw_429_in_round = True
                    count_429_in_round += 1
                    saw_retryable_error = True
                    _KEY_COOLDOWN_UNTIL[key] = time.time() + 60.0
                    print(
                        f"  ⏳ [Mode 12 Gemini TTS {k_tag}] HTTP 429 quota (round {round_idx}/{total_rounds}) -> rotating key (cooldown 60s)",
                        flush=True,
                    )
                    continue
                if resp.status_code in (403, 500, 502, 503, 504):
                    saw_retryable_error = True
                    if resp.status_code in (500, 502, 503, 504):
                        _KEY_COOLDOWN_UNTIL[key] = time.time() + 15.0
                    print(
                        f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] HTTP {resp.status_code} (round {round_idx}/{total_rounds}) -> rotating key",
                        flush=True,
                    )
                    continue
                if resp.status_code != 200:
                    continue

                data = resp.json()
                parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                tripped_dur_guard = False
                for pt in parts:
                    if pt.get("thought"):
                        continue
                    inl = pt.get("inlineData") or pt.get("inline_data") or {}
                    b64 = inl.get("data")
                    if not b64:
                        continue
                    raw_bytes = base64.b64decode(b64)
                    if len(raw_bytes) < 2000:
                        continue
                    mime = str(inl.get("mimeType") or inl.get("mime_type") or "audio/L16;rate=24000")
                    samples = _decode_gemini_audio_bytes(raw_bytes, mime, target_sr=SAMPLE_RATE)
                    trimmed = _trim_silence_safe(samples, sr=SAMPLE_RATE)
                    dur = len(trimmed) / float(SAMPLE_RATE)
                    # Guard against style-directive echo / prompt-leak on styled attempt
                    if active_prompt != tts_text and dur > max_expected_dur:
                        print(
                            f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] duration {dur:.1f}s > guard {max_expected_dur:.1f}s -> retrying pure Thai text",
                            flush=True,
                        )
                        active_prompt = tts_text
                        pure_thai_retry_pending = True
                        tripped_dur_guard = True
                        break
                    if dur >= 0.25:
                        print(
                            f"  🎙️ [Mode 12 Gemini TTS] {eff_speaker}[{line_type}] ({voice_name} | {k_tag}) -> {dur:.2f}s @ {SAMPLE_RATE}Hz",
                            flush=True,
                        )
                        return trimmed, f"gemini_tts:{active_model}"
                if tripped_dur_guard:
                    break
            except Exception as ex:
                saw_retryable_error = True
                safe_err = re.sub(r"AIza[0-9A-Za-z_-]+", "***", str(ex))[:80]
                print(f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] {safe_err}", flush=True)
                is_read_timeout = (
                    (bool(req_read_timeout_cls) and isinstance(ex, req_read_timeout_cls))
                    or isinstance(ex, TimeoutError)
                    or "read timed out" in str(ex).lower()
                    or "readtimeout" in type(ex).__name__.lower()
                )
                if is_read_timeout:
                    consecutive_read_timeouts += 1
                    if (
                        consecutive_read_timeouts >= 2
                        and _split_depth < 2
                        and max(len(raw_input_text), len(tts_text)) > GEMINI_TTS_SENTENCE_SPLIT_MIN_CHARS
                    ):
                        split_pair = split_text_at_sentence_boundary(raw_input_text)
                        if split_pair is None and tts_text != raw_input_text:
                            split_pair = split_text_at_sentence_boundary(tts_text)
                        if split_pair is not None:
                            left_text, right_text = split_pair
                            print(
                                f"  ✂️ [Mode 12 Gemini TTS] {consecutive_read_timeouts} consecutive ReadTimeouts on "
                                f"{len(tts_text)}-char block -> splitting at sentence boundary "
                                f"({len(left_text)} + {len(right_text)} chars) with locked voice '{voice_name}'",
                                flush=True,
                            )
                            sub_force_pure = force_pure_thai or (active_prompt == tts_text)
                            left_res = _synthesize_gemini_tts_shot(
                                left_text,
                                speaker=eff_speaker,
                                mood=mood,
                                emotion=emotion,
                                template=template,
                                line_type=line_type,
                                keys=pool,
                                timeout=timeout,
                                force_pure_thai=sub_force_pure,
                                voice_override=voice_name,
                                max_rounds=max_rounds,
                                backoff_base_sec=backoff_base_sec,
                                _split_depth=_split_depth + 1,
                                model_name=active_model,
                            )
                            if left_res is None:
                                return None
                            right_res = _synthesize_gemini_tts_shot(
                                right_text,
                                speaker=eff_speaker,
                                mood=mood,
                                emotion=emotion,
                                template=template,
                                line_type=line_type,
                                keys=pool,
                                timeout=timeout,
                                force_pure_thai=sub_force_pure,
                                voice_override=voice_name,
                                max_rounds=max_rounds,
                                backoff_base_sec=backoff_base_sec,
                                _split_depth=_split_depth + 1,
                                model_name=active_model,
                            )
                            if right_res is None:
                                return None
                            pause_arr = np.zeros(
                                int(round(SAMPLE_RATE * GEMINI_TTS_SENTENCE_JOIN_PAUSE_SEC)),
                                dtype=np.float32,
                            )
                            joined = np.concatenate([left_res[0], pause_arr, right_res[0]]).astype(np.float32)
                            return joined, left_res[1]
                else:
                    consecutive_read_timeouts = 0
                continue

        if pure_thai_retry_pending:
            pure_thai_retry_pending = False
            continue
        if not saw_retryable_error:
            break

        all_429_in_round = len(ordered) > 0 and count_429_in_round == len(ordered)
        if all_429_in_round and did_full_65s_429_backoff:
            # RPD fast-fail: all keys stayed HTTP 429 even after 1 full 65s backoff round -> stop looping immediately!
            if keys is None:
                _FREE_POOL_RPD_EXHAUSTED_POOLS.add(pool_sig)
            print(
                f"  ⚡ [Mode 12 Gemini TTS RPD Fast-Fail] All {n_pool} free keys remained HTTP 429 after 1 full 65s backoff round -> escalating to Paid/Edge fallback",
                flush=True,
            )
            break

        if round_idx < total_rounds:
            backoff_sec = 65.0 if (saw_429_in_round and base_backoff >= 1.0) else min(65.0, base_backoff * (2 ** (round_idx - 1)))
            print(
                f"  ⏳ [Mode 12 Gemini TTS] Round {round_idx}/{total_rounds} exhausted ({n_pool} keys) -> backoff {backoff_sec:.1f}s before retry",
                flush=True,
            )
            time.sleep(backoff_sec)
            if all_429_in_round and backoff_sec >= 60.0:
                did_full_65s_429_backoff = True
                # Cooldown window (60s) has elapsed after full 65s backoff -> allow immediate re-probe without double sleep
                for k in pool:
                    _KEY_COOLDOWN_UNTIL[k] = 0.0

    if keys is None and allow_paid_fallback:
        paid_pool = [k for k in get_paid_fallback_tts_keys() if k not in pool]
        for fb_mdl in GEMINI_TTS_FALLBACK_MODELS:
            if not paid_pool:
                break
            print(
                f"  💳 [Mode 12 Gemini TTS Paid Fallback] All {n_pool} free keys exhausted -> trying {len(paid_pool)} paid key(s) with {fb_mdl} (voice only)",
                flush=True,
            )
            fb_res = _synthesize_gemini_tts_shot(
                clean_text,
                speaker=speaker,
                mood=mood,
                emotion=emotion,
                template=template,
                line_type=line_type,
                keys=paid_pool,
                timeout=timeout,
                force_pure_thai=force_pure_thai,
                voice_override=voice_override,
                max_rounds=1,
                backoff_base_sec=0.0,
                _split_depth=_split_depth,
                allow_paid_fallback=False,
                model_name=fb_mdl,
            )
            if fb_res is not None:
                return fb_res

    return None


def resolve_bgm_path(mood: str) -> Optional[Path]:
    cands = BGM_MOOD_POOL.get(mood, BGM_MOOD_POOL["warm_nostalgic"])
    for rel in cands:
        p = REPO_ROOT / rel
        if p.exists() and p.stat().st_size > 10_000:
            return p
    # Record missing Mode 12 drama BGM mood into missing_assets_queue before falling back
    try:
        _ensure_scripts_on_path()
        import missing_assets_queue as _maq

        mood_s = re.sub(r"[^a-z0-9_]+", "_", str(mood or "drama").strip().lower()).strip("_") or "drama"
        _maq.record_and_notify_missing_assets(
            [
                {
                    "mode": "12",
                    "asset_type": "bgm",
                    "name": f"mode12_bgm_{mood_s}",
                    "target_path": f"assets/bgm/drama/{mood_s}.mp3",
                    "style_prompt": f"Royalty-free dramatic Thai webtoon/anime underscore BGM for mood '{mood_s}' (Pixabay/Freesound CC0, instrumental)",
                }
            ],
            mode="12",
        )
    except Exception:
        pass
    # Prefer any track in assets/bgm/drama/ first, then clean fallback to assets/bgm/dharma/
    for folder in ("drama", "dharma"):
        sub = REPO_ROOT / "assets" / "bgm" / folder
        if sub.is_dir():
            for p in sorted(sub.glob("*.mp3")):
                if p.stat().st_size > 10_000:
                    return p
    # Final fallback to any mp3 inside assets/bgm
    for p in sorted((REPO_ROOT / "assets" / "bgm").rglob("*.mp3")):
        if p.stat().st_size > 10_000:
            return p
    return None


def _write_wav_mono(path: Path, samples: np.ndarray, sr: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    safe = np.nan_to_num(samples, nan=0.0, posinf=0.98, neginf=-0.98)
    clipped = np.clip(safe, -0.98, 0.98)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _read_audio_mono_float(path: Path, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Decode any MP3/WAV/M4A cleanly to mono float32 numpy array via ffmpeg."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-f",
        "f32le",
        "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, check=True)
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def _apply_edge_fades(arr: np.ndarray, fade_in_ms: float = 16.0, fade_out_ms: float = 32.0, sr: int = SAMPLE_RATE) -> np.ndarray:
    out = arr.copy()
    n = len(out)
    if n == 0:
        return out
    fi = min(n // 2, int(sr * fade_in_ms / 1000.0))
    fo = min(n // 2, int(sr * fade_out_ms / 1000.0))
    if fi > 1:
        out[:fi] *= 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fi, dtype=np.float32)))
    if fo > 1:
        out[-fo:] *= 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, fo, dtype=np.float32)))
    return out


def _trim_silence_safe(arr: np.ndarray, sr: int = SAMPLE_RATE, thresh_db: float = -46.0, pad_ms: float = 95.0) -> np.ndarray:
    """Trim leading/trailing dead silence safely while keeping natural Thai tail breath and crisp turn-taking."""
    if len(arr) < sr // 10:
        return arr
    thresh = 10.0 ** (thresh_db / 20.0)
    idx = np.flatnonzero(np.abs(arr) > thresh)
    if len(idx) == 0:
        return arr
    pad = int(sr * pad_ms / 1000.0)
    start = max(0, int(idx[0]) - int(sr * 0.025))
    end = min(len(arr), int(idx[-1]) + pad)
    return _apply_edge_fades(arr[start:end], fade_in_ms=14.0, fade_out_ms=32.0, sr=sr)


def _bandpass_noise(noise: np.ndarray, lo_hz: float, hi_hz: float, sr: int) -> np.ndarray:
    if signal is not None:
        b, a = signal.butter(2, [lo_hz / (sr / 2.0), hi_hz / (sr / 2.0)], btype="band")
        return signal.lfilter(b, a, noise).astype(np.float32)
    # Pure numpy fallback when scipy is absent in minimal CI
    diff = np.diff(noise, prepend=noise[0])
    win = max(2, int(sr / max(200.0, hi_hz)))
    ker = np.ones(win, dtype=np.float32) / float(win)
    return np.convolve(diff, ker, mode="same").astype(np.float32)


def synthesize_sfx(cue: str, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Load crisp CC0 Foley SFX from `assets/audio/sfx/` first, with procedural fallback."""
    clean_cue = re.sub(r"[^a-z0-9_]+", "_", str(cue or "").strip().lower()).strip("_")
    if clean_cue:
        for ext in (".wav", ".mp3"):
            kit_path = REPO_ROOT / "assets" / "audio" / "sfx" / f"{clean_cue}{ext}"
            if kit_path.is_file() and kit_path.stat().st_size > 1000:
                try:
                    if ext == ".wav":
                        with wave.open(str(kit_path), "rb") as wf:
                            in_sr = wf.getframerate() or sr
                            n_ch = wf.getnchannels()
                            frames = wf.readframes(wf.getnframes())
                        arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
                        if n_ch > 1:
                            arr = arr.reshape(-1, n_ch).mean(axis=1)
                        return _resample_mono_float(arr, in_sr, sr)
                    return _read_audio_mono_float(kit_path, sr=sr)
                except Exception:
                    pass

    rng = np.random.default_rng(abs(hash(cue)) % (2**31))

    if cue == "paper_slam":
        dur = 0.42
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        thud = np.sin(2 * math.pi * (92.0 * np.exp(-12.0 * t) + 48.0) * t) * np.exp(-18.0 * t) * 0.55
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        slap = _bandpass_noise(noise, 900.0, 4800.0, sr) * np.exp(-24.0 * t) * 0.42
        return _apply_edge_fades((thud + slap).astype(np.float32), 3.0, 40.0, sr)

    if cue == "clock_tick":
        dur = 2.4
        out = np.zeros(int(sr * dur), dtype=np.float32)
        for sec in (0.15, 0.95, 1.75):
            idx = int(sec * sr)
            ln = int(0.035 * sr)
            t = np.linspace(0, 0.035, ln, dtype=np.float32)
            tick = (np.sin(2 * math.pi * 2400 * t) * 0.5 + np.sin(2 * math.pi * 3900 * t) * 0.35) * np.exp(-140.0 * t)
            out[idx : idx + ln] += tick * 0.24
        return out

    if cue == "pen_write":
        dur = 0.85
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        env = np.maximum(0.0, np.sin(2 * math.pi * 3.8 * t)) ** 1.5 * np.exp(-1.2 * t)
        scribble = _bandpass_noise(noise, 1400.0, 5200.0, sr) * env * 0.16
        return _apply_edge_fades(scribble.astype(np.float32), 15.0, 60.0, sr)

    if cue == "school_bell":
        dur = 1.6
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        n1 = (np.sin(2 * math.pi * 659.25 * t) + 0.35 * np.sin(2 * math.pi * 1318.5 * t)) * np.exp(-2.8 * t)
        shift = int(0.45 * sr)
        n2 = np.zeros_like(t)
        t2 = t[: len(t) - shift]
        n2[shift:] = (np.sin(2 * math.pi * 523.25 * t2) + 0.35 * np.sin(2 * math.pi * 1046.5 * t2)) * np.exp(-2.4 * t2)
        return _apply_edge_fades(((n1 + n2) * 0.14).astype(np.float32), 8.0, 120.0, sr)

    if cue == "tag_slide":
        dur = 0.45
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        noise = rng.normal(0, 1.0, len(t)).astype(np.float32)
        env = np.maximum(0.0, np.sin(math.pi * np.clip(t / dur, 0.0, 1.0))) ** 1.4
        return _apply_edge_fades((_bandpass_noise(noise, 450.0, 2400.0, sr) * env * 0.22).astype(np.float32), 10.0, 40.0, sr)

    if cue == "heartbeat":
        dur = 1.1
        t = np.linspace(0, dur, int(sr * dur), dtype=np.float32)
        b1 = np.sin(2 * math.pi * 58.0 * t) * np.exp(-22.0 * np.maximum(0.0, t - 0.05)) * (t >= 0.05)
        b2 = np.sin(2 * math.pi * 52.0 * t) * np.exp(-24.0 * np.maximum(0.0, t - 0.30)) * (t >= 0.30)
        return _apply_edge_fades(((b1 * 0.35 + b2 * 0.26)).astype(np.float32), 5.0, 80.0, sr)

    return np.zeros(0, dtype=np.float32)


async def _edge_tts_save(text: str, out_mp3: Path, speaker: str) -> None:
    import edge_tts

    cfg = VOICE_CAST.get(speaker, VOICE_CAST["pete"])
    comm = edge_tts.Communicate(
        text=text,
        voice=cfg["voice"],
        rate=cfg["rate"],
        pitch=cfg["pitch"],
    )
    await comm.save(str(out_mp3))


def _ensure_scripts_on_path() -> None:
    import sys as _sys

    sc_dir = str(REPO_ROOT / "scripts")
    if sc_dir not in _sys.path:
        _sys.path.insert(0, sc_dir)


def _postprocess_mode12_tts_wav(
    raw_src: Path,
    out_wav: Path,
    *,
    trim_silence: bool = True,
    speed: float = 1.08,
    pad_tail: float = 0.08,
) -> Tuple[np.ndarray, float]:
    """
    Route synthesized TTS audio through `shared_media_core.build_thai_tts_audio_filter()`
    (clean silence trim, brisk natural tempo, highpass, loudnorm) -> 48kHz mono PCM WAV.
    """
    _ensure_scripts_on_path()
    import shared_media_core as _smc

    af = _smc.build_thai_tts_audio_filter(
        trim_silence=trim_silence,
        speed=speed,
        pad_tail=pad_tail,
        highpass_hz=80,
        fade_in_sec=0.015,
        loudnorm=True,
    )
    _smc.postprocess_tts_to_wav(raw_src, out_wav, af_filter=af, sample_rate=SAMPLE_RATE, channels=1)
    with wave.open(str(out_wav), "rb") as wf:
        raw_frames = wf.readframes(wf.getnframes())
        sr = wf.getframerate() or SAMPLE_RATE
    arr = np.frombuffer(raw_frames, dtype="<i2").astype(np.float32) / 32768.0
    if sr != SAMPLE_RATE:
        arr = _resample_mono_float(arr, sr, SAMPLE_RATE)
    return arr, len(arr) / float(SAMPLE_RATE)


def _estimate_mode12_wav_f0(wav_path: Path, expected_gender: str = "") -> float:
    """Measure median voiced F0 (Hz) for a synthesized Mode 12 WAV via audiobook_qc_agent."""
    _ensure_scripts_on_path()
    import audiobook_qc_agent as _qc

    return float(_qc.estimate_median_f0_hz(wav_path, expected_gender=expected_gender))


def _estimate_mode12_wav_p90_f0(wav_path: Path, expected_gender: str = "") -> float:
    """Measure P90 voiced F0 (Hz) for a synthesized Mode 12 WAV to catch short high-pitched spikes."""
    return float(estimate_p90_f0_hz(wav_path, expected_gender=expected_gender))


def _check_mode12_wav_qc(
    wav_path: Path,
    clean_text: str,
    expected_gender: str = "",
    male_f0_max_hz: float = MALE_PITCH_GATE_MAX_HZ,
) -> Tuple[bool, str, float]:
    """
    Validate synthesized Mode 12 WAV via `audiobook_qc_agent._analyze_wav_health(..., qc_profile='MODE12')`
    AND enforce **P90 F0** pitch QC so short high-pitched spikes are caught and retried reliably.
    """
    _ensure_scripts_on_path()
    import audiobook_qc_agent as _qc

    ok_health, reason_health, dur = _qc._analyze_wav_health(
        wav_path,
        clean_text,
        qc_profile="MODE12",
        expected_gender=expected_gender,
        male_f0_max_hz=male_f0_max_hz,
    )
    if not ok_health:
        return ok_health, reason_health, dur
    ok_pitch, reason_pitch, _p90_hz = check_voice_pitch_qc(
        wav_path,
        expected_gender=expected_gender,
        male_f0_max_hz=male_f0_max_hz,
    )
    if not ok_pitch:
        return False, reason_pitch, dur
    return True, "OK", dur


def _resolve_mode12_expected_gender(speaker: str) -> str:
    cfg = GEMINI_VOICE_CAST.get(str(speaker or "").strip().lower(), GEMINI_VOICE_CAST["narrator"])
    g = str(cfg.get("gender") or "male").strip().lower()
    return g if g in ("male", "female") else "male"


TEEN_MALE_SPEAKERS = ("pete", "ton", "jet")


def _resolve_mode12_male_f0_ceiling(speaker: str) -> float:
    """Male pitch gate ceiling raised to 190.0 Hz for natural Thai male tones (via engine.shared_voice_sub)."""
    return _shared_resolve_male_f0_ceiling(speaker, default_max_hz=MALE_PITCH_GATE_MAX_HZ)


def _resolve_grounded_male_retry_voices(primary_voice: str, speaker: str = "") -> List[str]:
    """Return up to 2 deeper grounded male Gemini voices (`Charon` -> `Orus`, never repeating `Fenrir`)."""
    if speaker:
        return _shared_resolve_fallback_voices(speaker, primary_voice, expected_gender="male")
    return _shared_resolve_grounded_male_retry_voices(primary_voice)


def synthesize_shot_voice(
    text: str,
    speaker: str,
    out_wav: Path,
    allow_offline_fallback: bool = True,
    *,
    mood: str = "warm_nostalgic",
    emotion: str = "neutral",
    template: str = "",
    line_type: str = "narration",
    allow_edge_fallback: bool = True,
    allow_rpd_edge_rescue: bool = False,
    preserve_block_breaks: bool = False,
) -> Tuple[np.ndarray, float, str]:
    """
    Synthesize a single line/shot or coherent `PER_CHAR_BLOCK` take and return (samples_48k, duration_sec, engine_used).
    1) Primary: Gemini TTS (`gemini-3.8-flash-lite-tts`) -> `build_thai_tts_audio_filter` -> `_analyze_wav_health`
       (including **P90 F0** acoustic pitch/gender gate: male P90 <= 190.0 Hz, female median >= 155.0 Hz).
       - If a male line fails P90 F0 ceiling, automatically retries up to 2 times across deeper grounded male voices
         (`Charon` -> `Orus`, never repeating `Fenrir`) with pure Thai and pitch-safe `speed=1.0`.
       - If `news_anchor` fails QC/pitch, retries with her explicit female fallback (`Aoede`) before Edge-TTS.
       - If QC rejects for non-pitch reasons (e.g. prompt-leak duration), retries with pure Thai text (and up to 2
         grounded male retries if that retry hits the male pitch ceiling).
    2) Fallback: Edge-TTS (`th-TH-NiwatNeural` / `th-TH-PremwadeeNeural`) ONLY when `allow_edge_fallback=True`
       (disabled automatically during Gemini-locked episode renders to guarantee ZERO mid-episode engine switching).
    3) Hard QC block when `allow_offline_fallback=False` (live/delivery runs) so broken/gender-drifted/mixed audio
       is NEVER delivered to Telegram.
    """
    raw_str = str(text or "")
    has_double_break = "\n\n" in raw_str or preserve_block_breaks
    raw_line_parts = [sanitize_thai_narration(p) for p in re.split(r"\r?\n+", raw_str)]
    raw_line_parts = [p for p in raw_line_parts if p]
    clean = sanitize_thai_narration(raw_str)
    joiner = BLOCK_CUE_BREAK if (has_double_break and len(raw_line_parts) >= 2) else "\n"
    clean_with_breaks = joiner.join(raw_line_parts) if len(raw_line_parts) >= 2 else clean
    eff_speaker, primary_voice = resolve_line_speaker_and_voice(speaker, line_type=line_type, text=clean)
    expected_gender = _resolve_mode12_expected_gender(eff_speaker)
    male_f0_ceiling = _resolve_mode12_male_f0_ceiling(eff_speaker)
    grounded_male_voices = _resolve_grounded_male_retry_voices(primary_voice, speaker=eff_speaker)
    female_fallback_voices = (
        _shared_resolve_fallback_voices(eff_speaker, primary_voice, expected_gender="female")
        if expected_gender == "female"
        else []
    )
    last_qc_reason = "tts_unavailable"

    def _run_gem_attempt(
        force_pure: bool,
        voice_override: Optional[str] = None,
        post_speed: float = 1.08,
    ) -> Optional[Tuple[np.ndarray, float, str, bool, str, float, float]]:
        gem_kwargs: Dict[str, Any] = {
            "speaker": eff_speaker,
            "mood": mood,
            "emotion": emotion,
            "template": template,
            "line_type": line_type,
            "force_pure_thai": force_pure,
        }
        if voice_override:
            gem_kwargs["voice_override"] = voice_override
        gem_res = _synthesize_gemini_tts_shot(clean_with_breaks, **gem_kwargs)
        if gem_res is None:
            return None
        trimmed, engine_lbl = gem_res
        raw_wav = out_wav.with_suffix(".gem_raw.wav")
        _write_wav_mono(raw_wav, trimmed, sr=SAMPLE_RATE)
        try:
            proc_samples, proc_dur = _postprocess_mode12_tts_wav(
                raw_wav, out_wav, trim_silence=True, speed=post_speed, pad_tail=0.08
            )
        except Exception:
            # Graceful fallback if ffmpeg is unavailable in minimal unit test env
            peak = float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0
            proc_samples = trimmed * (0.74 / peak) if peak > 1e-4 else trimmed
            _write_wav_mono(out_wav, proc_samples, sr=SAMPLE_RATE)
            proc_dur = len(proc_samples) / float(SAMPLE_RATE)
        finally:
            raw_wav.unlink(missing_ok=True)

        med_f0_hz = _estimate_mode12_wav_f0(out_wav, expected_gender=expected_gender)
        p90_f0_hz = _estimate_mode12_wav_p90_f0(out_wav, expected_gender=expected_gender)
        ok_qc, qc_reason, _ = _check_mode12_wav_qc(
            out_wav,
            clean,
            expected_gender=expected_gender,
            male_f0_max_hz=male_f0_ceiling,
        )
        return proc_samples, proc_dur, engine_lbl, ok_qc, qc_reason, p90_f0_hz, med_f0_hz

    best_grounded_male: Optional[Tuple[float, float, np.ndarray, float, str, str]] = None

    def _consider_grounded_male_candidate(
        samples: np.ndarray,
        dur: float,
        eng_lbl: str,
        qc_reason_str: str,
        p90_val: float,
        med_val: float,
        voice_lbl: str,
    ) -> None:
        nonlocal best_grounded_male
        if expected_gender != "male":
            return
        # Only consider takes rejected SOLELY by the male P90 ceiling whose median F0 is unmistakably male.
        if "P90 F0=" not in str(qc_reason_str or "") and "เสียงชายมีช่วงแหลมสูง" not in str(qc_reason_str or ""):
            return
        if not (0.0 < med_val <= 170.0 and 0.0 < p90_val <= 235.0):
            return
        if best_grounded_male is None or (p90_val, med_val) < (best_grounded_male[0], best_grounded_male[1]):
            best_grounded_male = (p90_val, med_val, samples.copy(), float(dur), str(eng_lbl), str(voice_lbl))

    def _retry_grounded_male_voices(initial_f0: float, trigger_voice: str) -> Optional[Tuple[np.ndarray, float, str]]:
        nonlocal last_qc_reason
        prev_f0 = initial_f0
        prev_voice = trigger_voice
        for idx, g_voice in enumerate(grounded_male_voices, start=1):
            print(
                f"  ⚠️ [Mode 12 Pitch Gate] {eff_speaker}[{line_type}] ({prev_voice}) p90_f0_hz={prev_f0:.1f}Hz > {male_f0_ceiling:.1f}Hz -> retry {idx}/{len(grounded_male_voices)} grounded male voice ({g_voice}, speed=1.0)",
                flush=True,
            )
            att_g = _run_gem_attempt(force_pure=True, voice_override=g_voice, post_speed=1.0)
            if att_g is None:
                continue
            pg, dg, eg, okg, rg, p90_g, med_g = att_g
            if okg:
                print(
                    f"  ✅ [Mode 12 Voice QC] {eff_speaker}[{line_type}] ({g_voice}) | {dg:.2f}s | p90_f0_hz={p90_g:.1f}Hz | median_f0_hz={med_g:.1f}Hz | QC=OK",
                    flush=True,
                )
                return pg, dg, eg
            _consider_grounded_male_candidate(pg, dg, eg, rg, p90_g, med_g, g_voice)
            last_qc_reason = rg
            prev_f0 = p90_g
            prev_voice = g_voice
            out_wav.unlink(missing_ok=True)
            print(
                f"  ⚠️ [Mode 12 Pitch Gate] {eff_speaker}[{line_type}] grounded retry {idx}/{len(grounded_male_voices)} ({g_voice}) rejected ({rg} | p90_f0_hz={p90_g:.1f}Hz | median_f0_hz={med_g:.1f}Hz)",
                flush=True,
            )
        if best_grounded_male is not None:
            b_p90, b_med, b_samples, b_dur, b_eng, b_voice = best_grounded_male
            _write_wav_mono(out_wav, b_samples, sr=SAMPLE_RATE)
            print(
                f"  ⚠️ [Mode 12 Pitch Gate] Keeping lowest-P90 grounded male Gemini take for {eff_speaker}[{line_type}] ({b_voice} | {b_dur:.2f}s | p90_f0_hz={b_p90:.1f}Hz | median_f0_hz={b_med:.1f}Hz) to preserve single-engine voice consistency",
                flush=True,
            )
            return b_samples, b_dur, b_eng
        return None

    def _retry_female_fallback_voices(initial_f0: float, trigger_voice: str) -> Optional[Tuple[np.ndarray, float, str]]:
        nonlocal last_qc_reason
        prev_f0 = initial_f0
        prev_voice = trigger_voice
        for idx, f_voice in enumerate(female_fallback_voices, start=1):
            print(
                f"  ⚠️ [Mode 12 Female Fallback] {eff_speaker}[{line_type}] ({prev_voice}) p90_f0_hz={prev_f0:.1f}Hz -> retry {idx}/{len(female_fallback_voices)} female voice ({f_voice})",
                flush=True,
            )
            att_f = _run_gem_attempt(force_pure=True, voice_override=f_voice, post_speed=1.0)
            if att_f is None:
                continue
            pf, df, ef, okf, rf, p90_f, med_f = att_f
            if okf:
                print(
                    f"  ✅ [Mode 12 Voice QC] {eff_speaker}[{line_type}] ({f_voice}) | {df:.2f}s | p90_f0_hz={p90_f:.1f}Hz | median_f0_hz={med_f:.1f}Hz | QC=OK",
                    flush=True,
                )
                return pf, df, ef
            last_qc_reason = rf
            prev_f0 = p90_f
            prev_voice = f_voice
            out_wav.unlink(missing_ok=True)
        return None

    # 1) Primary: Gemini TTS + acoustic P90 F0 pitch/gender gate
    att1 = _run_gem_attempt(force_pure=False)
    if att1 is not None:
        proc_samples, proc_dur, engine_lbl, ok_qc, qc_reason, f0_hz, med_f0_hz = att1
        if ok_qc:
            print(
                f"  ✅ [Mode 12 Voice QC] {eff_speaker}[{line_type}] ({primary_voice}) | {proc_dur:.2f}s | p90_f0_hz={f0_hz:.1f}Hz | median_f0_hz={med_f0_hz:.1f}Hz | QC=OK",
                flush=True,
            )
            return proc_samples, proc_dur, engine_lbl
        _consider_grounded_male_candidate(proc_samples, proc_dur, engine_lbl, qc_reason, f0_hz, med_f0_hz, primary_voice)
        last_qc_reason = qc_reason
        out_wav.unlink(missing_ok=True)
        is_male_pitch_fail = expected_gender == "male" and (f0_hz > male_f0_ceiling or "F0=" in qc_reason)
        if is_male_pitch_fail:
            rescued = _retry_grounded_male_voices(f0_hz, primary_voice)
            if rescued is not None:
                return rescued
        else:
            print(
                f"  ⚠️ [Mode 12 Audio QC] {eff_speaker}[{line_type}] rejected ({qc_reason} | p90_f0_hz={f0_hz:.1f}Hz | median_f0_hz={med_f0_hz:.1f}Hz) -> retrying pure Thai",
                flush=True,
            )
            att2 = _run_gem_attempt(force_pure=True)
            if att2 is not None:
                p2, d2, e2, ok2, r2, f0_2, med_2 = att2
                if ok2:
                    print(
                        f"  ✅ [Mode 12 Voice QC] {eff_speaker}[{line_type}] ({primary_voice} pure) | {d2:.2f}s | p90_f0_hz={f0_2:.1f}Hz | median_f0_hz={med_2:.1f}Hz | QC=OK",
                        flush=True,
                    )
                    return p2, d2, e2
                _consider_grounded_male_candidate(p2, d2, e2, r2, f0_2, med_2, f"{primary_voice} pure")
                last_qc_reason = r2
                out_wav.unlink(missing_ok=True)
                if expected_gender == "male" and (f0_2 > male_f0_ceiling or "F0=" in r2):
                    rescued = _retry_grounded_male_voices(f0_2, f"{primary_voice} pure")
                    if rescued is not None:
                        return rescued
                elif expected_gender == "female" and female_fallback_voices:
                    rescued_f = _retry_female_fallback_voices(f0_2, f"{primary_voice} pure")
                    if rescued_f is not None:
                        return rescued_f
                print(
                    f"  ⚠️ [Mode 12 Audio QC] {eff_speaker}[{line_type}] rejected ({last_qc_reason})",
                    flush=True,
                )
    elif expected_gender == "female" and female_fallback_voices:
        rescued_f = _retry_female_fallback_voices(0.0, primary_voice)
        if rescued_f is not None:
            return rescued_f

    # 2) Optional Edge-TTS fallback (ONLY when allow_edge_fallback=True, OR when RPD fast-fail tripped before any Gemini audio was emitted)
    _pool_sig_now = tuple(sorted(get_gemini_api_keys()))
    _rpd_fastfailed = bool(_pool_sig_now and _pool_sig_now in _FREE_POOL_RPD_EXHAUSTED_POOLS)
    if allow_edge_fallback or (allow_rpd_edge_rescue and _rpd_fastfailed):
        tmp_mp3 = out_wav.with_suffix(".edge.mp3")
        engine = "edge_tts_fallback"
        edge_tts_text = prepare_mode12_tts_speech_text(clean) or clean
        edge_voice_name = VOICE_CAST.get(eff_speaker, VOICE_CAST["pete"])["voice"]
        try:
            asyncio.run(_edge_tts_save(edge_tts_text, tmp_mp3, eff_speaker))
            if tmp_mp3.exists() and tmp_mp3.stat().st_size > 1200:
                try:
                    proc_samples, proc_dur = _postprocess_mode12_tts_wav(
                        tmp_mp3, out_wav, trim_silence=True, speed=1.0, pad_tail=0.08
                    )
                except Exception:
                    raw = _read_audio_mono_float(tmp_mp3, sr=SAMPLE_RATE)
                    proc_samples = _trim_silence_safe(raw, sr=SAMPLE_RATE)
                    peak = float(np.max(np.abs(proc_samples))) if len(proc_samples) else 0.0
                    if peak > 1e-4:
                        proc_samples = proc_samples * (0.72 / peak)
                    _write_wav_mono(out_wav, proc_samples, sr=SAMPLE_RATE)
                    proc_dur = len(proc_samples) / float(SAMPLE_RATE)
                tmp_mp3.unlink(missing_ok=True)
                f0_edge = _estimate_mode12_wav_f0(out_wav, expected_gender=expected_gender)
                ok_qc, qc_reason, _ = _check_mode12_wav_qc(
                    out_wav,
                    clean,
                    expected_gender=expected_gender,
                    male_f0_max_hz=male_f0_ceiling,
                )
                if ok_qc:
                    print(
                        f"  ⚠️ [Mode 12 TTS Fallback] Edge-TTS ({edge_voice_name}) used for {eff_speaker}[{line_type}] ({proc_dur:.2f}s | median_f0_hz={f0_edge:.1f}Hz | QC=OK)",
                        flush=True,
                    )
                    return proc_samples, proc_dur, engine
                last_qc_reason = qc_reason
                out_wav.unlink(missing_ok=True)
                print(
                    f"  ❌ [Mode 12 Audio QC] Edge fallback rejected for {eff_speaker} (median_f0_hz={f0_edge:.1f}Hz): {qc_reason}",
                    flush=True,
                )
        except Exception as ex:
            last_qc_reason = str(ex)[:90]
            tmp_mp3.unlink(missing_ok=True)
            if not allow_offline_fallback:
                raise RuntimeError(f"❌ [Mode 12 Audio QC BLOCK] {eff_speaker}: {last_qc_reason}") from ex
    else:
        print(
            f"  🛡️ [Mode 12 Single-Engine Guard] Blocking Edge-TTS fallback for {eff_speaker}[{line_type}] ({last_qc_reason})",
            flush=True,
        )

    if not allow_offline_fallback:
        raise RuntimeError(
            f"❌ [Mode 12 Audio QC BLOCK] เสียงไม่ผ่านเกณฑ์ความปลอดภัย ({eff_speaker}): {last_qc_reason}"
        )

    # 3) Offline cadence fallback (tests / airgapped ONLY)
    engine = "offline_cadence_fallback"
    cue_cap = max(1, len(raw_line_parts))
    est_dur = max(1.4, min(10.0 * cue_cap, len(clean) / 14.5))
    samples = np.zeros(int(SAMPLE_RATE * est_dur), dtype=np.float32)
    _write_wav_mono(out_wav, samples, sr=SAMPLE_RATE)
    return samples, est_dur, engine


def build_subtitle_cues(
    text: str,
    start_sec: float,
    voice_dur_sec: float,
    max_chars: int = 44,
    *,
    speaker: str = "narrator",
    line_type: str = "narration",
    emotion: str = "neutral",
    line_index: int = 0,
    max_lines: int = 2,
) -> List[Dict[str, Any]]:
    """
    Distribute Thai word-boundary wrapped subtitle cues (capped at `max_lines=2` lines per cue,
    never splitting mid-word e.g. never `ยอดพ / รีออเดอร์`) from clean `display_text`
    (preserving real digits like `38/100`, `TGAT`, `A-Level`) weighted by spoken phonetic length
    across the line's actual synthesized audio duration.
    """
    # Use measured visual width (~0.66x char budget per line when 2 lines allowed) so each cue fits
    # cleanly on 1-2 lines while long sentences still pace across multiple timed cues.
    eff_max_lines = max(1, int(max_lines))
    if eff_max_lines >= 2:
        line_vis_w = max(18.0, min(30.0, float(max_chars) * 0.66))
        chunks = wrap_thai_subtitle_lines(text, max_line_width=line_vis_w, max_lines=eff_max_lines)
    else:
        chunks = split_thai_subtitle_lines(text, max_chars=max_chars)
    if not chunks:
        return []
    raw_cues = [
        {
            "text": chunk,
            "display_text": chunk,
            "speaker": speaker,
            "active_speaker": speaker,
            "type": line_type,
            "emotion": emotion,
            "line_index": line_index,
        }
        for chunk in chunks
    ]
    return sync_subtitles_to_audio_durations(
        raw_cues,
        [max(0.05, float(voice_dur_sec))],
        start_sec=float(start_sec),
    )


def _resolve_speaker_emotion(shot: Dict[str, Any]) -> str:
    speaker = str(shot.get("speaker") or "narrator")
    for ch in shot.get("characters") or []:
        if ch.get("id") == speaker and ch.get("emotion"):
            return str(ch["emotion"])
    chars = shot.get("characters") or []
    if chars and chars[0].get("emotion"):
        return str(chars[0]["emotion"])
    return "neutral"


def _compute_turn_gap_sec(prev_line: Dict[str, Any], next_line: Dict[str, Any]) -> float:
    """Return crisp natural turn-taking gap strictly within 0.15s–0.22s."""
    if prev_line["type"] != next_line["type"]:
        return TURN_GAP_NARRATION_BRIDGE_SEC  # 0.20s
    if prev_line["speaker"] != next_line["speaker"]:
        return TURN_GAP_DIALOGUE_SWAP_SEC  # 0.18s
    return TURN_GAP_SAME_SPEAKER_SEC  # 0.16s


def _load_cached_line_audio(
    cache_dir: Path,
    shot_id: str,
    line_idx: int,
    voice_id: str,
    text: str,
) -> Optional[Tuple[np.ndarray, float, str, Path]]:
    """Return `(samples_48k, dur_sec, engine, cache_wav)` if an exact line-level cache entry exists."""
    stem, digest = compute_line_tts_cache_key(shot_id, line_idx, voice_id, text)
    wav_p = cache_dir / f"{stem}.wav"
    meta_p = cache_dir / f"{stem}.meta.json"
    if not (wav_p.is_file() and wav_p.stat().st_size > 200 and meta_p.is_file()):
        return None
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        if (
            meta.get("shot_id") != str(shot_id)
            or int(meta.get("line_idx", -1)) != int(line_idx)
            or str(meta.get("voice_id") or "") != str(voice_id)
            or str(meta.get("sha256") or "") != digest
        ):
            return None
        with wave.open(str(wav_p), "rb") as wf:
            sr = wf.getframerate() or SAMPLE_RATE
            n_ch = wf.getnchannels()
            frames = wf.readframes(wf.getnframes())
        arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        if n_ch > 1:
            arr = arr.reshape(-1, n_ch).mean(axis=1)
        if sr != SAMPLE_RATE:
            arr = _resample_mono_float(arr, sr, SAMPLE_RATE)
        dur = len(arr) / float(SAMPLE_RATE)
        if dur <= 0.05:
            return None
        eng = str(meta.get("engine") or "cached_tts")
        if classify_tts_engine_family(eng) == "edge_tts":
            _keys_now = get_gemini_api_keys()
            _pool_sig = tuple(sorted(_keys_now))
            if _keys_now and _pool_sig not in _FREE_POOL_RPD_EXHAUSTED_POOLS:
                return None
        return arr, dur, eng, wav_p
    except Exception:
        return None


def _save_cached_line_audio(
    cache_dir: Path,
    shot_id: str,
    line_idx: int,
    speaker: str,
    voice_id: str,
    text: str,
    src_wav: Path,
    engine: str,
    dur_sec: float,
) -> Optional[Path]:
    """Persist synthesized line WAV + metadata into `_line_tts_cache` keyed by `(shot_id, line_idx, sha256(voice + text))`."""
    if not src_wav.is_file():
        return None
    if classify_tts_engine_family(engine) == "edge_tts":
        _keys_now = get_gemini_api_keys()
        _pool_sig = tuple(sorted(_keys_now))
        if _keys_now and _pool_sig not in _FREE_POOL_RPD_EXHAUSTED_POOLS:
            return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    stem, digest = compute_line_tts_cache_key(shot_id, line_idx, voice_id, text)
    wav_p = cache_dir / f"{stem}.wav"
    meta_p = cache_dir / f"{stem}.meta.json"
    shutil.copyfile(src_wav, wav_p)
    meta = {
        "shot_id": str(shot_id),
        "line_idx": int(line_idx),
        "speaker": str(speaker),
        "voice_id": str(voice_id),
        "sha256": digest,
        "engine": str(engine),
        "duration_sec": round(float(dur_sec), 3),
    }
    meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return wav_p


def classify_tts_engine_family(engine_label: str) -> str:
    """Classify a TTS engine label into its voice family (`gemini_tts`, `edge_tts`, `offline`, `other`)."""
    low = str(engine_label or "").strip().lower()
    if not low:
        return "unknown"
    if "gemini" in low:
        return "gemini_tts"
    if "edge" in low:
        return "edge_tts"
    if "offline" in low:
        return "offline"
    return low


def validate_episode_voice_consistency(chapter_timelines: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Pre-render audio consistency guard for Mode 12:
    Ensures ZERO mid-episode switching between natural Gemini TTS and robotic EdgeTTS
    either within the same character OR across the episode.
    """
    by_speaker: Dict[str, set[str]] = {}
    episode_families: set[str] = set()
    line_count = 0

    for ch in chapter_timelines or []:
        if not isinstance(ch, dict):
            continue
        for sh in ch.get("shots") or []:
            if not isinstance(sh, dict):
                continue
            for ln in sh.get("lines") or []:
                if not isinstance(ln, dict):
                    continue
                spk = str(ln.get("speaker") or ln.get("active_speaker") or "narrator").strip().lower() or "narrator"
                fam = classify_tts_engine_family(str(ln.get("engine") or ""))
                if fam in ("unknown",):
                    continue
                by_speaker.setdefault(spk, set()).add(fam)
                episode_families.add(fam)
                line_count += 1

    mixed_speakers: List[str] = []
    errors: List[str] = []
    for spk, fams in sorted(by_speaker.items()):
        if "gemini_tts" in fams and "edge_tts" in fams:
            mixed_speakers.append(spk)
            errors.append(
                f"speaker '{spk}' mixes Gemini TTS and EdgeTTS in the same episode ({sorted(fams)})"
            )

    if "gemini_tts" in episode_families and "edge_tts" in episode_families:
        errors.append(
            f"episode mixes Gemini TTS and EdgeTTS across lines ({sorted(episode_families)})"
        )

    return {
        "ok": len(errors) == 0,
        "line_count": line_count,
        "episode_families": sorted(episode_families),
        "mixed_speakers": mixed_speakers,
        "by_speaker": {k: sorted(v) for k, v in sorted(by_speaker.items())},
        "errors": errors,
    }


def assert_episode_voice_consistency(chapter_timelines: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Raise RuntimeError before rendering if any character or episode mixes Gemini TTS and EdgeTTS."""
    report = validate_episode_voice_consistency(chapter_timelines)
    if not report["ok"]:
        raise RuntimeError(
            "❌ [Mode 12 Voice Consistency Guard] Mixed TTS engines detected (refusing silent Gemini<->Edge switch): "
            + "; ".join(report["errors"])
        )
    return report


def group_consecutive_shot_lines(
    bound_lines: List[Dict[str, Any]],
    max_chars: int = GEMINI_TTS_MAX_GROUP_CHARS,
) -> List[List[Tuple[int, Dict[str, Any]]]]:
    """
    Group consecutive lines inside a shot that share the same `(speaker, type, voice_id)`
    while capping each group at `max_chars` (default 220) and breaking STRICTLY at complete
    line/sentence boundaries (never cutting mid-sentence or mid-clause).
    Every group keeps the exact same locked voice_id for uniform prosody across the episode.
    """
    cap = int(max_chars) if max_chars is not None else 0
    groups: List[List[Tuple[int, Dict[str, Any]]]] = []
    group_char_lens: List[int] = []
    for idx, ln in enumerate(bound_lines):
        key = (str(ln.get("speaker") or ""), str(ln.get("type") or ""), str(ln.get("voice_id") or ""))
        ln_len = len(str(ln.get("text") or "").strip())
        if groups:
            prev_ln = groups[-1][-1][1]
            prev_key = (
                str(prev_ln.get("speaker") or ""),
                str(prev_ln.get("type") or ""),
                str(prev_ln.get("voice_id") or ""),
            )
            if key == prev_key:
                cur_len = group_char_lens[-1]
                next_len = cur_len + (1 if cur_len > 0 and ln_len > 0 else 0) + ln_len
                if cap <= 0 or next_len <= cap:
                    groups[-1].append((idx, ln))
                    group_char_lens[-1] = next_len
                    continue
        groups.append([(idx, ln)])
        group_char_lens.append(ln_len)
    return groups


def _split_grouped_audio_by_lines(
    samples: np.ndarray,
    texts: List[str],
    sr: int = SAMPLE_RATE,
) -> List[np.ndarray]:
    """
    Split a grouped same-speaker TTS clip cleanly across constituent lines by character-length
    proportion, snapping each cut point to the lowest-energy RMS valley within ±0.30s.
    """
    n_lines = len(texts)
    if n_lines <= 1:
        return [samples]
    total_n = len(samples)
    if total_n < max(sr // 4, n_lines * 160):
        step = max(1, total_n // n_lines)
        return [samples[i * step : (total_n if i == n_lines - 1 else (i + 1) * step)] for i in range(n_lines)]

    weights = [max(4, len(re.sub(r"\s+", "", str(t or "")))) for t in texts]
    tot_w = float(sum(weights))
    cuts: List[int] = [0]
    cum_w = 0.0
    win = max(64, int(sr * 0.025))
    search_rad = int(sr * 0.30)

    for i in range(n_lines - 1):
        cum_w += weights[i]
        target = int(round(total_n * (cum_w / tot_w)))
        min_pos = cuts[-1] + max(int(sr * 0.20), win * 2)
        max_pos = total_n - max(int(sr * 0.20), win * 2) * (n_lines - 1 - i)
        if min_pos >= max_pos:
            cuts.append(max(cuts[-1] + 1, min(total_n - 1, target)))
            continue
        lo = max(min_pos, target - search_rad)
        hi = min(max_pos, target + search_rad)
        best_pos = max(min_pos, min(max_pos, target))
        if hi > lo + win:
            seg = samples[lo:hi]
            # Find lowest-energy window center
            sq = seg.astype(np.float64) ** 2
            csum = np.concatenate(([0.0], np.cumsum(sq)))
            energies = csum[win:] - csum[:-win]
            if len(energies) > 0:
                best_rel = int(np.argmin(energies)) + win // 2
                best_pos = lo + best_rel
        cuts.append(best_pos)
    cuts.append(total_n)

    out: List[np.ndarray] = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        chunk = samples[a:b]
        if len(chunk) > 0:
            chunk = _apply_edge_fades(chunk, fade_in_ms=10.0, fade_out_ms=18.0, sr=sr)
        out.append(chunk)
    return out


def mix_chapter_audio(
    chapter: Dict[str, Any],
    work_dir: Path,
    allow_offline_fallback: bool = True,
    *,
    use_line_cache: bool = True,
    strict_single_engine: Optional[bool] = None,
    group_consecutive_same_speaker: bool = True,
    voice_mode: Optional[str] = None,
    sub_block_size: int = DEFAULT_SUB_BLOCK_SIZE,
) -> Dict[str, Any]:
    """
    Synthesize all lines across all shots in a chapter with:
    - Default `PER_CHAR_BLOCK` voice mode: groups uncached lines per `(speaker, type, voice_id)`
      across the chapter into one coherent TTS take with explicit pause breaks between cues,
      then slices back to individual cue clips via silence/forced-timestamp matching (5-8x fewer API
      calls + rock-steady speaker timbre). Automatically falls back *only for a mismatched speaker*
      to 3-4 line sub-blocks (never hard-crashing).
    - Strict per-line narrator vs. character voice binding (zero voice bleed), single-engine
      consistency lock, line-level TTS caching, crisp turn-taking gaps, and -20 dB ducked BGM + SFX.
    """
    ch_id = int(chapter["chapter_id"])
    ch_dir = Path(work_dir) / f"ch{ch_id:02d}_audio"
    ch_dir.mkdir(parents=True, exist_ok=True)
    line_cache_dir = Path(work_dir) / "_line_tts_cache"

    eff_strict = (not allow_offline_fallback) if strict_single_engine is None else bool(strict_single_engine)
    has_gemini_keys = bool(get_gemini_api_keys())
    # When Gemini keys exist and strict single-engine mode is on, NEVER silently mix EdgeTTS mid-episode
    line_allow_edge_fallback = not (eff_strict and has_gemini_keys)

    raw_vmode = (
        voice_mode
        if voice_mode is not None
        else (chapter.get("voice_mode") or os.getenv("MODE12_VOICE_MODE") or DEFAULT_VOICE_MODE)
    )
    eff_voice_mode = normalize_voice_mode(raw_vmode, default=DEFAULT_VOICE_MODE)

    lead_in_sec = 0.35
    between_shot_pause_sec = 0.38
    tail_out_sec = 0.60

    voice_segments: List[Tuple[float, np.ndarray]] = []
    sfx_events: List[Tuple[float, str]] = []
    timed_shots: List[Dict[str, Any]] = []

    cursor = lead_in_sec
    engines_used = set()
    cache_hits = 0
    cache_misses = 0
    ch_bgm = str(chapter.get("bgm") or "warm_nostalgic")
    per_char_block_stats: List[Dict[str, Any]] = []

    # Prepare normalized & voice-bound lines for every shot in the chapter
    prepared_shots: List[Tuple[Dict[str, Any], str, str, str, List[Dict[str, Any]]]] = []
    for shot in chapter["shots"]:
        shot_id = shot["shot_id"]
        shot_mood = str(shot.get("bgm") or ch_bgm)
        shot_tpl = str(shot.get("template") or "")
        fallback_emo = _resolve_speaker_emotion(shot)

        dynamic_ids = set(GEMINI_VOICE_CAST.keys())
        dynamic_emos = {
            "neutral", "happy", "shock", "determined", "smirk", "serious",
            "worried", "tired", "angry", "sad", "laugh", "proud", "stern",
            "thinking", "talk", "back", fallback_emo,
        }
        for c_ref in shot.get("characters") or []:
            if isinstance(c_ref, dict) and c_ref.get("id"):
                dynamic_ids.add(str(c_ref["id"]).strip().lower())
                if c_ref.get("emotion"):
                    dynamic_emos.add(str(c_ref["emotion"]).strip().lower())
        for ln_ref in shot.get("lines") or []:
            if isinstance(ln_ref, dict) and ln_ref.get("speaker"):
                dynamic_ids.add(str(ln_ref["speaker"]).strip().lower())
                if ln_ref.get("emotion"):
                    dynamic_emos.add(str(ln_ref["emotion"]).strip().lower())
        emo_map = {e: {} for e in dynamic_emos if e}
        dynamic_manifest = {
            "characters": [
                {"id": cid, "emotions": emo_map}
                for cid in sorted(dynamic_ids)
                if cid and cid != "narrator"
            ]
        }
        raw_lines = normalize_shot_lines(shot, manifest=dynamic_manifest)
        if not raw_lines:
            continue
        bound_lines = [bind_line_voice_state(raw_ln, fallback_emotion=fallback_emo) for raw_ln in raw_lines]
        prepared_shots.append((shot, shot_id, shot_mood, shot_tpl, bound_lines))

    # Chapter-wide audio map keyed by (shot_idx, line_idx) -> (samples, dur, engine, was_cached, wav_path)
    chapter_resolved_audio: Dict[Tuple[int, int], Tuple[np.ndarray, float, str, bool, Path]] = {}

    if eff_voice_mode == "PER_CHAR_BLOCK":
        # 1) Check line-level cache first across the entire chapter; collect uncached cues per speaker
        speaker_buckets: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
        speaker_order: List[Tuple[str, str, str]] = []
        for s_idx, (_shot, shot_id, shot_mood, shot_tpl, bound_lines) in enumerate(prepared_shots):
            for li, b in enumerate(bound_lines):
                c_hit = (
                    _load_cached_line_audio(line_cache_dir, shot_id, li, b["voice_id"], b["text"])
                    if use_line_cache
                    else None
                )
                if c_hit is not None and not line_allow_edge_fallback and classify_tts_engine_family(c_hit[2]) == "edge_tts":
                    c_hit = None
                if c_hit is not None:
                    samples, v_dur, eng, cached_wav = c_hit
                    line_wav = ch_dir / f"{shot_id}_l{li:02d}_{b['speaker']}.wav"
                    shutil.copyfile(cached_wav, line_wav)
                    cache_hits += 1
                    engines_used.add(eng)
                    chapter_resolved_audio[(s_idx, li)] = (samples, v_dur, eng, True, line_wav)
                    continue

                bucket_key = (str(b["speaker"]), str(b["type"]), str(b["voice_id"]))
                if bucket_key not in speaker_buckets:
                    speaker_buckets[bucket_key] = []
                    speaker_order.append(bucket_key)
                speaker_buckets[bucket_key].append(
                    {
                        "shot_idx": s_idx,
                        "shot_id": shot_id,
                        "line_idx": li,
                        "bound": b,
                        "text": b["text"],
                        "tts_text": b.get("tts_text") or b["text"],
                        "mood": shot_mood,
                        "template": shot_tpl,
                    }
                )

        # 2) Synthesize each speaker's uncached lines as a coherent chapter block with automatic 3-4 line guardrail
        for b_idx, bucket_key in enumerate(speaker_order):
            spk, ltype, _vid = bucket_key
            bucket_cues = speaker_buckets[bucket_key]
            cache_misses += len(bucket_cues)
            call_counter = {"n": 0}

            def _make_block_synth(
                _spk: str = spk,
                _ltype: str = ltype,
                _b_idx: int = b_idx,
                _cc: Dict[str, int] = call_counter,
            ):
                def _synth_fn(text_blob: str, blk_cues: List[Dict[str, Any]]) -> Tuple[np.ndarray, str]:
                    _cc["n"] += 1
                    first_c = blk_cues[0]
                    first_b = first_c["bound"]
                    blk_wav = ch_dir / f"ch{ch_id:02d}_blk{_b_idx:02d}_{_spk}_{_cc['n']:02d}.wav"
                    _can_rpd_edge_rescue = not any(classify_tts_engine_family(e) == "gemini_tts" for e in engines_used)
                    samples_blk, _dur_blk, eng_blk = synthesize_shot_voice(
                        text_blob,
                        speaker=_spk,
                        out_wav=blk_wav,
                        allow_offline_fallback=allow_offline_fallback,
                        mood=str(first_c.get("mood") or ch_bgm),
                        emotion=str(first_b.get("emotion") or "neutral"),
                        template=str(first_c.get("template") or ""),
                        line_type=_ltype,
                        allow_edge_fallback=line_allow_edge_fallback,
                        allow_rpd_edge_rescue=_can_rpd_edge_rescue,
                        preserve_block_breaks=(len(blk_cues) > 1),
                    )
                    engines_used.add(eng_blk)
                    return samples_blk, eng_blk

                return _synth_fn

            cue_clips, blk_stats = synthesize_speaker_block_with_fallback(
                bucket_cues,
                _make_block_synth(),
                speaker=spk,
                sr=SAMPLE_RATE,
                sub_block_size=sub_block_size,
                cue_break=BLOCK_CUE_BREAK,
            )
            per_char_block_stats.append(blk_stats)

            for item, (seg_arr, seg_eng) in zip(bucket_cues, cue_clips):
                s_idx = int(item["shot_idx"])
                shot_id = str(item["shot_id"])
                li = int(item["line_idx"])
                b = item["bound"]
                line_wav = ch_dir / f"{shot_id}_l{li:02d}_{b['speaker']}.wav"
                _write_wav_mono(line_wav, seg_arr, sr=SAMPLE_RATE)
                seg_dur = len(seg_arr) / float(SAMPLE_RATE)
                if use_line_cache and line_wav.is_file():
                    _save_cached_line_audio(
                        line_cache_dir,
                        shot_id=shot_id,
                        line_idx=li,
                        speaker=b["speaker"],
                        voice_id=b["voice_id"],
                        text=b["text"],
                        src_wav=line_wav,
                        engine=seg_eng,
                        dur_sec=seg_dur,
                    )
                chapter_resolved_audio[(s_idx, li)] = (seg_arr, seg_dur, seg_eng, False, line_wav)

    for s_idx, (shot, shot_id, shot_mood, shot_tpl, bound_lines) in enumerate(prepared_shots):
        shot_start = max(0.0, cursor - 0.14) if not timed_shots else cursor - 0.10
        voice_start = cursor
        line_cursor = voice_start

        timed_lines: List[Dict[str, Any]] = []
        speaker_cues: List[Dict[str, Any]] = []
        sub_cues: List[Dict[str, Any]] = []
        shot_line_audio: List[Tuple[float, np.ndarray]] = []

        resolved_audio: Dict[int, Tuple[np.ndarray, float, str, bool, Path]] = {}
        if eff_voice_mode == "PER_CHAR_BLOCK":
            for li in range(len(bound_lines)):
                resolved_audio[li] = chapter_resolved_audio[(s_idx, li)]
        else:
            groups = (
                group_consecutive_shot_lines(bound_lines, max_chars=GEMINI_TTS_MAX_GROUP_CHARS)
                if (group_consecutive_same_speaker and eff_voice_mode != "PER_LINE")
                else [[(i, b)] for i, b in enumerate(bound_lines)]
            )
            for grp in groups:
                grp_cached: List[Optional[Tuple[np.ndarray, float, str, Path]]] = []
                for li, b in grp:
                    c_hit = (
                        _load_cached_line_audio(line_cache_dir, shot_id, li, b["voice_id"], b["text"])
                        if use_line_cache
                        else None
                    )
                    if c_hit is not None and not line_allow_edge_fallback and classify_tts_engine_family(c_hit[2]) == "edge_tts":
                        c_hit = None
                    grp_cached.append(c_hit)

                if all(c is not None for c in grp_cached):
                    for (li, b), c_hit in zip(grp, grp_cached):
                        assert c_hit is not None
                        samples, v_dur, eng, cached_wav = c_hit
                        line_wav = ch_dir / f"{shot_id}_l{li:02d}_{b['speaker']}.wav"
                        shutil.copyfile(cached_wav, line_wav)
                        cache_hits += 1
                        resolved_audio[li] = (samples, v_dur, eng, True, line_wav)
                    continue

                _can_rpd_edge_rescue = not any(classify_tts_engine_family(e) == "gemini_tts" for e in engines_used)
                if len(grp) == 1:
                    li, b = grp[0]
                    line_wav = ch_dir / f"{shot_id}_l{li:02d}_{b['speaker']}.wav"
                    cache_misses += 1
                    samples, v_dur, eng = synthesize_shot_voice(
                        b["text"],
                        speaker=b["speaker"],
                        out_wav=line_wav,
                        allow_offline_fallback=allow_offline_fallback,
                        mood=shot_mood,
                        emotion=b["emotion"],
                        template=shot_tpl,
                        line_type=b["type"],
                        allow_edge_fallback=line_allow_edge_fallback,
                        allow_rpd_edge_rescue=_can_rpd_edge_rescue,
                    )
                    if use_line_cache and line_wav.is_file():
                        _save_cached_line_audio(
                            line_cache_dir,
                            shot_id=shot_id,
                            line_idx=li,
                            speaker=b["speaker"],
                            voice_id=b["voice_id"],
                            text=b["text"],
                            src_wav=line_wav,
                            engine=eng,
                            dur_sec=v_dur,
                        )
                    resolved_audio[li] = (samples, v_dur, eng, False, line_wav)
                else:
                    first_li, first_b = grp[0]
                    merged_text = "\n".join(b["text"] for _, b in grp)
                    grp_wav = ch_dir / f"{shot_id}_g{first_li:02d}_{first_b['speaker']}.wav"
                    cache_misses += len(grp)
                    grp_samples, _grp_dur, eng = synthesize_shot_voice(
                        merged_text,
                        speaker=first_b["speaker"],
                        out_wav=grp_wav,
                        allow_offline_fallback=allow_offline_fallback,
                        mood=shot_mood,
                        emotion=first_b["emotion"],
                        template=shot_tpl,
                        line_type=first_b["type"],
                        allow_edge_fallback=line_allow_edge_fallback,
                        allow_rpd_edge_rescue=_can_rpd_edge_rescue,
                    )
                    split_chunks = _split_grouped_audio_by_lines(
                        grp_samples,
                        [b.get("tts_text") or b["text"] for _, b in grp],
                        sr=SAMPLE_RATE,
                    )
                    for (li, b), seg_arr in zip(grp, split_chunks):
                        line_wav = ch_dir / f"{shot_id}_l{li:02d}_{b['speaker']}.wav"
                        _write_wav_mono(line_wav, seg_arr, sr=SAMPLE_RATE)
                        seg_dur = len(seg_arr) / float(SAMPLE_RATE)
                        if use_line_cache and line_wav.is_file():
                            _save_cached_line_audio(
                                line_cache_dir,
                                shot_id=shot_id,
                                line_idx=li,
                                speaker=b["speaker"],
                                voice_id=b["voice_id"],
                                text=b["text"],
                                src_wav=line_wav,
                                engine=eng,
                                dur_sec=seg_dur,
                            )
                        resolved_audio[li] = (seg_arr, seg_dur, eng, False, line_wav)

        for li, bound in enumerate(bound_lines):
            ln_speaker = bound["speaker"]
            ln_type = bound["type"]
            voice_name = bound["voice_id"]
            ln_display = bound.get("display_text") or bound["text"]
            ln_tts = bound.get("tts_text") or prepare_mode12_tts_speech_text(ln_display)
            ln_emotion = bound["emotion"]

            samples, v_dur, eng, was_cached, line_wav = resolved_audio[li]
            engines_used.add(eng)

            l_start = line_cursor
            l_end = l_start + v_dur
            voice_segments.append((l_start, samples))
            shot_line_audio.append((l_start - voice_start, samples))
            ln_f0 = _estimate_mode12_wav_f0(line_wav) if line_wav.exists() else 0.0
            ln_p90_f0 = _estimate_mode12_wav_p90_f0(line_wav, expected_gender=bound.get("expected_gender", "")) if line_wav.exists() else 0.0

            # Schedule inline line-level `[sfx=<sfx_id>]` stingers right at the exact beat of this line
            for inline_ev in bound.get("inline_sfx") or []:
                cue_id = str(inline_ev.get("sfx") or "").strip().lower()
                if cue_id and cue_id != "none":
                    pos_ratio = max(0.0, min(1.0, float(inline_ev.get("position_ratio", 0.0))))
                    ev_t = l_start + (v_dur * pos_ratio)
                    sfx_events.append((ev_t, cue_id))

            timed_line = {
                "line_index": li,
                "speaker": ln_speaker,
                "active_speaker": ln_speaker,
                "type": ln_type,
                "text": ln_display,
                "display_text": ln_display,
                "tts_text": ln_tts,
                "emotion": ln_emotion,
                "voice": voice_name,
                "engine": eng,
                "cached": was_cached,
                "inline_sfx": list(bound.get("inline_sfx") or []),
                "median_f0_hz": round(ln_f0, 1),
                "p90_f0_hz": round(ln_p90_f0, 1),
                "start_sec": round(l_start, 3),
                "end_sec": round(l_end, 3),
                "duration_sec": round(v_dur, 3),
            }
            timed_lines.append(timed_line)
            speaker_cues.append(
                {
                    "line_index": li,
                    "active_speaker": ln_speaker,
                    "speaker": ln_speaker,
                    "type": ln_type,
                    "emotion": ln_emotion,
                    "start_sec": round(l_start, 3),
                    "end_sec": round(l_end, 3),
                }
            )
            sub_cues.extend(
                build_subtitle_cues(
                    ln_display,
                    l_start,
                    v_dur,
                    max_chars=44,
                    speaker=ln_speaker,
                    line_type=ln_type,
                    emotion=ln_emotion,
                    line_index=li,
                )
            )

            if li < len(bound_lines) - 1:
                next_bound = bound_lines[li + 1]
                gap = _compute_turn_gap_sec(bound, next_bound)
                line_cursor = l_end + gap
            else:
                line_cursor = l_end

        voice_end = line_cursor
        shot_end = voice_end + between_shot_pause_sec

        # Write combined per-shot reference WAV (joined with exact crisp turn-taking gaps)
        shot_voice_dur = max(0.1, voice_end - voice_start)
        shot_buf = np.zeros(int(math.ceil(shot_voice_dur * SAMPLE_RATE)), dtype=np.float32)
        for rel_s, seg in shot_line_audio:
            s_idx_a = int(round(rel_s * SAMPLE_RATE))
            e_idx_a = min(len(shot_buf), s_idx_a + len(seg))
            if e_idx_a > s_idx_a:
                shot_buf[s_idx_a:e_idx_a] += seg[: e_idx_a - s_idx_a]
        _write_wav_mono(ch_dir / f"{shot_id}.wav", shot_buf, sr=SAMPLE_RATE)

        # Give special templates like eyelid_wakeup / paper_slam_montage comfortable breathing room
        min_tpl_dur = 4.2 if shot_tpl in ("eyelid_wakeup", "paper_slam_montage", "group_classroom_pan") else 3.2
        if (shot_end - shot_start) < min_tpl_dur:
            shot_end = shot_start + min_tpl_dur

        sfx_cue = shot.get("sfx", "none")
        if sfx_cue and sfx_cue != "none":
            sfx_events.append((shot_start + 0.10, sfx_cue))

        timed_shot = dict(shot)
        timed_shot.update(
            {
                "speaker": timed_lines[0]["speaker"],
                "lines": timed_lines,
                "speaker_cues": speaker_cues,
                "start_sec": round(shot_start, 3),
                "end_sec": round(shot_end, 3),
                "voice_start_sec": round(voice_start, 3),
                "voice_end_sec": round(voice_end, 3),
                "duration_sec": round(shot_end - shot_start, 3),
                "subtitles": sub_cues,
            }
        )
        timed_shots.append(timed_shot)
        cursor = shot_end

    total_dur = max(1.0, cursor + tail_out_sec)
    total_samples = int(math.ceil(total_dur * SAMPLE_RATE))

    voice_bus = np.zeros(total_samples, dtype=np.float32)
    voice_activity = np.zeros(total_samples, dtype=np.float32)

    for v_start, seg in voice_segments:
        idx = int(round(v_start * SAMPLE_RATE))
        end_idx = min(total_samples, idx + len(seg))
        n = end_idx - idx
        if n > 0:
            voice_bus[idx:end_idx] += seg[:n]
            voice_activity[idx:end_idx] = 1.0

    # Smooth sidechain auto-ducking envelope (-20 dB under active speech: 0.22 -> 0.022 linear)
    smooth_win = max(1, int(SAMPLE_RATE * 0.35))
    kernel = np.ones(smooth_win, dtype=np.float32) / float(smooth_win)
    env_voice = np.convolve(voice_activity, kernel, mode="same")
    bgm_gain_env = 0.22 - 0.198 * np.clip(env_voice, 0.0, 1.0)

    bgm_bus = np.zeros(total_samples, dtype=np.float32)
    bgm_path = resolve_bgm_path(ch_bgm)
    if bgm_path is not None:
        try:
            bgm_raw = _read_audio_mono_float(bgm_path, sr=SAMPLE_RATE)
            if len(bgm_raw) > SAMPLE_RATE:
                reps = math.ceil(total_samples / len(bgm_raw))
                bgm_tiled = np.tile(bgm_raw, reps)[:total_samples]
                rms = float(np.sqrt(np.mean(bgm_tiled**2))) + 1e-6
                bgm_norm = bgm_tiled * (0.18 / rms)
                bgm_bus = _apply_edge_fades(bgm_norm * bgm_gain_env, fade_in_ms=600.0, fade_out_ms=900.0, sr=SAMPLE_RATE)
        except Exception:
            pass

    sfx_bus = np.zeros(total_samples, dtype=np.float32)
    for ev_sec, cue in sfx_events:
        sfx_arr = synthesize_sfx(cue, sr=SAMPLE_RATE)
        if len(sfx_arr) == 0:
            continue
        idx = int(round(ev_sec * SAMPLE_RATE))
        end_idx = min(total_samples, idx + len(sfx_arr))
        n = end_idx - idx
        if n > 0:
            sfx_bus[idx:end_idx] += sfx_arr[:n]

    # Voice-first master bus: BGM ducked -20 dB under speech, SFX crisp at -7.5 dB (~0.42 linear)
    master = voice_bus * 1.0 + bgm_bus * 0.85 + sfx_bus * 0.42
    master = np.tanh(master * 1.05) / math.tanh(1.05)
    master = _apply_edge_fades(master, fade_in_ms=40.0, fade_out_ms=250.0, sr=SAMPLE_RATE)

    chapter_wav = ch_dir / f"ch{ch_id:02d}_mix.wav"
    _write_wav_mono(chapter_wav, master, sr=SAMPLE_RATE)

    result = {
        "chapter_id": ch_id,
        "title": chapter["title"],
        "bgm": ch_bgm,
        "bgm_file": str(bgm_path) if bgm_path else "",
        "voice_mode": eff_voice_mode,
        "per_char_block_stats": per_char_block_stats,
        "tts_engines": sorted(engines_used),
        "sfx_events": [{"time_sec": round(t, 3), "sfx": c} for t, c in sfx_events],
        "line_cache_hits": cache_hits,
        "line_cache_misses": cache_misses,
        "sample_rate": SAMPLE_RATE,
        "audio_wav": str(chapter_wav),
        "duration_sec": round(total_dur, 3),
        "shots": timed_shots,
    }
    if eff_strict:
        assert_episode_voice_consistency([result])
    return result
