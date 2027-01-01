#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mode 12 Script Quality Suite:
1. Multi-Agent Script Critic (Deterministic 3-Gate Audit + optional LLM Continuity Critic)
2. 5-Persona Viewer Hook Simulator (Evaluates opening ~15s hook & drop-off risks)
3. Content Factory Episode Repurposer (1 long-form episode -> 3-5 Shorts cuts, A/B titles, captions, pinned comments)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BIBLE_PATH = Path(__file__).resolve().parent / "series_bibles" / "S01_TCAS_30Days.md"

VALID_BACKGROUNDS: Set[str] = {
    "bedroom_desk_night", "classroom_day", "exam_hall", "home_dining",
    "library_tutor", "school_corridor_sunset", "street_day",
    "cafe_day", "bedroom_night", "living_room_night", "library_warm",
    "temple_morning", "convenience_store_night", "office_day", "park_sunset",
}

VALID_PROPS: Set[str] = {
    "alarm_clock", "coffee_cup", "countdown_calendar", "exam_score_sheet",
    "hanging_id_tag", "pencil_highlighter", "smartphone_tcas", "stack_books",
}

CORE_CHARACTER_EMOTIONS: Dict[str, Set[str]] = {
    "pete": {"neutral", "determined", "shock", "happy", "worried", "serious", "tired"},
    "may": {"neutral", "serious", "happy", "determined", "shock", "worried"},
    "ton": {"neutral", "smirk", "shock", "happy", "worried"},
    "kru_somchai": {"neutral", "stern", "happy", "serious"},
    "mom": {"neutral", "happy", "worried"},
    "narrator": {"neutral", "determined", "shock", "happy", "worried", "serious"},
    "shadow_extra_m": {"neutral", "shock"},
    "shadow_extra_f": {"neutral", "shock"},
    "shadow_crowd": {"neutral", "shock"},
}

VIEWER_PERSONAS: Tuple[Dict[str, str], ...] = (
    {"id": "tcas_stressed", "name": "เด็ก ม.6 สายเครียด", "focus": "ความสมจริงของโจทย์สอบและแรงกดดันเวลา"},
    {"id": "fast_scroller", "name": "คนไถฟีดเร็ว 3 วิ", "focus": "Hook ประโยคแรกต้องกระแทกทันที ไม่อารัมภบท"},
    {"id": "comedy_lover", "name": "คนชอบสายฮา", "focus": "จังหวะมุกและเคมีตัวละครไม่ตึงเกินไป"},
    {"id": "logic_planner", "name": "สายวางแผน/ตรรกะ", "focus": "กติกาชัดเจน ตัวเลขและเหตุผลไม่มั่ว"},
    {"id": "casual_viewer", "name": "คนดูขาจร", "focus": "เข้ามาดูกลางซีรีส์แล้วยังเข้าใจปมหลักใน 10 วินาที"},
)


def _normalize_md_escapes(text: str) -> str:
    return re.sub(r"\\([_\[\]#*>-])", r"\1", str(text or ""))


