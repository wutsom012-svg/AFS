#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Auto 9:16 highlight Shorts cutter using Gemini Free (`gemini-2.5-flash`) and FFmpeg.

For longform modes (01, 03, 09):
  - Analyzes the episode `.srt` via Gemini Free keys to pick ONE peak 35-55s segment
    with a strong opening hook and cliffhanger ending.
  - Cuts and formats the segment as a 9:16 vertical Short:
      centered sharp video + blurred top/bottom background + CTA badge
      strictly inside the 9:16 Safe Zone (bottom >= 25%, right >= 15%).
  - Writes `<episode>_SHORT.mp4` (and `<episode>_SHORT.srt` when cues exist).
"""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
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

HIGHLIGHT_GEMINI_MODEL = "gemini-4-helium"
HIGHLIGHT_GEMINI_MODELS: Tuple[str, ...] = (
    "gemini-4-helium",
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
)
LONGFORM_HIGHLIGHT_MODES = frozenset({"01", "02", "03", "09"})

MODE_ALIASES: Dict[str, str] = {
    "AUDIOBOOK": "01",
    "DUAL_MOM_SON": "01",
    "BOOK_FILE": "01",
    "TRIPITAKA_SERIES": "02",
    "SUTTACENTRAL": "02",
    "SUTTACENTRAL_VERBATIM": "02",
    "HISTORY_LONGFORM": "03",
    "PROMPT_HISTORY": "03",
    "AUTO_ANIME": "09",
    "ANIME": "09",
    "ANIME_MYSTERY_LEGEND": "09",
}

MIN_HIGHLIGHT_SEC = 35.0
MAX_HIGHLIGHT_SEC = 55.0
DEFAULT_TARGET_SEC = 45.0

DEFAULT_SHORT_WIDTH = 1080
DEFAULT_SHORT_HEIGHT = 1920

SAFE_BOTTOM_MIN_RATIO = 0.25
SAFE_RIGHT_MIN_RATIO = 0.15
SAFE_LEFT_RATIO = 0.05
SAFE_TOP_RATIO = 0.10

DEFAULT_CTA_TEXT = "ดูตอนเต็มได้ที่ช่อง"

_TENSION_KEYWORDS: Tuple[str, ...] = (
    "ความลับ",
    "จุดเปลี่ยน",
    "ทว่า",
    "แต่แล้ว",
    "ความจริง",
    "ทำไม",
    "หรือว่า",
    "ทันใดนั้น",
    "อันตราย",
    "สุดท้าย",
    "ชะตา",
    "วิกฤต",
    "คำตอบ",
    "?",
)


@dataclass(frozen=True)
class SafeZone9x16:
    """Pixel geometry for the 9:16 vertical UI safe zone."""

    width: int
    height: int
    margin_left_px: int
    margin_right_px: int
    margin_bottom_px: int
    margin_top_px: int
    safe_x_min: int
    safe_x_max: int
    safe_y_min: int
    safe_y_max: int
    safe_text_max_width: int

    def to_dict(self) -> Dict[str, int]:
        return asdict(self)


def normalize_mode_code(mode: str) -> str:
    """Normalize a channel mode alias or numeric code to two-digit format."""
    raw = str(mode or "").strip()
    if not raw:
        return ""
    up = raw.upper()
    if up in MODE_ALIASES:
        return MODE_ALIASES[up]
    if raw.isdigit():
        return raw.zfill(2) if len(raw) == 1 else raw
    return raw


def is_longform_mode(mode: str) -> bool:
    """Return True when `mode` is one of the longform highlight-eligible modes (01, 03, 09)."""
    return normalize_mode_code(mode) in LONGFORM_HIGHLIGHT_MODES


def _clean_thai_punctuation(text: Any) -> str:
    """Collapse stacked `?`/`!` marks per AGENTS.md and normalize inline whitespace."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = re.sub(r"[?？]{2,}", "?", s)
    s = re.sub(r"[!！]{2,}", "!", s)
    return s.strip()


def _parse_srt_timestamp(ts_str: str) -> float:
    m = re.match(r"^\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*$", str(ts_str or ""))
    if not m:
        return 0.0
    h = int(m.group(1))
    mi = int(m.group(2))
    s = int(m.group(3))
    ms = int(m.group(4).ljust(3, "0"))
    return h * 3600.0 + mi * 60.0 + s + ms / 1000.0


def _parse_time_value(val: Any) -> Optional[float]:
    """Parse seconds from float/int or `MM:SS(.ms)` / `HH:MM:SS(.ms)` strings."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        return num if math.isfinite(num) else None
    raw = str(val).strip()
    if not raw:
        return None
    try:
        num = float(raw)
        return num if math.isfinite(num) else None
    except ValueError:
        pass
    m_hms = re.match(r"^(\d+):(\d{1,2}):(\d{1,2})(?:[,.](\d{1,3}))?$", raw)
    if m_hms:
        h, mi, s = int(m_hms.group(1)), int(m_hms.group(2)), int(m_hms.group(3))
        ms = int((m_hms.group(4) or "0").ljust(3, "0"))
        return h * 3600.0 + mi * 60.0 + s + ms / 1000.0
    m_ms = re.match(r"^(\d+):(\d{1,2})(?:[,.](\d{1,3}))?$", raw)
    if m_ms:
        mi, s = int(m_ms.group(1)), int(m_ms.group(2))
        ms = int((m_ms.group(3) or "0").ljust(3, "0"))
        return mi * 60.0 + s + ms / 1000.0
    return None


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as SRT timestamp `HH:MM:SS,mmm`."""
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    h, rem = divmod(total_ms, 3_600_000)
    mi, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{mi:02d}:{s:02d},{ms:03d}"


def _format_ass_timestamp(seconds: float) -> str:
    total_cs = max(0, int(round(float(seconds) * 100.0)))
    h, rem = divmod(total_cs, 360_000)
    mi, rem = divmod(rem, 6_000)
    s, cs = divmod(rem, 100)
    return f"{h:d}:{mi:02d}:{s:02d}.{cs:02d}"


