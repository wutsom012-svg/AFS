# -*- coding: utf-8 -*-
# Thai TTS Pronunciation & Naturalness Normalizer (V12.3)
import json
import re
from pathlib import Path
from typing import Dict, Optional, Union

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DICT_PATH = REPO_ROOT / "config" / "thai_pronunciation.json"

COMMON_TTS_MAP = {
    "ทว่า": "ทะว่า",
    "ฯลฯ": "และอื่นๆ",
    "พ.ศ.": "พุทธศักราช ",
    "ค.ศ.": "คริสต์ศักราช ",
    "ทีมใหญ่": "ฝูงใหญ่",
}

ANIME_EN_LOANWORD_MAP = {
    "solo leveling": "โซโล่ เลเวลลิ่ง",
    "sss-rank": "แรงก์ทริปเปิลเอส",
    "ss-rank": "แรงก์ดับเบิลเอส",
    "s-rank": "แรงก์เอส",
    "a-rank": "แรงก์เอ",
    "b-rank": "แรงก์บี",
    "c-rank": "แรงก์ซี",
    "d-rank": "แรงก์ดี",
    "e-rank": "แรงก์อี",
    "f-rank": "แรงก์เอฟ",
    "level up": "เลเวลอัป",
    "rank": "แรงก์",
    "skills": "สกิล",
    "skill": "สกิล",
    "boss": "บอส",
    "level": "เลเวล",
    "lv": "เลเวล",
    "system": "ระบบ",
    "quest": "เควสต์",
    "guild": "กิลด์",
    "dungeon": "ดันเจี้ยน",
    "gate": "เกต",
    "hunter": "ฮันเตอร์",
    "mana": "มานา",
    "hp": "เอชพี",
    "mp": "เอ็มพี",
    "exp": "ค่าประสบการณ์",
    "buff": "บัฟ",
    "debuff": "ดีบัฟ",
    "npc": "เอ็นพีซี",
    "ssr": "ระดับเอสเอสอาร์",
    "sss": "ระดับเอสเอสเอส",
    "vip": "วีไอพี",
    "ai": "เอไอ",
    "combo": "คอมโบ",
    "critical": "คริติคอล",
    "shadow": "ชาโดว์",
    "monarch": "โมนาร์ช",
    "awakening": "อเวคเคนนิ่ง",
    "status": "สเตตัส",
    "inventory": "คลังเก็บของ",
    "items": "ไอเทม",
    "item": "ไอเทม",
    "drop": "ดรอป",
    "party": "ปาร์ตี้",
    "raid": "เรด",
    "tower": "ทาวเวอร์",
    "solo": "โซโล่",
}

ANIME_TTS_MAP = {
    "อิ่นหง": "อิ่น หง",
    "อินหง": "อิ่น หง",
    "ซูมู่เฉิน": "ซู มู่เฉิน",
    "หลินซู่เสียน": "หลิน ซู่เสียน",
    "ซูฉิงชาง": "ซู ฉิงชาง",
    "หลงหยวนจื๋อ": "หลง หยวนจื๋อ",
    "หลี่อวิ๋นเทา": "หลี่ อวิ๋นเทา",
    "เหยียนอี่อัน": "เหยียน อี่อัน",
    "ช่างกวนชิง": "ช่างกวน ชิง",
    "อิ่นเหว่ยห่าว": "อิ่น เหว่ยห่าว",
    "หลงฮั่นเหวิน": "หลง ฮั่นเหวิน",
    "เฟอร์ดา": "เฟอร์ ดา",
    "รอสโนวา": "รอส โนวา",
    "วัลโดรวา": "วัล โดรวา",
    "ปลากระโดดมังกร": "ปลา กระโดดมังกร",
    "เต่าคลื่นเสียง": "เต่า คลื่นเสียง",
}

