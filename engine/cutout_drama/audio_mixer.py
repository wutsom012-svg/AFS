#!/usr/bin/env python3
"""
Mode 12 Chapter Audio & TTS Mixer (100% Free Stack — Gemini TTS Primary + Edge-TTS Fallback).

- Primary Voice: Gemini TTS (`gemini-2.5-flash-preview-tts`) using `GEMINI_API_KEYS`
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
import io
import math
import os
import re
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
from .story_writer import (
    enforce_narrator_speaker_rule,
    normalize_shot_lines,
    sanitize_thai_narration,
    split_thai_subtitle_lines,
)

SAMPLE_RATE = 48000
GEMINI_TTS_MODEL = "gemini-2.5-flash-preview-tts"
GEMINI_TTS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"

# Crisp natural turn-taking gaps (strictly 0.15s–0.22s) inside multi-line shots
TURN_GAP_SAME_SPEAKER_SEC = 0.16
TURN_GAP_DIALOGUE_SWAP_SEC = 0.18
TURN_GAP_NARRATION_BRIDGE_SEC = 0.20

# Distinct expressive Gemini TTS prebuilt voices per Mode 12 role
# HARD RULE: `narrator` (Puck) reads ALL narration/inner monologue; character voices ONLY read dialogue.
GEMINI_VOICE_CAST: Dict[str, Dict[str, str]] = {
    "narrator": {
        "voice": "Puck",
        "gender": "male",
        "persona": "engaging young Thai MALE YouTube webtoon storyteller like @lhoplay",
        "voice_anchor": (
            "STRICTLY natural young Thai MALE voice (steady warm mid-low male baritone-tenor chest register, "
            "masculine Thai intonation, NEVER female, NEVER feminine timbre, NEVER high-pitched falsetto; "
            "lock one consistent male voice from the very first syllable to the end)"
        ),
    },
    "pete": {
        "voice": "Puck",
        "gender": "male",
        "persona": "sharp relatable young Thai high-school MALE protagonist speaking live dialogue",
        "voice_anchor": (
            "STRICTLY natural young Thai teenage MALE voice (grounded mid-register male chest voice, "
            "masculine Thai speech, NEVER female, NEVER feminine timbre, NEVER high-pitched falsetto; "
            "keep rock-steady male timbre even on high-energy or shocked opening lines)"
        ),
    },
    "may": {
        "voice": "Aoede",
        "gender": "female",
        "persona": "bright sharp young Thai FEMALE top-student classmate speaking live dialogue",
        "voice_anchor": (
            "STRICTLY clear natural young Thai FEMALE high-school voice (steady feminine timbre, NEVER male)"
        ),
    },
    "ton": {
        "voice": "Fenrir",
        "gender": "male",
        "persona": "lively playful Thai teenage MALE best friend with snappy humorous delivery",
        "voice_anchor": (
            "STRICTLY energetic young Thai MALE voice (lively masculine teenage chest voice, "
            "NEVER female, NEVER feminine pitch drift)"
        ),
    },
    "kru_somchai": {
        "voice": "Charon",
        "gender": "male",
        "persona": "steady authoritative warm Thai MALE teacher with clear grounded delivery",
        "voice_anchor": (
            "STRICTLY mature deep Thai MALE teacher voice (grounded authoritative male baritone, NEVER female)"
        ),
    },
    "mom": {
        "voice": "Leda",
        "gender": "female",
        "persona": "warm gentle caring Thai FEMALE mother speaking naturally with heartfelt warmth",
        "voice_anchor": (
            "STRICTLY warm gentle mature Thai FEMALE mother voice (steady caring feminine timbre, NEVER male)"
        ),
    },
}

_MODE12_PRON_CACHE: Optional[Dict[str, str]] = None
_MODE12_CASE_INSENSITIVE_MAP: Tuple[Tuple[str, str], ...] = (
    ("TGAT/TPAT", "ที-แกท ที-แพท"),
    ("A-Level", "เอ-เลเวล"),
    ("O-NET", "โอ-เน็ต"),
    ("TGAT", "ที-แกท"),
    ("TPAT", "ที-แพท"),
    ("TCAS", "ที-แคส"),
)
_MODE12_THAI_PHONETIC_FALLBACK: Dict[str, str] = {
    "แดงเถือก": "แดง-เถือก",
    "ทีแคส": "ที-แคส",
    "ทีแกท": "ที-แกท",
    "ทีแพท": "ที-แพท",
    "เอเลเวล": "เอ-เลเวล",
    "ม.6": "มอ-หก",
    "ม.5": "มอ-ห้า",
    "ม.4": "มอ-สี่",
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
                        merged[k.strip()] = v.strip()
        except Exception:
            pass
    _MODE12_PRON_CACHE = merged
    return merged


def normalize_mode12_tts_text(text: str) -> str:
    """
    Normalize Thai drama script text for clean TTS pronunciation via `config/thai_pronunciation.json`
    and Mode 12 exam/slang phonetic rules (never mutating on-screen subtitles).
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

        s = _ttn.normalize_for_tts(s, mode="DHARMA")
    except Exception:
        pass

    pron_map = _load_mode12_pronunciation_dict()
    keys = sorted((k for k in pron_map if k), key=len, reverse=True)
    if keys:
        pat = re.compile("|".join(re.escape(k) for k in keys))
        s = pat.sub(lambda m: pron_map[m.group(0)], s)

    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


