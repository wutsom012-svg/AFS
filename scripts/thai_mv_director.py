#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mode 11 — Thai Lyric MV Director (Gemini 2.5 Flash Audio Alignment & Storyboard).

Sends the vocal-focused temporary audio copy to Gemini 2.5 Flash (free key pool via `gemini_client.py`)
to extract structured JSON containing:
  - `detected_mood`: romantic | heartbreak | nostalgic | hopeful
  - `lyrics`: [{start, end, text, words: [{text, start, end}]}] with <= 24 Thai chars per line (max 2 lines)
  - `storyboard`: 6-8 continuous 2D storybook scenes

Includes strict timestamp/line-length validators and a deterministic fallback so the renderer
never receives overlapping cues, split Thai characters, or empty storyboards.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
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

DIRECTOR_GEMINI_MODELS: Tuple[str, ...] = (
    "gemini-4-helium",
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
)

VALID_MOODS: Tuple[str, ...] = ("romantic", "heartbreak", "nostalgic", "hopeful")
VALID_SCENE_TYPES: Tuple[str, ...] = (
    "twilight_bench",
    "red_thread_moon",
    "rainy_umbrella",
    "sunset_crosswalk",
    "lotus_stupa_calm",
    "reincarnation_wheel",
    "starry_window",
    "sunrise_horizon",
)
VALID_COUPLE_POSES: Tuple[str, ...] = (
    "holding_hands",
    "sitting_bench",
    "walking",
    "umbrella_shared",
    "looking_up_moon",
    "solo_window",
)
VALID_CAMERA_MOTIONS: Tuple[str, ...] = (
    "slow_push_in",
    "gentle_pan_left",
    "gentle_pan_right",
    "drift_up",
    "soft_zoom_out",
    "still_breathe",
)

MAX_CHARS_PER_LINE = 24
MAX_LINES_PER_CUE = 2

# Thai combining vowels/tone marks that must never be separated from their base character
_THAI_COMBINING_RE = re.compile(r"[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]")
_THAI_CLUSTER_RE = re.compile(r"[\u0E40-\u0E44]?[\u0E01-\u0E2E][\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]*[\u0E30\u0E32\u0E33\u0E45]?|[A-Za-z0-9']+|[^\s]")

# Mood-curated scene/pose pairings for rich emotional progression
_MOOD_SCENE_ARC: Dict[str, Tuple[Tuple[str, str, str], ...]] = {
    "romantic": (
        ("twilight_bench", "sitting_bench", "slow_push_in"),
        ("sunset_crosswalk", "holding_hands", "gentle_pan_right"),
        ("red_thread_moon", "looking_up_moon", "drift_up"),
        ("starry_window", "holding_hands", "still_breathe"),
        ("lotus_stupa_calm", "walking", "gentle_pan_left"),
        ("red_thread_moon", "holding_hands", "slow_push_in"),
        ("sunrise_horizon", "holding_hands", "soft_zoom_out"),
    ),
    "heartbreak": (
        ("rainy_umbrella", "umbrella_shared", "slow_push_in"),
        ("starry_window", "solo_window", "still_breathe"),
        ("sunset_crosswalk", "walking", "gentle_pan_left"),
        ("twilight_bench", "sitting_bench", "soft_zoom_out"),
        ("rainy_umbrella", "solo_window", "drift_up"),
        ("reincarnation_wheel", "looking_up_moon", "slow_push_in"),
        ("sunrise_horizon", "solo_window", "soft_zoom_out"),
    ),
    "nostalgic": (
        ("sunset_crosswalk", "walking", "gentle_pan_right"),
        ("twilight_bench", "sitting_bench", "slow_push_in"),
        ("lotus_stupa_calm", "looking_up_moon", "drift_up"),
        ("reincarnation_wheel", "holding_hands", "soft_zoom_out"),
        ("starry_window", "solo_window", "still_breathe"),
        ("red_thread_moon", "looking_up_moon", "gentle_pan_left"),
        ("sunrise_horizon", "walking", "slow_push_in"),
    ),
    "hopeful": (
        ("starry_window", "solo_window", "drift_up"),
        ("twilight_bench", "sitting_bench", "gentle_pan_right"),
        ("lotus_stupa_calm", "walking", "slow_push_in"),
        ("sunset_crosswalk", "holding_hands", "gentle_pan_left"),
        ("red_thread_moon", "looking_up_moon", "drift_up"),
        ("reincarnation_wheel", "holding_hands", "slow_push_in"),
        ("sunrise_horizon", "holding_hands", "soft_zoom_out"),
    ),
}