DHARMA_TTS_MAP = {
    "พุทธกาล": "พุด-ทะ-กาน",
    "สังสารวัฏ": "สัง-สา-ระ-วัด",
    "อริยสัจ": "อะ-ริ-ยะ-สัด",
    "มัชฌิมาปฏิปทา": "มัด-ชิ-มา-ปะ-ติ-ปะ-ทา",
    "อุกกัฏฐา": "อุก-กัด-ถา",
    "สุภควัน": "สุ-พะ-คะ-วัน",
    "มูลปริยายสูตร": "มู-ละ-ปะ-ริ-ยา-ยะ-สูด",
    "อัมพลัฏฐิกราหุโลวาทสูตร": "อัม-พะ-ลัด-ถิ-กะ-รา-หุ-โล-วา-ทะ-สูด",
    "จูฬราหุโลวาทสูตร": "จู-ละ-รา-หุ-โล-วา-ทะ-สูด",
    "เบา ๆ": "เบา เบา",
    "เบาๆ": "เบา เบา",
}


def load_pronunciation_dict(dict_path: Optional[Union[str, Path]] = None) -> Dict[str, str]:
    """Load pronunciation mappings from JSON without failing TTS pipelines on missing/bad files."""
    path = Path(dict_path) if dict_path is not None else DEFAULT_DICT_PATH
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not isinstance(v, str):
            continue
        term = k.strip()
        if not term or term.startswith("_"):
            continue
        result[term] = v
    return result


def _apply_mapping_single_pass(text: str, mapping: Dict[str, str]) -> str:
    keys = sorted((k for k in mapping if k), key=len, reverse=True)
    if not keys:
        return text
    pattern = re.compile("|".join(re.escape(k) for k in keys))
    return pattern.sub(lambda m: mapping[m.group(0)], text)


COMMON_ACRONYM_TTS_MAP = (
    ("TGAT/TPAT", "ทีแกต ทีแพต"),
    ("TGAT", "ทีแกต"),
    ("TPAT", "ทีแพต"),
    ("TCAS", "ทีแคส"),
    ("A-Level", "เอเลเวล"),
    ("O-NET", "โอเน็ต"),
    ("GPAX", "จีพีเอเอกซ์"),
    ("GPA", "จีพีเอ"),
    ("PDF", "พีดีเอฟ"),
    ("calculus", "แคลคูลัส"),
)