# Last-resort Edge-TTS fallback voices (used ONLY if all GEMINI_API_KEYS fail)
VOICE_CAST: Dict[str, Dict[str, str]] = {
    "narrator": {"voice": "th-TH-NiwatNeural", "rate": "+12%", "pitch": "+0Hz"},
    "pete": {"voice": "th-TH-NiwatNeural", "rate": "+12%", "pitch": "+1Hz"},
    "may": {"voice": "th-TH-PremwadeeNeural", "rate": "+12%", "pitch": "+3Hz"},
    "ton": {"voice": "th-TH-NiwatNeural", "rate": "+14%", "pitch": "+5Hz"},
    "kru_somchai": {"voice": "th-TH-NiwatNeural", "rate": "+4%", "pitch": "-7Hz"},
    "mom": {"voice": "th-TH-PremwadeeNeural", "rate": "+2%", "pitch": "-2Hz"},
}

BGM_MOOD_POOL: Dict[str, List[str]] = {
    "warm_nostalgic": [
        "assets/bgm/drama/bgm_drama_01_Emotional_Piano.mp3",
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
        "assets/bgm/dharma/bgm_dharma_02_Infinite_Peace.mp3",
        "assets/bgm/dharma/bgm_dharma_03_Calm_Sketch_for_Piano.mp3",
    ],
    "tense_clock": [
        "assets/bgm/drama/bgm_drama_03_Driving_Concern.mp3",
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
        "assets/bgm/anime/bgm_anime_03_Beginning_of_Conflict.mp3",
    ],
    "triumph": [
        "assets/bgm/drama/bgm_drama_02_The_Drama.mp3",
        "assets/bgm/anime/bgm_anime_01_Strength_of_the_Titans.mp3",
        "assets/bgm/dharma/bgm_dharma_04_Piano_Magic_Motive.mp3",
    ],
}

# Key rotation & per-key 429 cooldown tracker
_KEY_COOLDOWN_UNTIL: Dict[str, float] = {}
_KEY_RR_INDEX: int = 0


def resolve_line_speaker_and_voice(
    speaker: str,
    line_type: str = "narration",
) -> Tuple[str, str]:
    """
    Enforce strict narrator vs. dialogue voice mapping:
    - Any `narration` line ALWAYS maps to `speaker="narrator"` (`Puck`).
    - Character voices (`Aoede`, `Fenrir`, `Charon`, `Leda`) are ONLY used for spoken `dialogue`.
    """
    t_low = str(line_type or "narration").strip().lower()
    s_low = str(speaker or "narrator").strip().lower()
    if t_low == "narration" or s_low == "narrator" or s_low not in GEMINI_VOICE_CAST:
        return "narrator", GEMINI_VOICE_CAST["narrator"]["voice"]
    return s_low, GEMINI_VOICE_CAST[s_low]["voice"]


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