_DEFAULT_THAI_LYRICS_BY_MOOD: Dict[str, Tuple[str, ...]] = {
    "romantic": (
        "ใต้แสงจันทร์คืนนี้",
        "มีเพียงเราสองคนข้างกัน",
        "ด้ายแดงผูกใจเอาไว้",
        "ไม่ว่าไกลแค่ไหนก็ยังพบ",
        "จับมือเดินผ่านคืนค่ำ",
        "ทุกวินาทีมีความหมาย",
        "ขอเก็บภาพนี้ไว้ในใจ",
        "ตราบจนรุ่งอรุณวันใหม่",
    ),
    "heartbreak": (
        "สายฝนโปรยลงเบาๆ",
        "ยังจำวันเก่าที่เราเคยเดิน",
        "ใต้ร่มคันเดิมในคืนเหงา",
        "เหลือเพียงเงาความทรงจำ",
        "มองดาวริมหน้าต่างบานเดิม",
        "หวังว่าเธอจะสบายดี",
        "แม้ต้องปล่อยมือจากกัน",
        "ใจยังเก็บเธอไว้เสมอ",
    ),
    "nostalgic": (
        "แสงเย็นส่องทางเดินเก่า",
        "ลมพัดพาเรื่องราววันวาน",
        "ม้านั่งตัวเดิมยังรออยู่",
        "เหมือนเวลาหมุนย้อนกลับมา",
        "ทุกความทรงจำไม่เคยจาง",
        "ยังคงอบอุ่นอยู่ในหัวใจ",
        "ขอบคุณทุกช่วงเวลาดีๆ",
        "ที่เคยเดินเคียงข้างกันมา",
    ),
    "hopeful": (
        "คืนมืดกำลังจะผ่านพ้น",
        "ดวงดาวส่องทางให้ก้าวเดิน",
        "แม้เหนื่อยล้าแค่ไหนก็ตาม",
        "ยังมีพรุ่งนี้ที่รออยู่",
        "จับมือกันไว้แน่นๆ นะ",
        "ข้ามผ่านทุกฤดูกาลไปด้วยกัน",
        "แสงเช้ากำลังทอประกาย",
        "เริ่มต้นวันใหม่ด้วยรอยยิ้ม",
    ),
}


def derive_song_seed(song_title: str = "", extra: str = "") -> int:
    """Derive a deterministic 32-bit positive integer seed from song title."""
    key = f"{str(song_title or '').strip()}|{str(extra or '').strip()}".encode("utf-8")
    digest = hashlib.sha256(key).digest()
    val = int.from_bytes(digest[:4], "big") & 0x7FFFFFFF
    return val or 1337


def thai_visible_length(text: str) -> int:
    """Count visual Thai line length (base letters + spaces, ignoring zero-width combining marks)."""
    s = str(text or "")
    return len(_THAI_COMBINING_RE.sub("", s))


def thai_raw_length(text: str) -> int:
    """Count exact Unicode codepoints (excluding leading/trailing whitespace)."""
    return len(str(text or "").strip())


def tokenize_thai_words(text: str) -> List[str]:
    """Segment Thai text into natural words/chunks without ever splitting mid-character or detaching tone marks."""
    cleaned = re.sub(r"[ \t]+", " ", str(text or "").strip())
    if not cleaned:
        return []
    try:
        from pythainlp.tokenize import word_tokenize  # type: ignore

        raw_tokens = word_tokenize(cleaned, engine="newmm", keep_whitespace=False)
        tokens = [t.strip() for t in raw_tokens if t and t.strip()]
        if tokens:
            return tokens
    except Exception:
        pass

    # Fallback: split by whitespace first, then segment long Thai runs into syllable-like natural clusters
    out: List[str] = []
    for part in cleaned.split(" "):
        if not part:
            continue
        if len(part) <= 8 or not re.search(r"[\u0E00-\u0E7F]", part):
            out.append(part)
            continue
        clusters = _THAI_CLUSTER_RE.findall(part)
        if not clusters:
            out.append(part)
            continue
        # Group 2-3 Thai clusters per natural readable chunk (approx 4-7 chars)
        buf = ""
        for cl in clusters:
            if buf and len(buf) + len(cl) > 6:
                out.append(buf)
                buf = cl
            else:
                buf += cl
        if buf:
            out.append(buf)
    return out