_THAI_DIGITS_WORDS = ("ศูนย์", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า")
_THAI_PLACE_WORDS = ("", "สิบ", "ร้อย", "พัน", "หมื่น", "แสน", "ล้าน")


def thai_int_to_words(n: int) -> str:
    """Convert a non-negative integer (0..9,999,999) into natural spoken Thai words."""
    val = int(n)
    if val < 0:
        return "ลบ" + thai_int_to_words(-val)
    if val == 0:
        return "ศูนย์"
    if val >= 1_000_000:
        millions, rem = divmod(val, 1_000_000)
        head = thai_int_to_words(millions) + "ล้าน"
        return head + (thai_int_to_words(rem) if rem else "")
    digits = [int(ch) for ch in str(val)]
    length = len(digits)
    parts = []
    for idx, d in enumerate(digits):
        if d == 0:
            continue
        pos = length - idx - 1
        if pos == 0:
            if d == 1 and length > 1:
                parts.append("เอ็ด")
            else:
                parts.append(_THAI_DIGITS_WORDS[d])
        elif pos == 1:
            if d == 1:
                parts.append("สิบ")
            elif d == 2:
                parts.append("ยี่สิบ")
            else:
                parts.append(_THAI_DIGITS_WORDS[d] + "สิบ")
        else:
            parts.append(_THAI_DIGITS_WORDS[d] + _THAI_PLACE_WORDS[pos])
    return "".join(parts)


_THAI_NUM_CLASSIFIER_RE = re.compile(
    r"(?<![A-Za-z0-9./:])(\d{1,5})\s*"
    r"(วัน|คะแนน|ข้อ|ชุด|ชั่วโมง|นาที|วินาที|คน|ครั้ง|รอบ|บท|หน้า|บาท|เปอร์เซ็นต์|เดือน|ปี)"
)


def normalize_thai_numbers_for_tts(text: str) -> str:
    """
    Convert numeric scores (`38/100`), day markers (`Day 1/30`), ratios, times,
    and numbers paired with Thai units into natural spoken Thai ONLY for TTS.
    Preserves `ตอนที่ 1` and never mutates subtitle display strings.
    """
    s = str(text or "")
    if not s:
        return ""

    # Day N/M -> เดย์ <N>ทับ<M>
    s = re.sub(
        r"\bDay\s*(\d{1,4})\s*/\s*(\d{1,4})\b",
        lambda m: f" เดย์ {thai_int_to_words(int(m.group(1)))}ทับ{thai_int_to_words(int(m.group(2)))} ",
        s,
        flags=re.IGNORECASE,
    )
    # Score out of 100 (e.g. 38/100 -> สามสิบแปดเต็มร้อย)
    s = re.sub(
        r"(?<![A-Za-z0-9])(\d{1,3})\s*/\s*100(?![0-9])",
        lambda m: f" {thai_int_to_words(int(m.group(1)))}เต็มร้อย ",
        s,
    )
    # General N/M fractions (e.g. 1/30 -> หนึ่งทับสามสิบ)
    s = re.sub(
        r"(?<![A-Za-z0-9])(\d{1,4})\s*/\s*(\d{1,4})(?![0-9])",
        lambda m: f" {thai_int_to_words(int(m.group(1)))}ทับ{thai_int_to_words(int(m.group(2)))} ",
        s,
    )
    # 24h clock times like 22:00 / 23:30
    def _clock_rep(m: re.Match) -> str:
        hh = int(m.group(1))
        mm = int(m.group(2))
        if hh > 23 or mm > 59:
            return m.group(0)
        if mm == 0:
            return f" {thai_int_to_words(hh)}นาฬิกา "
        return f" {thai_int_to_words(hh)}นาฬิกา {thai_int_to_words(mm)}นาที "

    s = re.sub(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", _clock_rep, s)
    # Numbers directly followed by Thai classifiers/units (30 วัน -> สามสิบ วัน)
    s = _THAI_NUM_CLASSIFIER_RE.sub(
        lambda m: f"{thai_int_to_words(int(m.group(1)))} {m.group(2)}",
        s,
    )
    return re.sub(r"\s{2,}", " ", s).strip()


_THAI_EDGE_CASE_SPACER_NAMES = ("พีท", "เมย์", "เจ็ท", "แบงค์")


def normalize_thai_pronunciation_edge_cases(
    text: str,
    *,
    phonetic_pete: bool = False,
) -> str:
    """
    Fix Thai TTS short-vowel and loanword pronunciation edge cases in `tts_text` ONLY:
    - `ติว` (often misread as `ตี` by neural TTS) -> `ติ้ว` (while keeping `ติวเตอร์` -> `ติว เตอร์`).
    - `พีท` (often syllable-merged as `พี-ทะ` when glued to Thai text) -> isolated with clean
      word boundaries, and optionally phoneticized to `พีต` for verbatim Gemini TTS payloads.
    - Common Thai school/exam loanwords (`กสพท`, `ชีท`, `แชท`, `ม็อค`, `ช็อค`, `LINE`, `IG`, `DM`).
    """
    s = str(text or "")
    if not s:
        return ""

    # Protect ติวเตอร์ before converting standalone/verb ติว -> ติ้ว
    s = re.sub(r"ติวเตอร์", " ติว เตอร์ ", s)
    # Fix ติว misread as ตี (e.g. ติวเข้ม, ห้องติว, สายติว, ไปติว, ติวแคลคูลัส)
    s = re.sub(r"ติว(?!\s*เตอร์)", " ติ้ว ", s)

    # Thai exam & modern loanwords / short-vowel fixes
    s = re.sub(r"กสพท\.?", " กอ สอ พอ ทอ ", s)
    s = re.sub(r"ชีท(?=[\u0E00-\u0E7F\s]|$)", "ชีต", s)
    s = re.sub(r"แชท", "แชต", s)
    s = re.sub(r"ม็อค", "ม็อก", s)
    s = re.sub(r"ช็อค", "ช็อก", s)
    for en_tok, th_tok in (
        ("LINE", "ไลน์"),
        ("IG", "ไอจี"),
        ("DM", "ดีเอ็ม"),
        ("Mock", "ม็อก"),
        ("Port", "พอร์ต"),
    ):
        s = re.sub(
            rf"(?<![A-Za-z]){re.escape(en_tok)}(?![A-Za-z])",
            lambda _m, _rep=th_tok: f" {_rep} ",
            s,
            flags=re.IGNORECASE,
        )

    # Isolate Thai-transliterated nicknames when glued to adjacent Thai characters
    # so G2P never splits พีทเดิน -> พี-ทะ-เดิน or เมย์มอง -> เม-ย์มอง.
    for nick in _THAI_EDGE_CASE_SPACER_NAMES:
        s = re.sub(rf"(?<=[\u0E00-\u0E7F]){re.escape(nick)}", f" {nick}", s)
        s = re.sub(rf"{re.escape(nick)}(?=[\u0E00-\u0E7F])", f"{nick} ", s)

    if phonetic_pete:
        # Unambiguous Thai stop coda `-ต` prevents Gemini TTS from reading พีท as พี-ทะ / พีด / พี่
        s = re.sub(r"พีท", "พีต", s)

    return re.sub(r"\s{2,}", " ", s).strip()


# Mode 05 / Psychology Thai-English loanwords (applied cleanly across all modes)
PSYCH_LOANWORD_TTS_MAP = {
    "spotlight effect": "สปอตไลท์ เอฟเฟกต์",
    "dunning-kruger effect": "ดันนิ่ง ครูเกอร์ เอฟเฟกต์",
    "dunning-kruger": "ดันนิ่ง ครูเกอร์",
    "confirmation bias": "คอนเฟอร์เมชัน ไบแอส",
    "impostor syndrome": "อิมพอสเตอร์ ซินโดรม",
    "bystander effect": "บายสแตนเดอร์ เอฟเฟกต์",
    "placebo effect": "พลาซีโบ เอฟเฟกต์",
    "halo effect": "เฮโล เอฟเฟกต์",
    "zeigarnik effect": "ไซการ์นิก เอฟเฟกต์",
    "barnum effect": "บาร์นัม เอฟเฟกต์",
    "dopamine detox": "โดพามีน ดีท็อกซ์",
    "comfort zone": "คอมฟอร์ต โซน",
    "growth mindset": "โกรท ไมนด์เซ็ต",
    "fixed mindset": "ฟิกซ์ ไมนด์เซ็ต",
    "self-esteem": "เซลฟ์ เอสตีม",
    "deep work": "ดีป เวิร์ก",
    "flow state": "โฟลว์ สเตต",
    "red flag": "เรด แฟล็ก",
    "green flag": "กรีน แฟล็ก",
    "gaslighting": "แก๊สไลต์ติ้ง",
    "overthinking": "โอเวอร์ธิงกิ้ง",
    "procrastination": "โพรแครสติเนชัน",
    "multitasking": "มัลติทาสกิ้ง",
    "mindfulness": "ไมนด์ฟูลเนส",
    "dopamine": "โดพามีน",
    "burnout": "เบิร์นเอาต์",
    "introvert": "อินโทรเวิร์ต",
    "extrovert": "เอกซ์โทรเวิร์ต",
    "toxic": "ท็อกซิก",
    "fomo": "โฟโม่",
}

# Mode 03 / 17th-century Thai-European historical pronunciation rules
HISTORY_17C_TTS_MAP = {
    "เจ้าพระยาโกษาธิบดี (ปาน)": "เจ้าพระยา โกสาธิบดี ปาน",
    "เชอวาลิเยร์ เดอ โชมองต์": "เชอวาลิเยร์ เดอ โชมอง",
    "เดอ โชมองต์": "เดอ โชมอง",
    "เมอร์กูร์ กาลงต์": "เมอร์กูร์ กาลอง",
    "เมอร์คูร์ กาลงต์": "เมอร์กูร์ กาลอง",
    "พระราชวังแวร์ซายส์": "พระราชวัง แวร์ซาย",
    "วังแวร์ซายส์": "วัง แวร์ซาย",
    "แวร์ซายส์": "แวร์ซาย",
    "แหลมกู๊ดโฮป": "แหลม กู๊ดโฮป",
    "โกษาปาน": "โกสา ปาน",
    "พระเจ้าหลุยส์ที่ 14": "พระเจ้าหลุยส์ ที่สิบสี่",
    "พระเจ้าหลุยส์ที่ ๑๔": "พระเจ้าหลุยส์ ที่สิบสี่",
    "ออกญาวิไชเยนทร์": "ออกญา วิไชเยน",
    "ออกพระวิสุทธสุนทร": "ออกพระ วิสุดทะสุนทอน",
    "บาทหลวงเดอ ชัวซี": "บาดหลวง เดอ ชัวซี",
    "ท่าเรือแบรสต์": "ท่าเรือ แบรสต์",
}


def normalize_for_tts(
    text: str,
    dict_path: Optional[Union[str, Path]] = None,
    mode: str = "ANIME",
) -> str:
    """Return a TTS-friendly copy of ``text`` without mutating subtitle/display strings."""
    if not text:
        return ""
    s = str(text).strip()

    s = re.sub(r"\?+", " ", s)
    s = re.sub(r"!{2,}", "!", s)
    s = s.replace("“", "").replace("”", "").replace('"', "")
    s = re.sub(r"\.{3,}", " , ", s)
    s = s.replace("…", " , ")

    s = re.sub(r"\bEP\.?\s*(\d+)\b", lambda m: f"ตอนที่ {m.group(1)}", s, flags=re.IGNORECASE)
    s = re.sub(r"(^|\s)ณ\s+", lambda m: f"{m.group(1)}นะ ", s)

    for en_acr, th_acr in COMMON_ACRONYM_TTS_MAP:
        s = re.sub(
            rf"(?<![A-Za-z]){re.escape(en_acr)}(?![A-Za-z])",
            lambda _m, _rep=th_acr: f" {_rep} ",
            s,
            flags=re.IGNORECASE,
        )

    # Apply psychology/modern Thai-English loanwords across all modes (longest match first)
    for en_p in sorted(PSYCH_LOANWORD_TTS_MAP.keys(), key=len, reverse=True):
        th_p = PSYCH_LOANWORD_TTS_MAP[en_p]
        s = re.sub(
            rf"(?<![A-Za-z]){re.escape(en_p)}(?![A-Za-z])",
            lambda _m, _tp=th_p: f" {_tp} ",
            s,
            flags=re.IGNORECASE,
        )

    mode_u = str(mode or "ANIME").upper()
    if "DHARMA" not in mode_u and "MODE12" not in mode_u:
        for en_w in sorted(ANIME_EN_LOANWORD_MAP.keys(), key=len, reverse=True):
            th_w = ANIME_EN_LOANWORD_MAP[en_w]
            s = re.sub(
                rf"(?<![A-Za-z]){re.escape(en_w)}(?![A-Za-z])",
                lambda _m, _tw=th_w: f" {_tw} ",
                s,
                flags=re.IGNORECASE,
            )

    mapping = dict(COMMON_TTS_MAP)
    mapping.update(HISTORY_17C_TTS_MAP)
    if "DHARMA" in mode_u:
        mapping.update(DHARMA_TTS_MAP)
    elif "MODE12" not in mode_u:
        mapping.update(ANIME_TTS_MAP)
    # Apply JSON pronunciation dictionary on top so Pali/Buddhist/history terms work in every mode.
    mapping.update(load_pronunciation_dict(dict_path))

    s = _apply_mapping_single_pass(s, mapping)

    # Normalize Thai exclamation spacing before TTS (e.g., เห้ยพีท -> เฮ้ย พีท)
    s = normalize_thai_exclamations_for_tts(s)

    # Expand score fractions / unit numbers and fix short-vowel & nickname edge cases
    s = normalize_thai_numbers_for_tts(s)
    s = normalize_thai_pronunciation_edge_cases(s, phonetic_pete=("MODE12" in mode_u))

    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def split_display_and_tts_text(
    raw_text: str,
    *,
    mode: str = "MODE12",
    dict_path: Optional[Union[str, Path]] = None,
) -> tuple[str, str]:
    """
    Strictly separate clean on-screen subtitle `display_text` (preserving real digits like
    `38/100`, `TGAT`, `A-Level`, `พีท`, `ติว`) from phoneticized `tts_text` (for Gemini TTS ONLY).
    """
    display = re.sub(r"[?!]{2,}", "", str(raw_text or "").strip())
    display = display.replace("?", "").replace("!", "")
    display = re.sub(r"\s+", " ", display).strip()
    if not display:
        return "", ""
    tts = normalize_for_tts(display, dict_path=dict_path, mode=mode)
    # Strip mid-word Thai hyphens in Mode 12 speech strings for smooth neural TTS prosody
    if "MODE12" in str(mode or "").upper():
        tts = re.sub(r"([\u0E00-\u0E7F])-([\u0E00-\u0E7F])", r"\1\2", tts)
        tts = re.sub(r"\s{2,}", " ", tts).strip()
    return display, tts


_THAI_EXCLAMATION_SPACER_RULES = (
    (re.compile(r"(?:เห้ย|เฮ้ย)(?=[\u0E00-\u0E7F])"), "เฮ้ย "),
    (re.compile(r"(?<![ก-ฮ])(เฮ้|อ้าว|โอ๊ย|ว้าย|โห|เดี๋ยวนะ)(?=พีท|เมย์|ต้น|เณร|พี่|ครู|แม่|น้อง|นาย|เธอ)"), r"\1 "),
)


def normalize_thai_exclamations_for_tts(text: str) -> str:
    """Normalize Thai exclamation pronunciation and spacing before TTS without altering subtitles."""
    s = str(text or "")
    if not s:
        return ""
    s = re.sub(r"เห้ย(?=\s|$)", "เฮ้ย", s)
    for pat, repl in _THAI_EXCLAMATION_SPACER_RULES:
        s = pat.sub(repl, s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


# Shared Thai Subtitle Orphan-Word Guard (Modes 05/06/07/10/12):
# Never end a non-final subtitle chunk on a hanging Thai connector or auxiliary.
THAI_SUBTITLE_ORPHAN_ENDINGS = (
    "กำลังจะ",
    "ที่จะ",
    "และ",
    "แต่",
    "ของ",
    "กับ",
    "เป็น",
    "ว่า",
    "ที่",
    "ไม่",
    "ได้",
    "จะ",
)

# Common complete Thai words that happen to end with the same characters as an
# orphan particle (e.g. "หน้าที่" ends with "ที่", "หัวใจ" etc.) so we do not
# erroneously slice genuine compound nouns in half.
_NON_ORPHAN_COMPOUND_SUFFIXES = (
    "หน้าที่",
    "พื้นที่",
    "สถานที่",
    "แผนที่",
    "เต็มที่",
    "เข้าที่",
    "ถูกที่",
    "ทุกที่",
    "บางที่",
    "ที่นี่",
    "ที่นั่น",
    "ที่ไหน",
    "รายได้",
    "ให้ได้",
    "ไม่ได้",
    "จำได้",
    "ทำได้",
    "อยู่ได้",
    "รอดได้",
    "ใจเย็น",
    "จำเป็น",
    "ไม่เป็น",
    "ทำเป็น",
    "ดูเป็น",
    "ข้าวของ",
    "เจ้าของ",
    "สิ่งของ",
    "ผู้ปกครอง",
)

_ORPHAN_LEADING_VOWELS = frozenset("เแโใไ")


def _try_thai_tokenize_for_orphan(text: str):
    try:
        from pythainlp.tokenize import word_tokenize

        return word_tokenize(text, engine="newmm", keep_whitespace=True)
    except Exception:
        return None


def ends_with_thai_orphan_word(chunk: str) -> Optional[str]:
    """
    Return the hanging Thai connector/auxiliary at the end of ``chunk`` if ``chunk``
    ends with one of ``THAI_SUBTITLE_ORPHAN_ENDINGS``, else ``None``.
    """
    s = str(chunk or "").rstrip()
    if not s:
        return None

    # 1. Exact whitespace-separated trailing orphan word (highest confidence)
    for w in THAI_SUBTITLE_ORPHAN_ENDINGS:
        if s == w or s.endswith(" " + w):
            return w

    # 2. Avoid slicing inside recognized compound nouns/verbs (e.g. หน้าที่, สถานที่, เจ้าของ)
    for safe_word in _NON_ORPHAN_COMPOUND_SUFFIXES:
        if s.endswith(safe_word):
            # Still catch explicit compound orphan phrases like "กำลังจะ" / "ที่จะ" if longer
            if safe_word in ("ไม่ได้",):
                # "ไม่ได้" at end of clause is a complete predicate ("ทำไม่ได้"), not a hanging "ได้"
                return None
            return None

    # 3. Token-boundary check via pythainlp when available
    toks = _try_thai_tokenize_for_orphan(s)
    if toks:
        non_ws = [t for t in toks if t and not t.isspace()]
        if non_ws:
            if len(non_ws) >= 2:
                last2 = non_ws[-2] + non_ws[-1]
                if last2 in ("กำลังจะ", "ที่จะ"):
                    return last2
            last1 = non_ws[-1]
            if last1 in THAI_SUBTITLE_ORPHAN_ENDINGS:
                return last1
            # pythainlp tokenized the tail as a longer complete word (e.g. "เต็มที่", "กะทิ")
            # unless it ends with multi-char compound "กำลังจะ"/"ที่จะ" glued to a prefix
            for compound in ("กำลังจะ", "ที่จะ"):
                if last1.endswith(compound) and len(last1) > len(compound):
                    return compound
            return None

    # 4. Pure-regex fallback when pythainlp is unavailable
    for w in THAI_SUBTITLE_ORPHAN_ENDINGS:
        if s.endswith(w) and len(s) > len(w):
            prev_ch = s[-len(w) - 1]
            if prev_ch in _ORPHAN_LEADING_VOWELS:
                continue
            return w
    return None


def _join_orphan_with_next(orphan: str, nxt: str) -> str:
    nxt_clean = str(nxt or "").lstrip()
    if not nxt_clean:
        return orphan
    # Keep Thai orthography seamless (no phantom space between "กำลังจะ" + "เดิน")
    if re.match(r"^[A-Za-z0-9]", nxt_clean):
        return f"{orphan} {nxt_clean}"
    return f"{orphan}{nxt_clean}"


def rebalance_thai_subtitle_orphans(chunks, max_chars: int = 48):
    """
    Rebalance a list of Thai subtitle chunks so no non-final chunk ends with a
    hanging connector/auxiliary (`กำลังจะ`, `ที่จะ`, `ว่า`, `ที่`, `และ`, `แต่`,
    `ของ`, `กับ`, `เป็น`, `ไม่`, `ได้`, `จะ`).
    """
    out = [str(c or "").strip() for c in (chunks or []) if str(c or "").strip()]
    if len(out) <= 1:
        return out

    limit = max(24, int(max_chars))
    i = 0
    while i < len(out) - 1:
        moved_any = False
        for _ in range(4):
            cur = out[i]
            orphan = ends_with_thai_orphan_word(cur)
            if not orphan:
                break
            prefix = cur[: len(cur) - len(orphan)].rstrip()
            if not prefix:
                # Entire chunk is just the orphan word(s): prepend onto next chunk
                out[i + 1] = _join_orphan_with_next(cur, out[i + 1])
                out.pop(i)
                moved_any = True
                break
            out[i] = prefix
            out[i + 1] = _join_orphan_with_next(orphan, out[i + 1])
            moved_any = True
        if i >= len(out) - 1:
            break
        # If pulling orphan words left an ultra-short stub (<= 4 chars), fold into previous chunk if it fits
        if moved_any and len(out[i]) <= 4 and i > 0 and len(out[i - 1]) + 1 + len(out[i]) <= limit + 10:
            out[i - 1] = f"{out[i - 1]} {out[i]}".strip()
            out.pop(i)
            continue
        i += 1

    return [c for c in out if c]