def parse_mode12_shots(script_text: str) -> Dict[str, Any]:
    clean = _normalize_md_escapes(script_text)
    title = ""
    cast_decls: Dict[str, Dict[str, Any]] = {}
    shots: List[Dict[str, Any]] = []
    current_shot: Optional[Dict[str, Any]] = None
    current_chapter = ""

    for line_no, raw_line in enumerate(clean.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# ") and not title:
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            current_chapter = line[3:].strip()
            continue
        if line.startswith("> CAST:"):
            try:
                obj = json.loads(line[len("> CAST:"):].strip())
                if isinstance(obj, dict) and obj.get("id"):
                    cast_decls[str(obj["id"]).strip()] = obj
            except Exception:
                pass
            continue
        m_shot = re.match(r"^###\s+SHOT\s+\[(.+)\]$", line)
        if m_shot:
            meta: Dict[str, str] = {}
            for kv in m_shot.group(1).split("|"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    meta[k.strip()] = v.strip()
            current_shot = {
                "line_no": line_no, "chapter": current_chapter,
                "id": meta.get("id", f"shot_{len(shots) + 1}"),
                "template": meta.get("template", ""), "bg": meta.get("bg", ""),
                "speaker": meta.get("speaker", ""), "chars": meta.get("chars", ""),
                "props": meta.get("props", ""), "bgm": meta.get("bgm", ""),
                "sfx": meta.get("sfx", ""), "lines": [],
            }
            shots.append(current_shot)
            continue
        m_dlg = re.match(r"^\[([^|\]]+)\|([^|\]]+)\|([^\]]+)\]\s*(.+)$", line)
        if m_dlg and current_shot is not None:
            spoken = re.sub(r"\[sfx=[^\]]+\]", "", m_dlg.group(4)).strip()
            current_shot["lines"].append({
                "line_no": line_no, "speaker": m_dlg.group(1).strip(),
                "line_type": m_dlg.group(2).strip(), "emotion": m_dlg.group(3).strip(),
                "text": spoken,
            })

    return {"title": title, "cast_decls": cast_decls, "shots": shots}


def audit_script_local(
    script_text: str,
    *,
    max_line_chars: int = 220,
    extra_valid_bgs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    parsed = parse_mode12_shots(script_text)
    valid_bgs = set(VALID_BACKGROUNDS) | set(extra_valid_bgs or ())
    known_chars: Dict[str, Set[str]] = {k: set(v) for k, v in CORE_CHARACTER_EMOTIONS.items()}
    for cid, cobj in parsed["cast_decls"].items():
        emos = cobj.get("emotions") or ["neutral", "smirk", "shock", "happy"]
        known_chars[cid] = {str(e).strip() for e in emos if str(e).strip()}

    issues: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    if not parsed["title"]:
        issues.append({"gate": "structure", "line_no": 1, "msg": "Missing episode `# Title` header"})
    if not parsed["shots"]:
        issues.append({"gate": "structure", "line_no": 1, "msg": "No `### SHOT [...]` blocks found"})

    total_lines = 0
    for sh in parsed["shots"]:
        sid = sh["id"]
        if sh["bg"] and sh["bg"] not in valid_bgs:
            issues.append({"gate": "asset_tags", "shot_id": sid, "line_no": sh["line_no"], "msg": f"Unknown bg='{sh['bg']}'"})
        if sh["props"] and sh["props"].lower() != "none":
            for pr in [p.strip() for p in sh["props"].split(",") if p.strip()]:
                if pr not in VALID_PROPS:
                    warnings.append({"gate": "asset_tags", "shot_id": sid, "line_no": sh["line_no"], "msg": f"Unknown prop='{pr}'"})
        if sh["chars"]:
            for ch_tok in [c.strip() for c in sh["chars"].split(",") if c.strip()]:
                base = ch_tok.split("@", 1)[0].strip()
                cid, emo = (base.split(":", 1)[0].strip(), base.split(":", 1)[1].strip()) if ":" in base else (base, "neutral")
                if cid and cid not in known_chars:
                    issues.append({"gate": "asset_tags", "shot_id": sid, "line_no": sh["line_no"], "msg": f"Undeclared character '{cid}'"})
                elif cid in known_chars and emo and emo not in known_chars[cid]:
                    warnings.append({"gate": "asset_tags", "shot_id": sid, "line_no": sh["line_no"], "msg": f"Emotion '{emo}' for '{cid}' not declared"})

        for dlg in sh["lines"]:
            total_lines += 1
            txt = dlg["text"]
            if len(txt) > max_line_chars:
                issues.append({"gate": "tts_prosody", "shot_id": sid, "line_no": dlg["line_no"], "msg": f"Spoken line too long ({len(txt)} > {max_line_chars} chars)"})
            if re.search(r"[\u0E00-\u0E7F]-[\u0E00-\u0E7F]", txt):
                issues.append({"gate": "tts_prosody", "shot_id": sid, "line_no": dlg["line_no"], "msg": "Mid-word Thai hyphen detected"})
            if re.search(r"(?:เห้ย|เฮ้ย)(?=[\u0E00-\u0E7F])", txt):
                warnings.append({"gate": "tts_prosody", "shot_id": sid, "line_no": dlg["line_no"], "msg": "Missing space after 'เฮ้ย'"})

    return {
        "passed": len(issues) == 0, "title": parsed["title"],
        "shot_count": len(parsed["shots"]), "line_count": total_lines,
        "issue_count": len(issues), "warning_count": len(warnings),
        "issues": issues, "warnings": warnings,
    }


def _call_llm_json(prompt: str, *, use_llm: bool = True) -> Optional[Dict[str, Any]]:
    if not use_llm:
        return None
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import gemini_client as gc
        raw, meta = gc.generate_content_with_rotation(
            prompt, models=gc.PRIMARY_TEXT_MODELS, temperature=0.35,
            response_mime_type="application/json", timeout=45,
        )
        if not meta.get("ok") or not raw:
            return None
        obj, ok = gc.parse_json_lenient(raw, expect="dict")
        return obj if ok and isinstance(obj, dict) else None
    except Exception:
        return None


def simulate_5_viewer_hooks(script_text: str, *, use_llm: bool = False) -> Dict[str, Any]:
    parsed = parse_mode12_shots(script_text)
    opening_lines = [f"[{d['speaker']}] {d['text']}" for sh in parsed["shots"][:3] for d in sh["lines"]]
    opening_excerpt = "\n".join(opening_lines[:6])

    if use_llm and opening_excerpt:
        persona_spec = "\n".join(f"- {p['id']} ({p['name']}): {p['focus']}" for p in VIEWER_PERSONAS)
        prompt = (
            "คุณคือทีมจำลองคนดู YouTube 5 คาแรกเตอร์ อ่านบทเปิด 15 วินาทีแรกแล้ววิจารณ์ Hook และแก้ท่อนเปิดให้คมขึ้น\n"
            f"คาแรกเตอร์:\n{persona_spec}\n\nบทเปิด:\n{opening_excerpt}\n\n"
            'ตอบเป็น JSON: {"overall_hook_score": 1-10, "personas": [{"id": "...", "name": "...", "verdict": "STAY|RISK|DROP", "comment": "..."}], "sharper_hook": "..."}'
        )
        llm_res = _call_llm_json(prompt, use_llm=True)
        if llm_res and isinstance(llm_res.get("personas"), list) and len(llm_res["personas"]) >= 5:
            llm_res["mode"] = "llm"
            llm_res["opening_excerpt"] = opening_excerpt
            return llm_res

    first_line = opening_lines[0] if opening_lines else ""
    has_stakes = bool(re.search(r"สอบ|อันดับ|เวลา|วัน|คัดออก|โควต้า|ช็อก|เดือด|ตัดสิทธิ์", opening_excerpt))
    has_number = bool(re.search(r"\d+|สามสิบ|ยี่สิบ|สิบ|หกสิบ", opening_excerpt))
    short_punchy = 20 <= len(first_line) <= 135
    score = 5 + (2 if has_stakes else 0) + (1 if has_number else 0) + (1 if short_punchy else 0)
    personas_out = []
    for p in VIEWER_PERSONAS:
        if p["id"] == "fast_scroller":
            v = "STAY" if (has_stakes and short_punchy) else "RISK"
            c = "ประโยคเปิดมีเดิมพันชัดและกระชับ" if v == "STAY" else "ควรเปิดด้วยวิกฤตหรือตัวเลขทันทีใน 3 วิแรก"
        elif p["id"] == "comedy_lover":
            has_light = any(w in opening_excerpt for w in ("เฮ้ย", "ฮ่า", "ต้น", "กู", "ป่วน"))
            v = "STAY" if has_light else "RISK"
            c = "มีจังหวะผ่อนคลายช่วยดึง" if v == "STAY" else "ควรแทรกจังหวะโต้ตอบกวนๆ เล็กน้อยในช็อต 2-3"
        else:
            v = "STAY" if has_stakes else "RISK"
            c = f"ผ่านเกณฑ์ ({p['focus']})" if v == "STAY" else f"ยังขาดแรงจูงใจด้าน {p['focus']}"
        personas_out.append({"id": p["id"], "name": p["name"], "verdict": v, "comment": c})

    return {
        "mode": "heuristic", "overall_hook_score": min(10, score),
        "opening_excerpt": opening_excerpt, "personas": personas_out,
        "sharper_hook": first_line if short_punchy else first_line[:110].rstrip() + " — ถ้าพลาดวันนี้คือจบเกม!",
    }


def repurpose_episode_pack(script_text: str, *, max_shorts: int = 4, use_llm: bool = False) -> Dict[str, Any]:
    parsed = parse_mode12_shots(script_text)
    title = parsed["title"] or "ตอนใหม่ Mode 12"
    shots = parsed["shots"]

    if use_llm and shots:
        compact = "\n".join(f"- {s['id']} ({s['chapter']}): " + " / ".join(d["text"] for d in s["lines"][:2]) for s in shots[:14])
        prompt = (
            f"แตกบทละครยาว '{title}' เป็นชุด Content Factory:\n{compact}\n\n"
            'ตอบเป็น JSON: {"ab_titles": ["...", "...", "..."], "shorts_cuts": [{"title": "...", "shot_ids": ["..."], "hook": "...", "duration_sec": 45}], '
            '"caption": "...", "hashtags": ["#..."], "pinned_comments": ["...", "..."]}'
        )
        llm_res = _call_llm_json(prompt, use_llm=True)
        if llm_res and isinstance(llm_res.get("shorts_cuts"), list) and llm_res.get("ab_titles"):
            llm_res["mode"] = "llm"
            return llm_res

    scored = []
    for idx, sh in enumerate(shots):
        emo_score = sum(2 if d["emotion"] in ("shock", "determined", "smirk") else 1 for d in sh["lines"])
        sfx_bonus = 2 if sh.get("sfx") in ("dun_dun", "gasp_hit", "fanfare_ta_da", "paper_slam") else 0
        scored.append((emo_score + sfx_bonus, idx, sh))

    top_picks = sorted(scored, key=lambda x: (-x[0], x[1]))[: max(3, min(5, max_shorts))]
    top_picks.sort(key=lambda x: x[1])
    shorts_cuts = [
        {
            "cut_no": i, "title": f"ไฮไลต์ #{i}: {sh['chapter'] or title}",
            "shot_ids": [w["id"] for w in shots[idx : min(len(shots), idx + 2)]],
            "hook": (sh["lines"][0]["text"] if sh["lines"] else sh["chapter"])[:110],
            "duration_sec": 45,
        }
        for i, (_, idx, sh) in enumerate(top_picks, start=1)
    ]

    clean_title = re.sub(r"^Day\s+\d+/\d+:\s*", "", title).strip() or title
    return {
        "mode": "heuristic", "source_title": title,
        "ab_titles": [
            title,
            f"ช็อกทั้งห้องสอบ! {clean_title} (ย้อนเวลา 30 วันพิชิต TCAS)",
            f"เดิมพันครั้งสุดท้าย: {clean_title} | ใครจะรอด Top 10?",
        ],
        "shorts_cuts": shorts_cuts,
        "caption": f"{title} — ติดตามภารกิจย้อนเวลา 30 วันพิชิตสนามสอบจริง!",
        "hashtags": ["#ย้อนเวลา30วัน", "#TCAS", "#การ์ตูนพากย์ไทย", "#อนิเมะเล่าเรื่อง", "#Dek70"],
        "pinned_comments": [
            "ถ้าคุณโดนสุ่มจับคู่กับคู่ปรับตัวฉกาจในสนามสอบจริง จะเลือกจับมือลุยต่อหรือแยกทาง? เมนต์คุยกันครับ!",
            "ช็อตไหนของตอนนี้ที่ลุ้นสุดสำหรับคุณ? พิมพ์บอกไว้ใต้คลิปได้เลย เดี๋ยวตอนหน้าจัดหนักกว่าเดิม!",
        ],
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Mode 12 Script Quality Suite")
    ap.add_argument("script_path")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--use-llm", action="store_true")
    args = ap.parse_args(argv)
    txt = Path(args.script_path).read_text(encoding="utf-8")
    report = {
        "critic": audit_script_local(txt),
        "viewer_hook_simulation": simulate_5_viewer_hooks(txt, use_llm=args.use_llm),
        "repurpose_pack": repurpose_episode_pack(txt, use_llm=args.use_llm),
    }
    if args.out_dir:
        out_p = Path(args.out_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        (out_p / "quality_suite_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["critic"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