def build_gemini_tts_prompt(
    clean_text: str,
    speaker: str = "narrator",
    mood: str = "warm_nostalgic",
    emotion: str = "neutral",
    template: str = "",
    line_type: str = "narration",
) -> str:
    """
    Build brisk, expressive, gender-locked Thai drama storytelling / dialogue direction for
    `gemini-2.5-flash-preview-tts` (preventing male->female timbre drift on opening high-energy lines).
    """
    eff_speaker, _ = resolve_line_speaker_and_voice(speaker, line_type=line_type)
    cfg = GEMINI_VOICE_CAST.get(eff_speaker, GEMINI_VOICE_CAST["narrator"])
    persona = cfg["persona"]
    voice_anchor = cfg.get("voice_anchor", "")
    gender = cfg.get("gender", "male")

    emo_low = str(emotion or "neutral").strip().lower()
    mood_low = str(mood or "warm_nostalgic").strip().lower()
    tpl_low = str(template or "").strip().lower()
    is_dialogue = str(line_type or "narration").strip().lower() == "dialogue"

    if emo_low in ("shock", "worried"):
        tone = "urgent, startled, gripping emotion with crisp punchy timing"
    elif emo_low == "tired":
        tone = "weary yet determined conversational tone with natural tight flow"
    elif emo_low in ("happy", "laugh", "proud") or mood_low == "triumph":
        tone = "bright, lively, excited and uplifting energy with snappy rhythm"
    elif emo_low in ("determined", "serious", "stern") or tpl_low == "paper_slam_montage":
        tone = "focused, sharp, confident conviction with crisp emphasis on key beats"
    elif emo_low == "smirk":
        tone = "witty, confident, playfully teasing conversational tone with quick timing"
    elif mood_low == "tense_clock":
        tone = "tense, fast-moving dramatic urgency with tight momentum"
    elif tpl_low == "spotlight_monologue" or mood_low == "emotional_piano":
        tone = "heartfelt, gripping emotional storytelling with clear forward flow"
    else:
        tone = "engaging, natural conversational Thai drama delivery with vivid emotion"

    pitch_lock = ""
    if gender == "male":
        pitch_lock = (
            " Keep vocal pitch grounded in the natural MALE chest register even when shocked, excited, or urgent — "
            "express intensity via crisp pacing and firm breath, NEVER raising pitch into a female voice."
        )
    else:
        pitch_lock = (
            " Maintain a steady natural Thai FEMALE vocal register throughout without shifting voice mid-sentence."
        )

    if is_dialogue:
        pace_rule = (
            "Speak briskly like real-life spoken Thai drama dialogue at a lively conversational speed: "
            "snappy natural rhythm, authentic reaction, NO slow theatrical pauses, NO drawn-out vowels"
        )
    else:
        pace_rule = (
            "Narrate briskly in engaging @lhoplay Thai YouTube drama pace: "
            "smooth conversational momentum, clear emotion, NO overly slow dragging pauses between phrases and NO drawn-out vowels"
        )

    spoken_text = normalize_mode12_tts_text(clean_text) or clean_text
    return (
        f"Voice lock: {voice_anchor}. "
        f"Speak in Thai as a {persona}, using {tone}.{pitch_lock} {pace_rule}:\n"
        f"{spoken_text}"
    )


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