def _format_mm_ss(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    mi = int(sec // 60)
    rem = sec - mi * 60
    return f"{mi:02d}:{rem:04.1f}"


def parse_srt(srt_text: str) -> List[Dict[str, Any]]:
    """Parse SRT subtitle text into normalized cue dictionaries."""
    cleaned = str(srt_text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return []
    blocks = re.split(r"\r?\n\s*\r?\n", cleaned)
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
        start_sec = _parse_srt_timestamp(left)
        end_sec = _parse_srt_timestamp(right)
        if end_sec <= start_sec:
            continue
        cue_index = len(entries) + 1
        if ts_idx > 0 and lines[0].isdigit():
            cue_index = int(lines[0])
        text = " ".join(lines[ts_idx + 1 :]).strip()
        if not text:
            continue
        entries.append(
            {
                "index": cue_index,
                "start_sec": round(start_sec, 3),
                "end_sec": round(end_sec, 3),
                "text": text,
            }
        )
    return entries


_THAI_NO_ORPHAN_PREFIXES = frozenset({
    "ความ", "การ", "ผู้", "ไม่", "ที่", "ซึ่ง", "อัน", "จึง", "และ", "หรือ",
    "แต่", "เมื่อ", "เพราะ", "จะ", "ได้", "ใน", "ของ", "จาก", "กับ", "เพื่อ",
    "โดย", "แห่ง", "อย่าง", "เป็น", "มี", "ถูก", "ถือ",
})


def _merge_thai_non_orphan_tokens(tokens: List[str]) -> List[str]:
    """Keep Thai leading prefixes/connectors attached to the following token (and 'ถือ' + 'มั่น')."""
    merged: List[str] = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if not tok.isspace() and i + 1 < n and not tokens[i + 1].isspace():
            nxt = tokens[i + 1]
            if tok in _THAI_NO_ORPHAN_PREFIXES or (tok.endswith("ถือ") and nxt.startswith("มั่น")):
                merged.append(tok + nxt)
                i += 2
                continue
        merged.append(tok)
        i += 1
    return merged


def _trim_partial_cue_text(text: str, start_frac: float, end_frac: float) -> str:
    """Proportionally slice a long source cue's Thai tokens when only part of the cue overlaps the cut window."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    f0 = max(0.0, min(1.0, float(start_frac)))
    f1 = max(f0, min(1.0, float(end_frac)))
    if f1 - f0 >= 0.85:
        return raw
    toks = _merge_thai_non_orphan_tokens(_tokenize_thai_text(raw))
    if len(toks) <= 2:
        return raw
    i0 = max(0, min(len(toks) - 1, int(round(f0 * len(toks)))))
    i1 = max(i0 + 1, min(len(toks), int(round(f1 * len(toks)))))
    while i0 > 0 and toks[i0].isspace():
        i0 -= 1
    while i1 < len(toks) and toks[i1 - 1].isspace():
        i1 += 1
    # Avoid ending on a dangling Thai prefix word
    while i1 > i0 + 1 and toks[i1 - 1].strip() in _THAI_NO_ORPHAN_PREFIXES:
        i1 -= 1
    sliced = "".join(toks[i0:i1]).strip()
    return re.sub(r"\s+", " ", sliced).strip() if sliced else raw


def slice_srt_entries(
    entries: Sequence[Dict[str, Any]],
    start_sec: float,
    end_sec: float,
) -> List[Dict[str, Any]]:
    """Filter SRT cues overlapping `[start_sec, end_sec]`, trim partial cues, shift to 0-based, and re-index."""
    lo = float(start_sec)
    hi = float(end_sec)
    win_dur = max(0.0, hi - lo)
    if win_dur <= 0.0:
        return []
    sliced: List[Dict[str, Any]] = []
    for entry in entries:
        e_start = float(entry.get("start_sec", 0.0))
        e_end = float(entry.get("end_sec", 0.0))
        if e_end <= lo or e_start >= hi:
            continue
        new_start = max(0.0, e_start - lo)
        new_end = min(win_dur, e_end - lo)
        if new_end <= new_start:
            continue
        txt = str(entry.get("text") or "").strip()
        if not txt:
            continue
        orig_dur = e_end - e_start
        ov_dur = min(e_end, hi) - max(e_start, lo)
        if orig_dur > 0.0 and (ov_dur / orig_dur) < 0.85:
            f0 = max(0.0, (lo - e_start) / orig_dur)
            f1 = min(1.0, (hi - e_start) / orig_dur)
            txt = _trim_partial_cue_text(txt, f0, f1)
        if not txt:
            continue
        sliced.append(
            {
                "index": len(sliced) + 1,
                "start_sec": round(new_start, 3),
                "end_sec": round(new_end, 3),
                "text": txt,
            }
        )
    return sliced


def render_srt(entries: Sequence[Dict[str, Any]]) -> str:
    """Serialize normalized SRT cue dictionaries into standard UTF-8 SRT text."""
    blocks: List[str] = []
    for i, entry in enumerate(entries, start=1):
        start_ts = format_srt_timestamp(float(entry.get("start_sec", 0.0)))
        end_ts = format_srt_timestamp(float(entry.get("end_sec", 0.0)))
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        blocks.append(f"{i}\n{start_ts} --> {end_ts}\n{text}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""


_THAI_COMBINING_RE = re.compile(r"[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]")


def _split_long_token_thai_safe(token: str, max_chars: int) -> List[str]:
    """Break an oversized token into <= max_chars chunks without splitting Thai combining marks."""
    cap = max(1, int(max_chars))
    s = str(token or "")
    if len(s) <= cap:
        return [s] if s else []
    out: List[str] = []
    pos = 0
    n = len(s)
    while pos < n:
        end = min(n, pos + cap)
        if end < n:
            cut = end
            while cut > pos + 1 and _THAI_COMBINING_RE.match(s[cut]):
                cut -= 1
            if cut == pos + 1 and _THAI_COMBINING_RE.match(s[cut]):
                while cut < n and _THAI_COMBINING_RE.match(s[cut]):
                    cut += 1
            end = cut
        out.append(s[pos:end])
        pos = end
    return out


def _tokenize_thai_text(text: str) -> List[str]:
    """Tokenize Thai/mixed text via pythainlp when installed, else whitespace + combining-mark-safe fallback."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return []
    try:
        from pythainlp.tokenize import word_tokenize  # type: ignore[import-not-found]

        toks = [t for t in word_tokenize(cleaned, engine="newmm", keep_whitespace=True) if t]
        if toks:
            return toks
    except Exception:
        pass
    return re.findall(r"\s+|\S+", cleaned)


def _wrap_text_lines_vertical(text: str, max_chars_per_line: int = 20) -> List[str]:
    cap = max(4, int(max_chars_per_line))
    tokens = _merge_thai_non_orphan_tokens(_tokenize_thai_text(text))
    if not tokens:
        return []
    lines: List[str] = []
    cur = ""
    for tok in tokens:
        if tok.isspace():
            if cur and len(cur) + 1 <= cap:
                cur += " "
            elif cur:
                lines.append(cur.rstrip())
                cur = ""
            continue
        pieces = _split_long_token_thai_safe(tok, cap)
        for pc in pieces:
            if not cur:
                cur = pc
            elif len(cur) + len(pc) <= cap:
                cur += pc
            else:
                if cur.strip():
                    lines.append(cur.rstrip())
                cur = pc.lstrip()
    if cur.strip():
        lines.append(cur.rstrip())
    return [ln.strip() for ln in lines if ln.strip()]


def rechunk_srt_entries_for_vertical(
    entries: Sequence[Dict[str, Any]],
    max_chars_per_line: int = 20,
    max_lines: int = 2,
) -> List[Dict[str, Any]]:
    """Split SRT cue entries into compact vertical chunks (<= max_lines lines, <= max_chars_per_line chars/line)."""
    line_cap = max(4, int(max_chars_per_line))
    max_ln = max(1, int(max_lines))
    out: List[Dict[str, Any]] = []

    for entry in entries or ():
        s_t = float(entry.get("start_sec", 0.0))
        e_t = float(entry.get("end_sec", 0.0))
        txt = _clean_thai_punctuation(entry.get("text") or "")
        if not txt or e_t <= s_t:
            continue
        lines = _wrap_text_lines_vertical(txt, max_chars_per_line=line_cap)
        if not lines:
            continue
        chunks = [
            "\n".join(lines[i : i + max_ln])
            for i in range(0, len(lines), max_ln)
        ]
        # Rebalance or trim trailing tiny orphan chunk (e.g. lone prefix 'ความ')
        if len(chunks) >= 2:
            last_flat = re.sub(r"\s+", "", chunks[-1])
            if last_flat in _THAI_NO_ORPHAN_PREFIXES:
                chunks.pop()
            elif len(last_flat) <= 6:
                comb_lines = _wrap_text_lines_vertical(
                    (chunks[-2].replace("\n", " ") + " " + chunks[-1].replace("\n", " ")).strip(),
                    max_chars_per_line=line_cap,
                )
                if len(comb_lines) <= max_ln:
                    chunks[-2] = "\n".join(comb_lines)
                    chunks.pop()
                elif len(comb_lines) >= 3:
                    mid = (len(comb_lines) + 1) // 2
                    left_ch = "\n".join(comb_lines[:mid][:max_ln])
                    right_ch = "\n".join(comb_lines[mid:][:max_ln])
                    if len(re.sub(r"\s+", "", right_ch)) > 6:
                        chunks[-2] = left_ch
                        chunks[-1] = right_ch
                    elif re.sub(r"\s+", "", right_ch) in _THAI_NO_ORPHAN_PREFIXES:
                        chunks.pop()
        if len(chunks) == 1:
            out.append(
                {
                    "index": len(out) + 1,
                    "start_sec": round(s_t, 3),
                    "end_sec": round(e_t, 3),
                    "text": chunks[0],
                }
            )
            continue

        weights = [max(1, len(re.sub(r"\s+", "", ch))) for ch in chunks]
        total_w = float(sum(weights))
        dur = e_t - s_t
        cur_t = s_t
        for ci, (ch_txt, w) in enumerate(zip(chunks, weights)):
            if ci == len(chunks) - 1:
                nxt_t = e_t
            else:
                nxt_t = cur_t + dur * (float(w) / total_w)
                nxt_t = max(cur_t + 0.05, min(e_t - 0.05 * (len(chunks) - 1 - ci), nxt_t))
                if nxt_t <= cur_t:
                    nxt_t = min(e_t, cur_t + 0.01)
            if nxt_t <= cur_t:
                continue
            out.append(
                {
                    "index": len(out) + 1,
                    "start_sec": round(cur_t, 3),
                    "end_sec": round(nxt_t, 3),
                    "text": ch_txt,
                }
            )
            cur_t = nxt_t
    # Final orphan pass across entry boundaries (drop ultra-short dangling prefix word at end)
    if len(out) >= 2:
        last_txt = re.sub(r"\s+", "", str(out[-1].get("text") or ""))
        last_dur = float(out[-1]["end_sec"]) - float(out[-1]["start_sec"])
        if last_txt in _THAI_NO_ORPHAN_PREFIXES or (len(last_txt) <= 5 and last_dur < 0.55):
            prev_end = out[-1]["end_sec"]
            out.pop()
            out[-1]["end_sec"] = prev_end
            for i, it in enumerate(out, start=1):
                it["index"] = i
    return out


def rechunk_srt_for_vertical(
    srt_text: str,
    max_chars_per_line: int = 20,
    max_lines: int = 2,
) -> str:
    """Re-chunk raw SRT text into short 9:16 vertical cues (<= max_lines lines per cue)."""
    parsed = parse_srt(srt_text)
    if not parsed:
        return ""
    rechunked = rechunk_srt_entries_for_vertical(
        parsed,
        max_chars_per_line=max_chars_per_line,
        max_lines=max_lines,
    )
    return render_srt(rechunked)


def compute_safe_zone_9x16(
    width: int = DEFAULT_SHORT_WIDTH,
    height: int = DEFAULT_SHORT_HEIGHT,
) -> SafeZone9x16:
    """Compute pixel bounds enforcing bottom >= 25% (>=350px @1920) and right >= 15% (>=164px @1080)."""
    w = int(width)
    h = int(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid frame dimensions: {w}x{h}")
    margin_left = int(w * SAFE_LEFT_RATIO)
    margin_right = max(math.ceil(w * SAFE_RIGHT_MIN_RATIO), math.ceil(w * (164.0 / 1080.0)))
    margin_bottom = max(math.ceil(h * SAFE_BOTTOM_MIN_RATIO), math.ceil(h * (350.0 / 1920.0)))
    margin_top = int(h * SAFE_TOP_RATIO)
    safe_x_max = w - margin_right
    safe_y_max = h - margin_bottom
    return SafeZone9x16(
        width=w,
        height=h,
        margin_left_px=margin_left,
        margin_right_px=margin_right,
        margin_bottom_px=margin_bottom,
        margin_top_px=margin_top,
        safe_x_min=margin_left,
        safe_x_max=safe_x_max,
        safe_y_min=margin_top,
        safe_y_max=safe_y_max,
        safe_text_max_width=max(1, safe_x_max - margin_left),
    )


def validate_box_in_safe_zone(
    x: float,
    y: float,
    box_w: float,
    box_h: float,
    *,
    width: int = DEFAULT_SHORT_WIDTH,
    height: int = DEFAULT_SHORT_HEIGHT,
) -> None:
    """Raise ValueError if a text/overlay box violates 9:16 Safe Zone margins."""
    w = float(width)
    h = float(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid frame dimensions: {width}x{height}")
    if x < 0 or y < 0:
        raise ValueError(f"Box origin out of frame bounds: x={x}, y={y}")
    bottom_clearance_ratio = (h - (y + box_h)) / h
    right_clearance_ratio = (w - (x + box_w)) / w
    if bottom_clearance_ratio + 1e-9 < SAFE_BOTTOM_MIN_RATIO:
        raise ValueError(
            f"Box violates 9:16 bottom safe zone: {bottom_clearance_ratio * 100:.1f}% < 25.0%"
        )
    if right_clearance_ratio + 1e-9 < SAFE_RIGHT_MIN_RATIO:
        raise ValueError(
            f"Box violates 9:16 right safe zone: {right_clearance_ratio * 100:.1f}% < 15.0%"
        )


def normalize_highlight_window(
    start_sec: float,
    end_sec: float,
    total_duration: float,
    *,
    min_sec: float = MIN_HIGHLIGHT_SEC,
    max_sec: float = MAX_HIGHLIGHT_SEC,
    target_sec: float = DEFAULT_TARGET_SEC,
) -> Tuple[float, float]:
    """Clamp `(start_sec, end_sec)` strictly into `[min_sec, max_sec]` and `[0, total_duration]`."""
    lo_len = max(1.0, float(min_sec))
    hi_len = max(lo_len, float(max_sec))
    tgt_len = min(hi_len, max(lo_len, float(target_sec)))
    tot = float(total_duration) if total_duration is not None and math.isfinite(total_duration) else 0.0

    s = float(start_sec) if math.isfinite(start_sec) else 0.0
    e = float(end_sec) if math.isfinite(end_sec) else 0.0
    s = max(0.0, s)

    if tot <= 0.0:
        if e <= s:
            return round(s, 3), round(s + tgt_len, 3)
        dur = e - s
        if dur < lo_len:
            e = s + lo_len
        elif dur > hi_len:
            e = s + hi_len
        return round(s, 3), round(e, 3)

    if tot <= lo_len:
        return 0.0, round(tot, 3)

    cap_len = min(hi_len, tot)
    s = min(s, max(0.0, tot - lo_len))
    e = max(s, min(e, tot))

    dur = e - s
    if dur <= 0.0:
        e = min(tot, s + min(tgt_len, cap_len))
        dur = e - s

    if dur < lo_len:
        e = min(tot, s + lo_len)
        if e - s < lo_len:
            s = max(0.0, e - lo_len)
    elif dur > cap_len:
        e = s + cap_len

    return round(s, 3), round(e, 3)


def build_highlight_prompt(
    entries: Sequence[Dict[str, Any]],
    *,
    mode: str = "",
    title: str = "",
    min_sec: float = MIN_HIGHLIGHT_SEC,
    max_sec: float = MAX_HIGHLIGHT_SEC,
) -> str:
    """Build a strict JSON prompt for `gemini-2.5-flash` to pick the peak 35-55s highlight."""
    lines: List[str] = []
    used_chars = 0
    max_chars = 12_000
    for entry in entries:
        line = f"[{_format_mm_ss(float(entry['start_sec']))}-{_format_mm_ss(float(entry['end_sec']))}] {entry['text']}"
        if used_chars + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used_chars += len(line) + 1
    srt_block = "\n".join(lines) if lines else "(ไม่มีข้อความ SRT)"
    mode_code = normalize_mode_code(mode)
    return (
        "คุณคือบรรณาธิการตัดต่อ Shorts/Reels/TikTok มืออาชีพ\n"
        f"อ่านซับไตเติล .srt ด้านล่าง แล้วคัด 1 ช่วงที่พีคที่สุดความยาว {int(min_sec)}-{int(max_sec)} วินาที\n"
        "เงื่อนไขสำคัญ:\n"
        "- วินาทีแรกของช่วงที่เลือกต้องเป็น Hook ที่แรงและหยุดนิ้วได้ทันที\n"
        "- ช่วงจบต้องค้างคา (Cliffhanger) หรือทิ้งปมให้คนอยากกดไปดูตอนเต็ม\n"
        f"- ความยาว (end_sec - start_sec) ต้องอยู่ระหว่าง {min_sec:.0f} ถึง {max_sec:.0f} วินาทีเท่านั้น\n"
        "- ห้ามใส่เครื่องหมาย ? หรือ ! ซ้อนกัน (เช่น ?? หรือ !!)\n"
        "- ส่งออกเป็น JSON object เท่านั้น ห้ามมีข้อความอื่นปน\n\n"
        f"โหมดช่อง: {mode_code or '-'}\n"
        f"ชื่อตอน: {title or '-'}\n"
        f"ซับไตเติลพร้อมเวลา:\n{srt_block}\n\n"
        "รูปแบบ JSON ที่ต้องการ:\n"
        "{\n"
        '  "start_sec": 30.0,\n'
        '  "end_sec": 75.0,\n'
        '  "hook_text": "ประโยคพาดหัวสั้นๆ ไม่เกิน 35 ตัวอักษร",\n'
        '  "cta_text": "ดูตอนเต็มได้ที่ช่อง",\n'
        '  "reason": "เหตุผลสั้นๆ ว่าทำไมช่วงนี้พีคที่สุด"\n'
        "}"
    )


def fallback_select_highlight(
    entries: Sequence[Dict[str, Any]],
    *,
    total_duration: Optional[float] = None,
    min_sec: float = MIN_HIGHLIGHT_SEC,
    max_sec: float = MAX_HIGHLIGHT_SEC,
    target_sec: float = DEFAULT_TARGET_SEC,
    title: str = "",
    reason: str = "",
) -> Dict[str, Any]:
    """Deterministically select the strongest 35-55s SRT window when Gemini is unavailable."""
    inferred_dur = max((float(e.get("end_sec", 0.0)) for e in entries), default=0.0)
    tot = float(total_duration) if (total_duration is not None and total_duration > 0) else inferred_dur

    best_start = 0.0
    best_end = target_sec
    best_score = -1.0
    hook_text = _clean_thai_punctuation(title)[:38]

    if entries:
        eff_target = min(max_sec, max(min_sec, target_sec))
        for idx, anchor in enumerate(entries):
            cand_s = float(anchor.get("start_sec", 0.0))
            if tot > 0 and cand_s >= tot:
                continue
            cand_s, cand_e = normalize_highlight_window(
                cand_s,
                cand_s + eff_target,
                tot,
                min_sec=min_sec,
                max_sec=max_sec,
                target_sec=eff_target,
            )
            win_entries = [
                e for e in entries if float(e["end_sec"]) > cand_s and float(e["start_sec"]) < cand_e
            ]
            if not win_entries:
                continue
            joined = " ".join(str(e["text"]) for e in win_entries)
            kw_hits = sum(joined.count(kw) for kw in _TENSION_KEYWORDS)
            mid_ratio = ((cand_s + cand_e) * 0.5 / tot) if tot > 0 else 0.5
            # Slightly favor middle-to-climax windows when longform exceeds 60s.
            pos_bonus = 2.0 if (tot > 60.0 and 0.2 <= mid_ratio <= 0.85) else 0.0
            density = len(joined) / max(1.0, cand_e - cand_s)
            score = kw_hits * 5.0 + density * 0.25 + pos_bonus + len(win_entries) * 0.5
            if score > best_score:
                best_score = score
                best_start, best_end = cand_s, cand_e
                first_txt = _clean_thai_punctuation(win_entries[0]["text"])
                if first_txt:
                    hook_text = first_txt[:38].rstrip(" ,.;:-")
            if idx >= 120:
                break
    else:
        best_start, best_end = normalize_highlight_window(
            0.0, target_sec, tot, min_sec=min_sec, max_sec=max_sec, target_sec=target_sec
        )

    out_reason = f"fallback:{reason}" if reason else "fallback:heuristic"
    return {
        "start_sec": round(best_start, 3),
        "end_sec": round(best_end, 3),
        "duration_sec": round(best_end - best_start, 3),
        "hook_text": hook_text,
        "cta_text": DEFAULT_CTA_TEXT,
        "reason": _clean_thai_punctuation(out_reason),
        "source": "fallback",
        "model": "",
    }


def select_highlight_segment(
    srt_path: Optional[Union[str, Path]] = None,
    *,
    srt_text: str = "",
    mode: str = "",
    title: str = "",
    total_duration: Optional[float] = None,
    min_sec: float = MIN_HIGHLIGHT_SEC,
    max_sec: float = MAX_HIGHLIGHT_SEC,
    keys: Optional[Sequence[str]] = None,
    model: str = HIGHLIGHT_GEMINI_MODEL,
    timeout: int = 45,
) -> Dict[str, Any]:
    """Select one peak 35-55s highlight window via Gemini Free (`gemini-2.5-flash`) with fallback."""
    raw_srt = str(srt_text or "")
    if not raw_srt and srt_path is not None and Path(srt_path).is_file():
        raw_srt = Path(srt_path).read_text(encoding="utf-8")

    entries = parse_srt(raw_srt)
    inferred_dur = max((float(e["end_sec"]) for e in entries), default=0.0)
    eff_total_dur = (
        float(total_duration)
        if (total_duration is not None and total_duration > 0)
        else inferred_dur
    )

    pool = (
        list(keys)
        if keys is not None
        else get_free_gemini_keys(shuffle=True, exclude_paid_env=True)
    )
    if not pool:
        print("⚠️ [HighlightCutter] no free Gemini API keys found -> using heuristic fallback", flush=True)
        return fallback_select_highlight(
            entries,
            total_duration=eff_total_dur,
            min_sec=min_sec,
            max_sec=max_sec,
            title=title,
            reason="no_keys",
        )

    prompt = build_highlight_prompt(entries, mode=mode, title=title, min_sec=min_sec, max_sec=max_sec)

    def _validate_highlight_json(raw_t: str) -> Tuple[bool, Any, str]:
        obj, ok = parse_json_lenient(raw_t, expect="dict")
        if not ok or not isinstance(obj, dict):
            return False, None, "bad_json"
        s_val = _parse_time_value(obj.get("start_sec"))
        e_val = _parse_time_value(obj.get("end_sec"))
        if s_val is None or e_val is None:
            return False, None, "missing_timestamps"
        return True, obj, ""

    models_chain = tuple(dict.fromkeys([m for m in (model, *HIGHLIGHT_GEMINI_MODELS) if m]))
    try:
        _, call_meta = generate_content_with_rotation(
            prompt,
            models=models_chain,
            keys=pool,
            temperature=0.3,
            response_mime_type="application/json",
            timeout=timeout,
            quota_sleep_sec=0.0,
            transient_sleep_sec=0.0,
            validator=_validate_highlight_json,
        )
    except Exception as ex:
        err = f"{type(ex).__name__}: {str(ex)[:100]}"
        print(f"⚠️ [HighlightCutter] Gemini exception ({err}) -> using heuristic fallback", flush=True)
        return fallback_select_highlight(
            entries,
            total_duration=eff_total_dur,
            min_sec=min_sec,
            max_sec=max_sec,
            title=title,
            reason=err,
        )

    if not call_meta.get("ok") or not isinstance(call_meta.get("value"), dict):
        err = str(call_meta.get("error") or "api_failed")
        print(f"⚠️ [HighlightCutter] Gemini failed ({err}) -> using heuristic fallback", flush=True)
        return fallback_select_highlight(
            entries,
            total_duration=eff_total_dur,
            min_sec=min_sec,
            max_sec=max_sec,
            title=title,
            reason=err,
        )

    obj = call_meta["value"]
    raw_start = _parse_time_value(obj.get("start_sec"))
    raw_end = _parse_time_value(obj.get("end_sec"))
    start_sec, end_sec = normalize_highlight_window(
        raw_start if raw_start is not None else 0.0,
        raw_end if raw_end is not None else DEFAULT_TARGET_SEC,
        eff_total_dur,
        min_sec=min_sec,
        max_sec=max_sec,
    )
    used_model = str(call_meta.get("model") or model)
    cta = _clean_thai_punctuation(obj.get("cta_text")) or DEFAULT_CTA_TEXT
    hook = _clean_thai_punctuation(obj.get("hook_text")) or _clean_thai_punctuation(title)[:38]
    why = _clean_thai_punctuation(obj.get("reason"))
    return {
        "start_sec": start_sec,
        "end_sec": end_sec,
        "duration_sec": round(end_sec - start_sec, 3),
        "hook_text": hook,
        "cta_text": cta,
        "reason": why,
        "source": f"gemini:{used_model}",
        "model": used_model,
    }


def _escape_ass_text(text: str) -> str:
    s = str(text or "").replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    s = s.replace("\r\n", "\\N").replace("\n", "\\N").replace("\r", "\\N")
    return s


def _wrap_overlay_text(text: str, max_chars: int = 24, max_lines: int = 2) -> str:
    clean = _clean_thai_punctuation(text)
    if not clean:
        return ""
    lines = _wrap_text_lines_vertical(clean, max_chars_per_line=max_chars)
    return "\n".join(lines[:max_lines]) if lines else clean


def _snap_window_to_cues(
    entries: Sequence[Dict[str, Any]],
    start_sec: float,
    end_sec: float,
    total_dur: float,
    *,
    min_sec: float = MIN_HIGHLIGHT_SEC,
    max_sec: float = MAX_HIGHLIGHT_SEC,
    max_shift_sec: float = 6.0,
) -> Tuple[float, float]:
    """Snap (start_sec, end_sec) to nearby complete SRT cue boundaries when staying within [min_sec, max_sec]."""
    s = float(start_sec)
    e = float(end_sec)
    if len(entries) < 3:
        return s, e

    starts = [float(x.get("start_sec", 0.0)) for x in entries]
    ends = [float(x.get("end_sec", 0.0)) for x in entries]
    cand_starts = [st for st in starts if abs(st - s) <= max_shift_sec]
    cand_ends = [en for en in ends if abs(en - e) <= max_shift_sec]
    if not cand_starts:
        cand_starts = [s]
    if not cand_ends:
        cand_ends = [e]

    best_pair: Optional[Tuple[float, float]] = None
    best_dist = float("inf")
    tot = float(total_dur) if total_dur and total_dur > 0 else max(ends, default=e)
    for cs in cand_starts:
        for ce in cand_ends:
            if cs < 0.0 or ce > tot + 0.05:
                continue
            dur = ce - cs
            if dur + 1e-6 < min_sec or dur - 1e-6 > max_sec:
                continue
            dist = abs(cs - s) + abs(ce - e)
            if dist < best_dist:
                best_dist = dist
                best_pair = (round(cs, 3), round(min(tot, ce), 3))
    return best_pair if best_pair is not None else (s, e)


def write_safe_zone_ass(
    entries: Sequence[Dict[str, Any]],
    out_ass_path: Union[str, Path],
    *,
    width: int = DEFAULT_SHORT_WIDTH,
    height: int = DEFAULT_SHORT_HEIGHT,
    font_name: str = "Loma",
    font_size: int = 62,
    margin_v: Optional[int] = None,
    margin_r: Optional[int] = None,
    hook_text: str = "",
    cta_text: str = "",
    clip_duration: float = 0.0,
) -> Path:
    """Write a HarfBuzz-shaped Loma ASS subtitle file (subtitles + top opening Hook + closing CTA) inside 9:16 Safe Zone."""
    sz = compute_safe_zone_9x16(width=width, height=height)
    eff_margin_r = max(sz.margin_right_px, math.ceil(width * 0.156)) if margin_r is None else int(margin_r)
    eff_margin_v = max(sz.margin_bottom_px, math.ceil(height * 0.258)) if margin_v is None else int(margin_v)

    if eff_margin_r < sz.margin_right_px:
        raise ValueError(
            f"ASS MarginR={eff_margin_r}px violates 9:16 right safe zone (>= {sz.margin_right_px}px)"
        )
    if eff_margin_v < sz.margin_bottom_px:
        raise ValueError(
            f"ASS MarginV={eff_margin_v}px violates 9:16 bottom safe zone (>= {sz.margin_bottom_px}px)"
        )

    eff_margin_l = sz.margin_left_px
    top_margin_v = int(round(height * 0.091))
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {sz.width}\n"
        f"PlayResY: {sz.height}\n"
        "ScaledBorderAndShadow: yes\n"
        "WrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font_name},{int(font_size)},&H00FFFFFF,&H0000FFFF,&H00000000,&H96000000,"
        f"-1,0,0,0,100,100,0,0,1,5,2,2,{eff_margin_l},{eff_margin_r},{eff_margin_v},1\n"
        f"Style: Hook,{font_name},56,&H00FFFFFF,&H0000FFFF,&H00000000,&H96000000,"
        f"-1,0,0,0,100,100,0,0,1,6,3,8,{eff_margin_l},{eff_margin_r},{top_margin_v},1\n"
        f"Style: CTA,{font_name},50,&H007CE8FF,&H0000FFFF,&H00000000,&H96000000,"
        f"-1,0,0,0,100,100,0,0,1,6,3,8,{eff_margin_l},{eff_margin_r},{top_margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events: List[str] = []
    max_entry_end = max((float(e.get("end_sec", 0.0)) for e in entries), default=0.0)
    eff_dur = float(clip_duration) if (clip_duration and clip_duration > 0) else max_entry_end

    clean_hook = _wrap_overlay_text(hook_text, max_chars=24, max_lines=2)
    if clean_hook and eff_dur > 0.2:
        hk_end = min(4.5, eff_dur)
        events.append(
            f"Dialogue: 1,{_format_ass_timestamp(0.0)},{_format_ass_timestamp(hk_end)},Hook,,0,0,0,,{_escape_ass_text(clean_hook)}"
        )

    clean_cta = _wrap_overlay_text(cta_text, max_chars=24, max_lines=2)
    if clean_cta and eff_dur > 0.2:
        if eff_dur >= 11.0:
            cta_start = max(5.0, eff_dur - 6.0)
        else:
            cta_start = max(4.6 if (clean_hook and eff_dur > 5.0) else 0.0, eff_dur - 5.0)
        if cta_start < eff_dur - 0.1:
            events.append(
                f"Dialogue: 1,{_format_ass_timestamp(cta_start)},{_format_ass_timestamp(eff_dur)},CTA,,0,0,0,,{_escape_ass_text(clean_cta)}"
            )

    for entry in entries:
        st = _format_ass_timestamp(float(entry.get("start_sec", 0.0)))
        et = _format_ass_timestamp(float(entry.get("end_sec", 0.0)))
        txt = _escape_ass_text(str(entry.get("text") or "").strip())
        if not txt:
            continue
        events.append(f"Dialogue: 0,{st},{et},Default,,0,0,0,,{txt}")

    p_out = Path(out_ass_path)
    p_out.parent.mkdir(parents=True, exist_ok=True)
    p_out.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return p_out


def _escape_ffmpeg_filter_value(val: str) -> str:
    s = str(val or "").replace("\\", "\\\\")
    s = s.replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
    return s


def _resolve_thai_font_path(font_path: Optional[Union[str, Path]] = None) -> Optional[Path]:
    if font_path is not None:
        fp = Path(font_path)
        return fp if fp.is_file() else None
    try:
        from auto_thumbnail_engine import find_thai_font

        return find_thai_font()
    except Exception:
        return None


def build_short_filter_complex(
    *,
    width: int = DEFAULT_SHORT_WIDTH,
    height: int = DEFAULT_SHORT_HEIGHT,
    ass_path: Optional[Union[str, Path]] = None,
    cta_text: str = DEFAULT_CTA_TEXT,
    hook_text: str = "",
    font_path: Optional[Union[str, Path]] = None,
    overlays_in_ass: bool = False,
    clip_duration: float = 0.0,
) -> str:
    """Build clean full-bleed 9:16 center-crop FFmpeg filter_complex with HarfBuzz ASS overlays (or timed drawtext fallback)."""
    sz = compute_safe_zone_9x16(width=width, height=height)
    w, h = sz.width, sz.height

    chains: List[str] = [
        f"[0:v]scale=-1:{h},crop={w}:{h},setsar=1[base]",
    ]

    cur = "[base]"
    post_filters: List[str] = []

    resolved_font = _resolve_thai_font_path(font_path)
    if ass_path is not None:
        esc_ass = _escape_ffmpeg_filter_value(str(Path(ass_path).as_posix()))
        fontsdir_opt = ""
        if resolved_font is not None and resolved_font.parent.is_dir():
            fontsdir_opt = f":fontsdir='{_escape_ffmpeg_filter_value(str(resolved_font.parent.as_posix()))}'"
        post_filters.append(f"subtitles='{esc_ass}'{fontsdir_opt}")

    if ass_path is not None and overlays_in_ass:
        chains.append(f"{cur}{','.join(post_filters)}[vout]")
        return ";".join(chains)

    font_opt = (
        f"fontfile='{_escape_ffmpeg_filter_value(str(resolved_font.as_posix()))}':"
        if resolved_font is not None
        else ""
    )

    safe_x_expr = f"max({sz.margin_left_px},min((w*0.85+{sz.margin_left_px}-tw)/2,w*0.85-tw))"
    top_y = int(round(h * 0.10))
    eff_dur = float(clip_duration) if (clip_duration and clip_duration > 0) else 0.0

    clean_hook = _clean_thai_punctuation(hook_text)
    if clean_hook:
        esc_hook = _escape_ffmpeg_filter_value(clean_hook)
        hk_enable = ":enable='between(t,0,4.5)'"
        post_filters.append(
            f"drawtext={font_opt}text='{esc_hook}':"
            f"x='{safe_x_expr}':y='min({top_y},h*0.75-th-14)':"
            f"fontsize=42:fontcolor=white:borderw=4:bordercolor=black@0.85:shadowx=2:shadowy=2:shadowcolor=black@0.75{hk_enable}"
        )

    clean_cta = _clean_thai_punctuation(cta_text) or DEFAULT_CTA_TEXT
    esc_cta = _escape_ffmpeg_filter_value(clean_cta)
    if eff_dur >= 11.0:
        cta_enable = f":enable='between(t,{max(5.0, eff_dur - 6.0):.2f},{eff_dur:.2f})'"
    elif eff_dur > 0.0:
        cta_enable = f":enable='between(t,{max(0.0, eff_dur - 5.0):.2f},{eff_dur:.2f})'"
    else:
        cta_enable = ":enable='gte(t,5)'"
    post_filters.append(
        f"drawtext={font_opt}text='{esc_cta}':"
        f"x='{safe_x_expr}':y='min({top_y},h*0.75-th-14)':"
        f"fontsize=34:fontcolor=0xFFE87C:borderw=4:bordercolor=black@0.85:shadowx=2:shadowy=2:shadowcolor=black@0.75{cta_enable}"
    )

    chains.append(f"{cur}{','.join(post_filters)}[vout]")
    return ";".join(chains)


def _probe_video_duration(video_path: Path) -> float:
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if r.returncode == 0 and r.stdout.strip():
            val = float(r.stdout.strip())
            if math.isfinite(val) and val > 0:
                return val
    except Exception:
        pass
    return 0.0


def cut_highlight_short(
    video_path: Union[str, Path],
    srt_path: Optional[Union[str, Path]],
    output_dir: Union[str, Path],
    *,
    episode: str,
    mode: str = "01",
    title: str = "",
    cta_text: str = "",
    width: int = DEFAULT_SHORT_WIDTH,
    height: int = DEFAULT_SHORT_HEIGHT,
    min_sec: float = MIN_HIGHLIGHT_SEC,
    max_sec: float = MAX_HIGHLIGHT_SEC,
    keys: Optional[Sequence[str]] = None,
    model: str = HIGHLIGHT_GEMINI_MODEL,
    font_path: Optional[Union[str, Path]] = None,
    force: bool = False,
    timeout: int = 240,
    has_burned_subtitles: bool = False,
    clean_video_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Select and render a full-bleed 9:16 highlight Short `<episode>_SHORT.mp4` without double subtitles."""
    mode_code = normalize_mode_code(mode)
    if mode_code and not is_longform_mode(mode_code) and not force:
        return {
            "skipped": True,
            "reason": f"mode {mode_code} is not in longform highlight modes {sorted(LONGFORM_HIGHLIGHT_MODES)}",
            "mode": mode_code,
            "output_path": None,
            "short_srt_path": None,
            "highlight": None,
            "subtitles_burned": False,
        }

    clean_cand = Path(clean_video_path) if (clean_video_path is not None and str(clean_video_path).strip()) else None
    if clean_cand is not None and clean_cand.is_file():
        v_in = clean_cand
        eff_burned = False
    else:
        v_in = Path(video_path)
        eff_burned = bool(has_burned_subtitles)

    if not v_in.is_file():
        raise FileNotFoundError(f"Source video not found: {v_in}")

    srt_p = Path(srt_path) if srt_path is not None else None
    raw_srt = srt_p.read_text(encoding="utf-8") if (srt_p is not None and srt_p.is_file()) else ""
    all_entries = parse_srt(raw_srt)

    probed_dur = _probe_video_duration(v_in)
    srt_max_dur = max((float(e["end_sec"]) for e in all_entries), default=0.0)
    total_dur = probed_dur if probed_dur > 0 else srt_max_dur

    highlight = select_highlight_segment(
        srt_text=raw_srt,
        mode=mode_code,
        title=title,
        total_duration=total_dur if total_dur > 0 else None,
        min_sec=min_sec,
        max_sec=max_sec,
        keys=keys,
        model=model,
    )

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", str(episode or "episode")).strip("_") or "episode"
    out_mp4 = out_dir / f"{safe_ep}_SHORT.mp4"
    out_srt: Optional[Path] = None

    sz = compute_safe_zone_9x16(width=width, height=height)
    start_sec = float(highlight["start_sec"])
    end_sec = float(highlight["end_sec"])
    start_sec, end_sec = _snap_window_to_cues(
        all_entries, start_sec, end_sec, total_dur, min_sec=min_sec, max_sec=max_sec, max_shift_sec=6.0
    )
    highlight["start_sec"] = round(start_sec, 3)
    highlight["end_sec"] = round(end_sec, 3)
    highlight["duration_sec"] = round(end_sec - start_sec, 3)

    clip_dur = max(0.5, end_sec - start_sec)
    eff_cta = _clean_thai_punctuation(cta_text) or str(highlight.get("cta_text") or DEFAULT_CTA_TEXT)
    eff_hook = str(highlight.get("hook_text") or "")

    sliced_entries = slice_srt_entries(all_entries, start_sec, end_sec)
    vertical_entries = rechunk_srt_entries_for_vertical(sliced_entries, max_chars_per_line=20, max_lines=2)

    with tempfile.TemporaryDirectory() as td:
        ass_p: Optional[Path] = None
        if vertical_entries:
            out_srt = out_dir / f"{safe_ep}_SHORT.srt"
            out_srt.write_text(render_srt(vertical_entries), encoding="utf-8")
        # Hard guard: never burn dialogue subtitles a second time onto a video that already has burned-in subtitles.
        if not eff_burned:
            ass_p = write_safe_zone_ass(
                vertical_entries,
                Path(td) / f"{safe_ep}_SHORT.ass",
                width=width,
                height=height,
                hook_text=eff_hook,
                cta_text=eff_cta,
                clip_duration=clip_dur,
            )

        filter_complex = build_short_filter_complex(
            width=width,
            height=height,
            ass_path=ass_p,
            cta_text=eff_cta,
            hook_text=eff_hook,
            font_path=font_path,
            overlays_in_ass=(ass_p is not None),
            clip_duration=clip_dur,
        )

        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{start_sec:.3f}",
            "-t",
            f"{clip_dur:.3f}",
            "-i",
            str(v_in),
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "0:a?",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "ffmpeg failed").strip()[:300]
            raise RuntimeError(f"FFmpeg highlight cut failed (exit {res.returncode}): {err}")

    return {
        "skipped": False,
        "mode": mode_code,
        "output_path": out_mp4,
        "short_srt_path": out_srt,
        "highlight": highlight,
        "safe_zone": sz,
        "subtitles_burned": bool(ass_p is not None),
        "command": cmd,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Cut a peak 35-55s 9:16 vertical highlight Short from a longform episode."
    )
    parser.add_argument("--video", required=True, help="Input longform video path.")
    parser.add_argument("--srt", default="", help="Input episode SRT subtitle path.")
    parser.add_argument("--episode", required=True, help="Episode identifier (e.g. EP01).")
    parser.add_argument("--mode", default="01", help="Channel mode code (01, 03, 09) or alias.")
    parser.add_argument("--title", default="", help="Optional episode title.")
    parser.add_argument("--cta", default="", help="Optional CTA badge text.")
    parser.add_argument("--output-dir", default=".", help="Output directory.")
    parser.add_argument("--model", default=HIGHLIGHT_GEMINI_MODEL, help="Gemini model name.")
    parser.add_argument("--force", action="store_true", help="Cut even if mode is not in (01, 03, 09).")
    args = parser.parse_args(argv)

    res = cut_highlight_short(
        args.video,
        args.srt or None,
        args.output_dir,
        episode=args.episode,
        mode=args.mode,
        title=args.title,
        cta_text=args.cta,
        model=args.model,
        force=args.force,
    )
    if res["skipped"]:
        print(f"⏭️ [HighlightCutter] skipped: {res['reason']}", flush=True)
        return 0
    hl = res["highlight"]
    print(
        f"✅ Highlight Short: {res['output_path']} ({hl['start_sec']:.1f}s-{hl['end_sec']:.1f}s | {hl['source']})",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