def wrap_thai_lyric_lines(
    text: str,
    *,
    max_chars: int = MAX_CHARS_PER_LINE,
    max_lines: int = MAX_LINES_PER_CUE,
) -> List[str]:
    """Wrap Thai lyric text cleanly at word boundaries into lines strictly <= `max_chars` (both raw & visual)."""
    clean = re.sub(r"\s+", " ", str(text or "").replace("\r", " ").replace("\n", " ")).strip()
    if not clean:
        return []

    cap = max(8, int(max_chars))
    tokens = tokenize_thai_words(clean)
    if not tokens:
        return []

    # Break any overlong single token safely at grapheme cluster boundaries
    safe_tokens: List[str] = []
    for tok in tokens:
        if len(tok) <= cap:
            safe_tokens.append(tok)
        else:
            clusters = _THAI_CLUSTER_RE.findall(tok) or list(tok)
            cur = ""
            for cl in clusters:
                if cur and len(cur) + len(cl) > cap:
                    safe_tokens.append(cur)
                    cur = cl
                else:
                    cur += cl
            if cur:
                safe_tokens.append(cur)

    lines: List[str] = []
    cur_line = ""
    for tok in safe_tokens:
        needs_space = bool(
            cur_line
            and not re.search(r"[\u0E00-\u0E7F]$", cur_line)
            and not re.search(r"^[\u0E00-\u0E7F]", tok)
        )
        sep = " " if needs_space else ""
        cand = f"{cur_line}{sep}{tok}" if cur_line else tok
        if len(cand) <= cap:
            cur_line = cand
        else:
            if cur_line:
                lines.append(cur_line.strip())
            cur_line = tok
    if cur_line:
        lines.append(cur_line.strip())

    try:
        from thai_tts_normalizer import rebalance_thai_subtitle_orphans

        if len(lines) >= 2:
            lines = rebalance_thai_subtitle_orphans(lines, max_chars=cap) or lines
    except Exception:
        pass

    # Group into chunks of at most `max_lines` lines each (returning list of formatted cue texts)
    cues: List[str] = []
    step = max(1, int(max_lines))
    for i in range(0, len(lines), step):
        cues.append("\n".join(lines[i : i + step]))
    return cues