def _synthesize_gemini_tts_shot(
    clean_text: str,
    speaker: str,
    *,
    mood: str = "warm_nostalgic",
    emotion: str = "neutral",
    template: str = "",
    line_type: str = "narration",
    keys: Optional[List[str]] = None,
    timeout: int = 40,
) -> Optional[Tuple[np.ndarray, str]]:
    """
    Call Gemini TTS (`gemini-2.5-flash-preview-tts`) with key rotation on 429/quota errors.
    Enforces strict narrator vs. character voice mapping via `resolve_line_speaker_and_voice`.
    Returns (48kHz mono float32 array, engine_label) on success, or None if all keys fail.
    """
    global _KEY_RR_INDEX
    if requests is None:
        return None
    pool = list(keys) if keys is not None else get_gemini_api_keys()
    if not pool:
        return None

    eff_speaker, voice_name = resolve_line_speaker_and_voice(speaker, line_type=line_type)
    tts_text = normalize_mode12_tts_text(clean_text) or clean_text
    gender_upper = GEMINI_VOICE_CAST.get(eff_speaker, GEMINI_VOICE_CAST["narrator"]).get("gender", "male").upper()
    styled_prompt = build_gemini_tts_prompt(
        tts_text,
        speaker=eff_speaker,
        mood=mood,
        emotion=emotion,
        template=template,
        line_type=line_type,
    )
    fallback_locked_prompt = f"Speak in Thai in a steady natural {gender_upper} voice:\n{tts_text}"

    now_t = time.time()
    n_pool = len(pool)
    rotated = [pool[(_KEY_RR_INDEX + i) % n_pool] for i in range(n_pool)]
    _KEY_RR_INDEX = (_KEY_RR_INDEX + 1) % n_pool

    ready = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get(k, 0.0) <= now_t]
    cooling = [k for k in rotated if _KEY_COOLDOWN_UNTIL.get(k, 0.0) > now_t]
    ordered = ready + cooling

    max_expected_dur = max(4.8, len(tts_text) / 5.2 + 3.2)

    for attempt_text in (styled_prompt, fallback_locked_prompt):
        for k_idx, key in enumerate(ordered, start=1):
            k_tag = f"...{key[-4:]}" if len(key) >= 4 else f"#{k_idx}"
            url = f"{GEMINI_TTS_ENDPOINT}/{GEMINI_TTS_MODEL}:generateContent?key={key}"
            payload = {
                "contents": [{"parts": [{"text": attempt_text}]}],
                "generationConfig": {
                    "temperature": 0.25,
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": voice_name}
                        }
                    },
                },
            }
            try:
                resp = requests.post(url, json=payload, timeout=timeout)
                if resp.status_code == 429:
                    _KEY_COOLDOWN_UNTIL[key] = time.time() + 60.0
                    print(
                        f"  ⏳ [Mode 12 Gemini TTS {k_tag}] HTTP 429 quota -> rotating key (cooldown 60s)",
                        flush=True,
                    )
                    continue
                if resp.status_code in (403, 500, 502, 503, 504):
                    print(
                        f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] HTTP {resp.status_code} -> rotating key",
                        flush=True,
                    )
                    continue
                if resp.status_code != 200:
                    continue

                data = resp.json()
                parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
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
                    # Guard against style-directive echo on first styled attempt
                    if attempt_text is styled_prompt and dur > max_expected_dur:
                        print(
                            f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] duration {dur:.1f}s > guard {max_expected_dur:.1f}s -> retrying bare Thai text",
                            flush=True,
                        )
                        break
                    if dur >= 0.25:
                        print(
                            f"  🎙️ [Mode 12 Gemini TTS] {eff_speaker}[{line_type}] ({voice_name} | {k_tag}) -> {dur:.2f}s @ {SAMPLE_RATE}Hz",
                            flush=True,
                        )
                        return trimmed, f"gemini_tts:{GEMINI_TTS_MODEL}"
                else:
                    continue
                # If we broke out due to duration guard, jump to bare clean_text retry
                break
            except Exception as ex:
                safe_err = re.sub(r"AIza[0-9A-Za-z_-]+", "***", str(ex))[:80]
                print(f"  ⚠️ [Mode 12 Gemini TTS {k_tag}] {safe_err}", flush=True)
                continue

    return None


