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
    ("TGAT/TPAT", "ทีแกท ทีแพท"),
    ("TGAT", "ทีแกท"),
    ("TPAT", "ทีแพท"),
    ("TCAS", "ทีแคส"),
    ("A-Level", "เอเลเวล"),
    ("O-NET", "โอเน็ต"),
)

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
    if "DHARMA" not in mode_u:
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
    else:
        mapping.update(ANIME_TTS_MAP)
    # Apply JSON pronunciation dictionary on top so Pali/Buddhist/history terms work in every mode.
    mapping.update(load_pronunciation_dict(dict_path))

    s = _apply_mapping_single_pass(s, mapping)

    # Normalize Thai exclamation spacing before TTS (e.g., เห้ยพีท -> เฮ้ย พีท)
    s = normalize_thai_exclamations_for_tts(s)

    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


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