def build_proportional_words(
    cue_text: str,
    start_sec: float,
    end_sec: float,
    raw_words: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Build monotonic, non-overlapping word timings inside `[start_sec, end_sec]`."""
    st = max(0.0, float(start_sec))
    en = max(st + 0.10, float(end_sec))

    # First try validating model-supplied word timings if they are complete and well-ordered
    if raw_words and isinstance(raw_words, (list, tuple)):
        cleaned_words: List[Dict[str, Any]] = []
        cursor = st
        for w in raw_words:
            if not isinstance(w, dict):
                continue
            wt = str(w.get("text") or "").strip()
            if not wt:
                continue
            try:
                ws = float(w.get("start", cursor))
                we = float(w.get("end", ws + 0.15))
            except Exception:
                continue
            ws = max(cursor, min(en - 0.04, ws))
            we = max(ws + 0.04, min(en, we))
            cleaned_words.append({"text": wt, "start": round(ws, 3), "end": round(we, 3)})
            cursor = we

        # Accept model words only if they cover most characters of cue_text cleanly
        norm_cue = re.sub(r"\s+", "", cue_text)
        norm_w = re.sub(r"\s+", "", "".join(w["text"] for w in cleaned_words))
        if cleaned_words and norm_cue and abs(len(norm_w) - len(norm_cue)) <= max(3, int(len(norm_cue) * 0.2)):
            cleaned_words[-1]["end"] = round(en, 3)
            return cleaned_words

    # Deterministic proportional character-weighted alignment preserving line breaks
    tokens: List[str] = []
    for line in str(cue_text or "").splitlines():
        line_toks = tokenize_thai_words(line)
        tokens.extend(line_toks)
    if not tokens:
        return [{"text": cue_text.strip() or "...", "start": round(st, 3), "end": round(en, 3)}]

    weights = [max(1, thai_visible_length(t)) for t in tokens]
    total_w = float(sum(weights))
    span = en - st
    out: List[Dict[str, Any]] = []
    acc = 0.0
    for i, (tok, wt) in enumerate(zip(tokens, weights)):
        ws = st + span * (acc / total_w)
        acc += wt
        we = en if i == len(tokens) - 1 else (st + span * (acc / total_w))
        we = max(ws + 0.03, min(en, we))
        out.append({"text": tok, "start": round(ws, 3), "end": round(we, 3)})
    return out


def validate_and_normalize_lyrics(
    raw_lyrics: Any,
    duration_sec: float,
    *,
    custom_lyrics: str = "",
    mood: str = "romantic",
) -> List[Dict[str, Any]]:
    """Validate/repair lyrics so timestamps satisfy `0 <= start < end <= duration`, no overlap, and <= 24 chars/line."""
    dur = max(5.0, float(duration_sec or 45.0))
    items = raw_lyrics if isinstance(raw_lyrics, list) else []

    normalized_raw: List[Dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        txt = str(entry.get("text") or "").strip()
        if not txt:
            continue
        try:
            st = float(entry.get("start", 0.0))
            en = float(entry.get("end", st + 2.5))
        except Exception:
            continue
        if not (math.isfinite(st) and math.isfinite(en)):
            continue
        st = max(0.0, min(dur - 0.25, st))
        en = max(st + 0.25, min(dur, en))
        wrapped_cues = wrap_thai_lyric_lines(txt, max_chars=MAX_CHARS_PER_LINE, max_lines=MAX_LINES_PER_CUE)
        if not wrapped_cues:
            continue
        if len(wrapped_cues) == 1:
            normalized_raw.append({
                "start": st,
                "end": en,
                "text": wrapped_cues[0],
                "raw_words": entry.get("words"),
            })
        else:
            # Split time proportionally across multi-cue chunks
            weights = [max(1, len(c.replace("\n", ""))) for c in wrapped_cues]
            tot_w = float(sum(weights))
            acc = 0.0
            for c_txt, w in zip(wrapped_cues, weights):
                c_st = st + (en - st) * (acc / tot_w)
                acc += w
                c_en = st + (en - st) * (acc / tot_w)
                normalized_raw.append({"start": c_st, "end": c_en, "text": c_txt, "raw_words": None})

    # If custom_lyrics provided and model returned nothing, build clean evenly paced cues from custom_lyrics
    if not normalized_raw:
        if str(custom_lyrics or "").strip():
            raw_lines = [ln.strip() for ln in str(custom_lyrics).splitlines() if ln.strip()]
            source_cues: List[str] = []
            for ln in raw_lines:
                source_cues.extend(wrap_thai_lyric_lines(ln, max_chars=MAX_CHARS_PER_LINE, max_lines=MAX_LINES_PER_CUE))
        else:
            eff_mood = mood if mood in _DEFAULT_THAI_LYRICS_BY_MOOD else "romantic"
            source_cues = list(_DEFAULT_THAI_LYRICS_BY_MOOD[eff_mood])

        lead = min(1.2, dur * 0.04)
        tail = min(1.8, dur * 0.05)
        usable = max(2.0, dur - lead - tail)
        weights = [max(4, len(c.replace("\n", ""))) for c in source_cues]
        tot_w = float(sum(weights)) or 1.0
        acc = 0.0
        for c_txt, w in zip(source_cues, weights):
            c_st = lead + usable * (acc / tot_w)
            acc += w
            c_en = lead + usable * (acc / tot_w) - 0.12
            c_en = max(c_st + 0.4, min(dur, c_en))
            normalized_raw.append({"start": c_st, "end": c_en, "text": c_txt, "raw_words": None})

    # Sort by start time and strictly enforce monotonic non-overlapping intervals within [0, dur]
    normalized_raw.sort(key=lambda x: (float(x["start"]), float(x["end"])))
    final_cues: List[Dict[str, Any]] = []
    prev_end = 0.0
    n_items = len(normalized_raw)

    for idx, item in enumerate(normalized_raw):
        st = max(prev_end, float(item["start"]))
        en = float(item["end"])
        min_rem = max(0.0, (n_items - idx - 1) * 0.25)
        max_end_here = max(st + 0.20, dur - min_rem)
        if st >= dur - 0.15:
            break
        if en <= st + 0.20:
            next_st = float(normalized_raw[idx + 1]["start"]) if idx + 1 < n_items else dur
            en = min(max_end_here, max(st + 0.40, min(next_st, st + 3.2)))
        en = min(dur, max_end_here, en)
        if en <= st + 0.08:
            continue

        # Final hard line-length check (<= 24 chars per line, <= 2 lines)
        safe_lines = [ln.strip()[:MAX_CHARS_PER_LINE] for ln in str(item["text"]).splitlines() if ln.strip()][:MAX_LINES_PER_CUE]
        safe_text = "\n".join(safe_lines)
        if not safe_text:
            continue

        words = build_proportional_words(safe_text, st, en, item.get("raw_words"))
        final_cues.append({
            "start": round(st, 3),
            "end": round(en, 3),
            "text": safe_text,
            "words": words,
        })
        prev_end = round(en, 3)

    return final_cues


def validate_and_normalize_storyboard(
    raw_storyboard: Any,
    duration_sec: float,
    *,
    mood: str = "romantic",
    seed: int = 1337,
) -> List[Dict[str, Any]]:
    """Ensure 6-8 continuous storyboard scenes spanning `[0.0, duration_sec]` with valid template enums."""
    dur = max(5.0, float(duration_sec or 45.0))
    eff_mood = mood if mood in VALID_MOODS else "romantic"
    arc = _MOOD_SCENE_ARC.get(eff_mood, _MOOD_SCENE_ARC["romantic"])
    items = raw_storyboard if isinstance(raw_storyboard, list) else []

    cleaned: List[Dict[str, Any]] = []
    for i, sc in enumerate(items):
        if not isinstance(sc, dict):
            continue
        st_type = str(sc.get("scene_type") or "").strip().lower()
        if st_type not in VALID_SCENE_TYPES:
            st_type = arc[(i + seed) % len(arc)][0]
        sc_mood = str(sc.get("mood") or eff_mood).strip().lower()
        if sc_mood not in VALID_MOODS:
            sc_mood = eff_mood
        pose = str(sc.get("couple_pose") or "").strip().lower()
        if pose not in VALID_COUPLE_POSES:
            pose = arc[(i + seed) % len(arc)][1]
        cam = str(sc.get("camera_motion") or "").strip().lower()
        if cam not in VALID_CAMERA_MOTIONS:
            cam = arc[(i + seed) % len(arc)][2]
        cleaned.append({
            "scene_type": st_type,
            "mood": sc_mood,
            "couple_pose": pose,
            "camera_motion": cam,
        })

    # Enforce 6-8 scenes
    target_count = max(6, min(8, len(cleaned) if len(cleaned) >= 6 else (6 + (seed % 3))))
    if len(cleaned) > 8:
        cleaned = cleaned[:8]
    while len(cleaned) < target_count:
        idx = len(cleaned)
        tpl, pose, cam = arc[(idx + seed) % len(arc)]
        # Avoid back-to-back identical scene_type
        if cleaned and cleaned[-1]["scene_type"] == tpl:
            tpl = VALID_SCENE_TYPES[(VALID_SCENE_TYPES.index(tpl) + 1 + (seed % 3)) % len(VALID_SCENE_TYPES)]
        cleaned.append({
            "scene_type": tpl,
            "mood": eff_mood,
            "couple_pose": pose,
            "camera_motion": cam,
        })

    # Assign continuous zero-gap timestamps spanning exactly [0.0, dur]
    seg_dur = dur / float(len(cleaned))
    out: List[Dict[str, Any]] = []
    for i, sc in enumerate(cleaned):
        s_t = round(i * seg_dur, 3)
        e_t = round(dur, 3) if i == len(cleaned) - 1 else round((i + 1) * seg_dur, 3)
        out.append({
            "index": i,
            "start": s_t,
            "end": e_t,
            "scene_type": sc["scene_type"],
            "mood": sc["mood"],
            "couple_pose": sc["couple_pose"],
            "camera_motion": sc["camera_motion"],
        })
    return out


def build_director_prompt(
    *,
    song_title: str,
    duration_sec: float,
    custom_lyrics: str = "",
    mood_override: str = "auto",
) -> str:
    """Build structured JSON prompt for Gemini 2.5 Flash Thai lyric alignment and storyboard planning."""
    mood_hint = (
        f"บังคับใช้ mood='{mood_override}'"
        if mood_override in VALID_MOODS
        else "วิเคราะห์อารมณ์เพลงจริงแล้วเลือก 1 ค่าจาก romantic | heartbreak | nostalgic | hopeful"
    )
    custom_block = ""
    if str(custom_lyrics or "").strip():
        custom_block = (
            "\nเนื้อร้องที่ผู้ใช้ระบุ (ต้องจัด alignment ให้ตรงกับเนื้อร้องนี้เป๊ะๆ ห้ามแต่งเนื้อใหม่):\n"
            f"---\n{str(custom_lyrics).strip()[:4000]}\n---\n"
        )

    return (
        "คุณคือผู้กำกับ Lyric MV 2D ภาษาไทยระดับสตูดิโอ\n"
        f"ฟังไฟล์เสียงเพลงความยาว {duration_sec:.2f} วินาที (ชื่อเพลง: {song_title or 'เพลงไทย'}) "
        "แล้วแกะเนื้อร้องภาษาไทยพร้อม timestamp ระดับประโยคและคำ + วางสตอรีบอร์ด 6-8 ซีนเป็น JSON เท่านั้น\n\n"
        "กฎบังคับเข้มงวด:\n"
        f"1. `detected_mood`: {mood_hint}\n"
        "2. `lyrics`: รายการ {start, end, text, words: [{text, start, end}]}\n"
        f"   - ช่วงเวลาทุกบรรทัดต้องเรียงลำดับไม่ซ้อนทับและอยู่ในช่วง 0.0 ถึง {duration_sec:.2f}\n"
        "   - แต่ละบรรทัดใน `text` ห้ามเกิน 24 ตัวอักษรไทย และไม่เกิน 2 บรรทัดต่อ 1 cue (คั่นบรรทัดด้วย \\n)\n"
        "   - `words` ต้องแบ่งเป็นคำ/กลุ่มคำภาษาไทยตามธรรมชาติ ห้ามตัดกลางคำหรือแยกสระ/วรรณยุกต์ออกจากพยัญชนะ\n"
        "3. `storyboard`: 6 ถึง 8 ซีนต่อเนื่องครอบคลุมตั้งแต่ 0.0 จนจบเพลง\n"
        f"   - `scene_type` เลือกจาก: {', '.join(VALID_SCENE_TYPES)}\n"
        f"   - `couple_pose` เลือกจาก: {', '.join(VALID_COUPLE_POSES)}\n"
        f"   - `camera_motion` เลือกจาก: {', '.join(VALID_CAMERA_MOTIONS)}\n"
        f"{custom_block}\n"
        "ตอบกลับเป็น JSON รูปแบบนี้เท่านั้น (ห้ามมีคำอธิบายนอก JSON):\n"
        "{\n"
        '  "detected_mood": "romantic",\n'
        '  "song_title": "ชื่อเพลง",\n'
        '  "artist": "ชื่อศิลปิน (ถ้าทราบหรือเว้นว่าง)",\n'
        '  "lyrics": [\n'
        '    {\n'
        '      "start": 1.2,\n'
        '      "end": 4.8,\n'
        '      "text": "ใต้แสงจันทร์คืนนี้\\nมีเพียงเราสองคน",\n'
        '      "words": [\n'
        '        {"text": "ใต้แสงจันทร์", "start": 1.2, "end": 2.3},\n'
        '        {"text": "คืนนี้", "start": 2.3, "end": 3.0},\n'
        '        {"text": "มีเพียง", "start": 3.0, "end": 3.8},\n'
        '        {"text": "เราสองคน", "start": 3.8, "end": 4.8}\n'
        "      ]\n"
        "    }\n"
        "  ],\n"
        '  "storyboard": [\n'
        '    {\n'
        '      "start": 0.0,\n'
        '      "end": 6.5,\n'
        '      "scene_type": "twilight_bench",\n'
        '      "mood": "romantic",\n'
        '      "couple_pose": "sitting_bench",\n'
        '      "camera_motion": "slow_push_in"\n'
        "    }\n"
        "  ]\n"
        "}\n"
    )


def _guess_audio_mime(audio_path: Path) -> str:
    ext = audio_path.suffix.lower()
    if ext == ".wav":
        return "audio/wav"
    if ext == ".m4a" or ext == ".mp4":
        return "audio/mp4"
    if ext == ".ogg":
        return "audio/ogg"
    return "audio/mpeg"


def direct_thai_mv(
    vocal_audio_path: Union[str, Path],
    *,
    duration_sec: float,
    song_title: str = "",
    artist: str = "",
    custom_lyrics: str = "",
    mood_override: str = "auto",
    keys: Optional[Sequence[str]] = None,
    timeout: int = 90,
) -> Dict[str, Any]:
    """Run Gemini 2.5 Flash audio-to-lyrics & storyboard direction with strict validation and deterministic fallback."""
    audio_p = Path(vocal_audio_path)
    dur = max(5.0, float(duration_sec or 45.0))
    eff_override = str(mood_override or "auto").strip().lower()
    seed = derive_song_seed(song_title or audio_p.stem, artist)

    pool = list(keys) if keys is not None else get_free_gemini_keys(shuffle=True, exclude_paid_env=True)
    raw_obj: Dict[str, Any] = {}
    used_fallback = False
    model_used = ""
    fallback_reason = ""

    if pool and audio_p.is_file():
        prompt = build_director_prompt(
            song_title=song_title,
            duration_sec=dur,
            custom_lyrics=custom_lyrics,
            mood_override=eff_override,
        )
        b64_audio = base64.b64encode(audio_p.read_bytes()).decode("ascii")
        parts = [
            {"text": prompt},
            {
                "inlineData": {
                    "mimeType": _guess_audio_mime(audio_p),
                    "data": b64_audio,
                }
            },
        ]

        def _validate_director_json(raw_text: str) -> Tuple[bool, Any, str]:
            obj, ok = parse_json_lenient(raw_text, expect="dict")
            if ok and isinstance(obj, dict) and isinstance(obj.get("lyrics"), list):
                return True, obj, ""
            return False, None, "bad_director_json"

        try:
            _, call_meta = generate_content_with_rotation(
                parts=parts,
                models=DIRECTOR_GEMINI_MODELS,
                keys=pool,
                temperature=0.3,
                response_mime_type="application/json",
                timeout=timeout,
                quota_sleep_sec=0.3,
                transient_sleep_sec=0.3,
                validator=_validate_director_json,
            )
            if call_meta.get("ok") and isinstance(call_meta.get("value"), dict):
                raw_obj = call_meta["value"]
                model_used = str(call_meta.get("model") or DIRECTOR_GEMINI_MODELS[0])
            else:
                used_fallback = True
                fallback_reason = str(call_meta.get("error") or "gemini_director_failed")
        except Exception as ex:
            used_fallback = True
            fallback_reason = f"{type(ex).__name__}: {str(ex)[:120]}"
    else:
        used_fallback = True
        fallback_reason = "no_keys_or_audio"

    detected_mood = str(raw_obj.get("detected_mood") or "").strip().lower()
    if eff_override in VALID_MOODS:
        final_mood = eff_override
    elif detected_mood in VALID_MOODS:
        final_mood = detected_mood
    else:
        final_mood = VALID_MOODS[seed % len(VALID_MOODS)]

    final_title = str(song_title or raw_obj.get("song_title") or "เพลงไทย").strip()
    final_artist = str(artist or raw_obj.get("artist") or "").strip()

    lyrics = validate_and_normalize_lyrics(
        raw_obj.get("lyrics"),
        dur,
        custom_lyrics=custom_lyrics,
        mood=final_mood,
    )
    storyboard = validate_and_normalize_storyboard(
        raw_obj.get("storyboard"),
        dur,
        mood=final_mood,
        seed=seed,
    )

    return {
        "song_title": final_title,
        "artist": final_artist,
        "duration_sec": round(dur, 3),
        "seed": seed,
        "detected_mood": final_mood,
        "lyrics": lyrics,
        "storyboard": storyboard,
        "source": "fallback" if used_fallback else f"gemini:{model_used}",
        "used_fallback": used_fallback,
        "fallback_reason": fallback_reason,
    }