def resolve_bgm_path(mood: str) -> Optional[Path]:
    cands = BGM_MOOD_POOL.get(mood, BGM_MOOD_POOL["warm_nostalgic"])
    for rel in cands:
        p = REPO_ROOT / rel
        if p.exists() and p.stat().st_size > 10_000:
            return p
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
    """Generate subtle, crisp procedural Foley SFX (paper slam, clock tick, pen write, chime, tag slide, heartbeat)."""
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
) -> Tuple[np.ndarray, float, str]:
    """
    Synthesize a single line/shot's Thai voice audio and return (samples_48k, duration_sec, engine_used).
    1) Primary: Gemini TTS (`gemini-2.5-flash-preview-tts`) with key rotation & brisk expressive style direction.
    2) Last-resort fallback: Edge-TTS ONLY if all Gemini API keys fail or are unset.
    3) Offline cadence fallback ONLY if both engines are unreachable.
    """
    clean = sanitize_thai_narration(text)
    eff_speaker, _ = resolve_line_speaker_and_voice(speaker, line_type=line_type)

    # 1) Primary: Gemini TTS (gemini-2.5-flash-preview-tts)
    gem_res = _synthesize_gemini_tts_shot(
        clean,
        speaker=eff_speaker,
        mood=mood,
        emotion=emotion,
        template=template,
        line_type=line_type,
    )
    if gem_res is not None:
        trimmed, engine_lbl = gem_res
        peak = float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0
        if peak > 1e-4:
            trimmed = trimmed * (0.74 / peak)
        _write_wav_mono(out_wav, trimmed, sr=SAMPLE_RATE)
        return trimmed, len(trimmed) / float(SAMPLE_RATE), engine_lbl

    # 2) Last-resort fallback: Edge-TTS
    tmp_mp3 = out_wav.with_suffix(".edge.mp3")
    engine = "edge_tts_fallback"
    edge_tts_text = normalize_mode12_tts_text(clean) or clean
    try:
        asyncio.run(_edge_tts_save(edge_tts_text, tmp_mp3, eff_speaker))
        if tmp_mp3.exists() and tmp_mp3.stat().st_size > 1200:
            raw = _read_audio_mono_float(tmp_mp3, sr=SAMPLE_RATE)
            trimmed = _trim_silence_safe(raw, sr=SAMPLE_RATE)
            peak = float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0
            if peak > 1e-4:
                trimmed = trimmed * (0.72 / peak)
            _write_wav_mono(out_wav, trimmed, sr=SAMPLE_RATE)
            tmp_mp3.unlink(missing_ok=True)
            print(f"  ⚠️ [Mode 12 TTS Fallback] Edge-TTS used for {eff_speaker}[{line_type}] ({len(trimmed)/SAMPLE_RATE:.2f}s)", flush=True)
            return trimmed, len(trimmed) / float(SAMPLE_RATE), engine
    except Exception:
        tmp_mp3.unlink(missing_ok=True)
        if not allow_offline_fallback:
            raise

    # 3) Offline cadence fallback (tests / airgapped)
    engine = "offline_cadence_fallback"
    est_dur = max(1.4, min(10.0, len(clean) / 14.5))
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
) -> List[Dict[str, Any]]:
    """Distribute 1-line Thai subtitle chunks proportionally by character count across a line's voice window."""
    chunks = split_thai_subtitle_lines(text, max_chars=max_chars)
    if not chunks:
        return []
    weights = [max(4, len(c)) for c in chunks]
    total_w = float(sum(weights))
    cues: List[Dict[str, Any]] = []
    cursor = start_sec
    for idx, (chunk, w) in enumerate(zip(chunks, weights)):
        seg_dur = voice_dur_sec * (w / total_w)
        end = start_sec + voice_dur_sec if idx == len(chunks) - 1 else cursor + seg_dur
        cues.append(
            {
                "text": chunk,
                "start_sec": round(cursor, 3),
                "end_sec": round(end, 3),
                "speaker": speaker,
                "active_speaker": speaker,
                "type": line_type,
                "emotion": emotion,
                "line_index": line_index,
            }
        )
        cursor = end
    return cues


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


def mix_chapter_audio(
    chapter: Dict[str, Any],
    work_dir: Path,
    allow_offline_fallback: bool = True,
) -> Dict[str, Any]:
    """
    Synthesize all lines across all shots in a chapter with strict narrator vs. character voice
    separation, join lines inside a shot with crisp 0.16s–0.20s turn-taking gaps, mix voice-first
    48kHz track + sidechain-ducked local BGM + Foley SFX, and emit exact per-line timestamps for
    subtitles + active-speaker cues.
    """
    ch_id = int(chapter["chapter_id"])
    ch_dir = Path(work_dir) / f"ch{ch_id:02d}_audio"
    ch_dir.mkdir(parents=True, exist_ok=True)

    lead_in_sec = 0.35
    between_shot_pause_sec = 0.38
    tail_out_sec = 0.55

    voice_segments: List[Tuple[float, np.ndarray]] = []
    sfx_events: List[Tuple[float, str]] = []
    timed_shots: List[Dict[str, Any]] = []

    cursor = lead_in_sec
    engines_used = set()
    ch_bgm = str(chapter.get("bgm") or "warm_nostalgic")

    for shot in chapter["shots"]:
        shot_id = shot["shot_id"]
        shot_mood = str(shot.get("bgm") or ch_bgm)
        shot_tpl = str(shot.get("template") or "")
        fallback_emo = _resolve_speaker_emotion(shot)

        raw_lines = normalize_shot_lines(shot)
        if not raw_lines:
            continue

        shot_start = max(0.0, cursor - 0.14) if not timed_shots else cursor - 0.10
        voice_start = cursor
        line_cursor = voice_start

        timed_lines: List[Dict[str, Any]] = []
        speaker_cues: List[Dict[str, Any]] = []
        sub_cues: List[Dict[str, Any]] = []
        shot_line_audio: List[Tuple[float, np.ndarray]] = []

        for li, raw_ln in enumerate(raw_lines):
            enforced = enforce_narrator_speaker_rule(raw_ln)
            ln_type = enforced["type"]
            ln_speaker, voice_name = resolve_line_speaker_and_voice(enforced["speaker"], line_type=ln_type)
            ln_text = enforced["text"]
            ln_emotion = enforced.get("emotion") or fallback_emo

            line_wav = ch_dir / f"{shot_id}_l{li:02d}_{ln_speaker}.wav"
            samples, v_dur, eng = synthesize_shot_voice(
                ln_text,
                speaker=ln_speaker,
                out_wav=line_wav,
                allow_offline_fallback=allow_offline_fallback,
                mood=shot_mood,
                emotion=ln_emotion,
                template=shot_tpl,
                line_type=ln_type,
            )
            engines_used.add(eng)

            l_start = line_cursor
            l_end = l_start + v_dur
            voice_segments.append((l_start, samples))
            shot_line_audio.append((l_start - voice_start, samples))

            timed_line = {
                "line_index": li,
                "speaker": ln_speaker,
                "active_speaker": ln_speaker,
                "type": ln_type,
                "text": ln_text,
                "emotion": ln_emotion,
                "voice": voice_name,
                "engine": eng,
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
                    ln_text,
                    l_start,
                    v_dur,
                    max_chars=44,
                    speaker=ln_speaker,
                    line_type=ln_type,
                    emotion=ln_emotion,
                    line_index=li,
                )
            )

            if li < len(raw_lines) - 1:
                next_enforced = enforce_narrator_speaker_rule(raw_lines[li + 1])
                gap = _compute_turn_gap_sec(enforced, next_enforced)
                line_cursor = l_end + gap
            else:
                line_cursor = l_end

        voice_end = line_cursor
        shot_end = voice_end + between_shot_pause_sec

        # Write combined per-shot reference WAV (joined with exact crisp turn-taking gaps)
        shot_voice_dur = max(0.1, voice_end - voice_start)
        shot_buf = np.zeros(int(math.ceil(shot_voice_dur * SAMPLE_RATE)), dtype=np.float32)
        for rel_s, seg in shot_line_audio:
            s_idx = int(round(rel_s * SAMPLE_RATE))
            e_idx = min(len(shot_buf), s_idx + len(seg))
            if e_idx > s_idx:
                shot_buf[s_idx:e_idx] += seg[: e_idx - s_idx]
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

    # Smooth sidechain ducking envelope (voice active -> BGM ducked >= 18 dB under speech)
    smooth_win = max(1, int(SAMPLE_RATE * 0.35))
    kernel = np.ones(smooth_win, dtype=np.float32) / float(smooth_win)
    env_voice = np.convolve(voice_activity, kernel, mode="same")
    bgm_gain_env = 0.22 - 0.13 * np.clip(env_voice, 0.0, 1.0)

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

    # Voice-first master bus + gentle soft-clip limiter
    master = voice_bus * 1.0 + bgm_bus * 0.85 + sfx_bus * 0.72
    master = np.tanh(master * 1.05) / math.tanh(1.05)
    master = _apply_edge_fades(master, fade_in_ms=40.0, fade_out_ms=250.0, sr=SAMPLE_RATE)

    chapter_wav = ch_dir / f"ch{ch_id:02d}_mix.wav"
    _write_wav_mono(chapter_wav, master, sr=SAMPLE_RATE)

    return {
        "chapter_id": ch_id,
        "title": chapter["title"],
        "bgm": ch_bgm,
        "bgm_file": str(bgm_path) if bgm_path else "",
        "tts_engines": sorted(engines_used),
        "sample_rate": SAMPLE_RATE,
        "audio_wav": str(chapter_wav),
        "duration_sec": round(total_dur, 3),
        "shots": timed_shots,
    }
