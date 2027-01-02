#!/usr/bin/env python3
# Dharma Studio HyperFrames Cinema Engine (V6.0)
# === [V9.2-D COMIC_TON_FRIEND_ALIAS START] ===
import os as _v92d_os
for _v92d_sk in ('STORY_MODE', 'DHARMA_STORY_MODE', 'INPUT_STORY_MODE'):
    if _v92d_os.environ.get(_v92d_sk, '').strip().upper() == 'COMIC_TON_FRIEND':
        _v92d_os.environ[_v92d_sk] = 'WALK_TON_FRIEND'
        _v92d_os.environ['COMIC_ACTION_FX'] = 'true'
        print('⚡🎭 [V9.2-H] COMIC_TON_FRIEND -> เปิดตัวละคร 2D ต้น/เพื่อน + เอฟเฟกต์คอมิก GitHub เต็มระบบ!', flush=True)
# === [V9.2-D COMIC_TON_FRIEND_ALIAS END] ===
# === [V9.5 STRICT_NO_TON_ISOLATION START] ===
import os as _v95_os
_V95_TON_ALLOWED_MODES = {'WALK_TON_FRIEND', 'COMIC_TON_FRIEND', 'WALK_NEN_DHARMA', 'NEN_DHARMA_WALK', 'DHARMA_FRIENDS_2D'}
_v95_cur_mode = (_v95_os.environ.get('STORY_MODE') or _v95_os.environ.get('DHARMA_STORY_MODE') or '').strip().upper()
_v95_mode_code = (_v95_os.environ.get('MODE_CODE') or '').strip()
if _v95_cur_mode and _v95_cur_mode not in _V95_TON_ALLOWED_MODES and _v95_cur_mode != 'AUTO_RANDOM' and _v95_mode_code != '06':
    _v95_os.environ['DISABLE_2D_CUTOUT_CHARS'] = 'true'
    _v95_os.environ['FORCE_LOCK_STORY_MODE'] = _v95_cur_mode
    print(f'🛡️ [V9.5 Strict Isolation] โหมด {_v95_cur_mode} -> ปิดตัวละคร ต้น/เพื่อน 100% ห้ามโผล่และห้ามชีตเขียนทับโหมด!', flush=True)
# === [V9.5 STRICT_NO_TON_ISOLATION END] ===
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path
from typing import Optional

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import dharma_hybrid_engine as core

HF_W = 1080
HF_H = 1920

M06_SPRITES_DIR = REPO_ROOT / "assets" / "sprites" / "m06"
M07_SPRITES_DIR = REPO_ROOT / "assets" / "sprites" / "m07"


def _is_walk_2d_mode(mode_key: str) -> bool:
    m = str(mode_key or "").strip().upper()
    return ("WALK" in m) or ("NEN" in m) or ("DHARMA_FRIENDS" in m) or (str(os.environ.get("MODE_CODE") or "").strip() == "06")


def _load_character_png_map_json(mode_key: str = "") -> str:
    import base64
    cmap = {}
    is_m06 = _is_walk_2d_mode(mode_key or os.environ.get("STORY_MODE", ""))
    disable_flag = os.environ.get("DISABLE_2D_CUTOUT_CHARS", "false").strip().lower() == "true"
    if disable_flag and not is_m06:
        return json.dumps(cmap)

    use_gh = os.environ.get("USE_GITHUB_CHARACTERS", "false").strip().lower() in ("true", "1", "yes", "on")
    gh_dir = REPO_ROOT / "assets" / "characters_github" / "active_rig"
    scan_dirs = [M06_SPRITES_DIR, M07_SPRITES_DIR]
    if use_gh and (gh_dir / "ton.png").exists():
        scan_dirs.append(gh_dir)

    for cdir in scan_dirs:
        if not cdir.exists():
            continue
        for p in sorted(cdir.glob("*.png")):
            if p.stat().st_size > 2000 and p.stem not in cmap:
                cmap[p.stem] = "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode("ascii")

    # Bind dedicated Mode 06 novice monk (`m06_nen_*`) and senior monk (`m06_monk_*` in proper Buddhist robe)
    if "m06_nen_neutral" in cmap:
        cmap["m06_nen"] = cmap["m06_nen_neutral"]
        cmap["nen"] = cmap["m06_nen_neutral"]
    if "m06_nen_talk" in cmap:
        cmap["nen_talk"] = cmap["m06_nen_talk"]
    if "m06_monk_neutral" in cmap:
        cmap["m06_monk"] = cmap["m06_monk_neutral"]
        cmap["monk"] = cmap["m06_monk_neutral"]
        cmap["dharma"] = cmap["m06_monk_neutral"]
    if "m06_monk_talk" in cmap:
        cmap["monk_talk"] = cmap["m06_monk_talk"]
        cmap["dharma_talk"] = cmap["m06_monk_talk"]
    return json.dumps(cmap)


_MODE06_BG_ALLOW_TOKENS = (
    "temple",
    "wat",
    "monastery",
    "bodhi",
    "courtyard",
    "garden",
    "lotus",
    "sala",
    "park",
    "street_day",
    "morning",
)

_MODE06_BG_DENY_TOKENS = (
    "bedroom",
    "convenience",
    "7eleven",
    "seven_eleven",
    "office",
    "living_room",
    "livingroom",
    "classroom",
    "school",
    "cafe",
    "coffee",
    "desk",
    "night",
    "bar",
    "club",
    "mall",
    "subway",
    "bus",
    "hospital",
    "kitchen",
    "apartment",
    "condo",
)


def is_mode06_temple_bg_name(name: str) -> bool:
    """Return True only if a Visual Bank / local background filename represents a calm temple/nature/outdoor scene for Mode 06."""
    low = str(name or "").strip().lower()
    if not low:
        return False
    if any(bad in low for bad in _MODE06_BG_DENY_TOKENS):
        return False
    return any(ok in low for ok in _MODE06_BG_ALLOW_TOKENS)


def _resolve_mode06_people_free_temple_bg(
    scene_prompt: str,
    out_path: Path,
    *,
    used_names: Optional[set] = None,
    shot_index: int = 0,
) -> Optional[Path]:
    """Pull a strictly temple/nature/calm outdoor people-free background from `AFS_Visual_Bank/02_backgrounds` or local `assets/backgrounds/`.
    Returns `None` when unused temple/nature files are exhausted so the caller generates fresh temple scenes via the free image path
    (NEVER falling back to bedroom, convenience store, office, classroom, or night backgrounds)."""
    repo_root = Path(__file__).resolve().parent.parent
    used = used_names if used_names is not None else set()
    try:
        import drive_asset_bank as dab

        vb_items = dab.scan_gas_visual_bank_backgrounds("02_backgrounds")
        temple_hits = [
            it
            for it in vb_items
            if is_mode06_temple_bg_name(str(it.get("name") or ""))
            and str(it.get("name") or "").lower() not in used
        ]
        if temple_hits:
            chosen = temple_hits[shot_index % len(temple_hits)]
            cat = {"backgrounds": [chosen]}
            local_p = dab.resolve_asset_to_local(str(chosen.get("name") or ""), cat, category="backgrounds")
            if local_p and local_p.is_file() and local_p.stat().st_size > 2000:
                used.add(str(chosen.get("name") or "").lower())
                import shared_media_core as smc

                if smc._save_image_bytes(local_p.read_bytes(), out_path, (HF_W, HF_H)):
                    print(f"🏯 [Mode 06 Visual Bank 02_backgrounds] ใช้ฉากวัดไร้ผู้คน: {chosen.get('name')}", flush=True)
                    return out_path
    except Exception:
        pass

    # Clean local repo people-free temple background fallback (`assets/backgrounds/bg_temple_morning.jpg`)
    for bg_dir in (repo_root / "assets" / "backgrounds", repo_root / "assets" / "asset_bank" / "backgrounds"):
        if not bg_dir.is_dir():
            continue
        cands = [
            p
            for p in sorted(bg_dir.iterdir())
            if p.is_file()
            and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
            and is_mode06_temple_bg_name(p.stem)
            and p.name.lower() not in used
        ]
        if cands:
            pick = cands[shot_index % len(cands)]
            used.add(pick.name.lower())
            try:
                import shared_media_core as smc

                if smc._save_image_bytes(pick.read_bytes(), out_path, (HF_W, HF_H)):
                    print(f"🏯 [Mode 06 Local Temple BG] ใช้ฉากวัดไร้ผู้คน: {pick.name}", flush=True)
                    return out_path
            except Exception:
                shutil.copyfile(pick, out_path)
                return out_path
    return None


def _gatekeep_cast_before_render(script_data: dict, mode_key: str) -> None:
    # V12.3: ขาดตัวละคร -> เก็บบทลงชีตเป็น 'รอสร้างตัวละคร' (ไม่ตัดเป็นผลิตแล้ว) + แจ้ง Telegram + ตั้ง CAST_WAITING=true
    import os, re, sys
    mode_u = str(mode_key or "").upper()
    if not ("WALK" in mode_u or "NEN" in mode_u or "JONG" in mode_u or "COMIC" in mode_u):
        return

    # Auto-resolve optional `cast` / `> CAST:` custom characters for Mode 06 via CF FLUX ($0) + auto-cutout
    custom_cast = script_data.get("cast")
    if isinstance(custom_cast, list) and custom_cast:
        try:
            import auto_cast_builder as _acb

            _acb.ensure_script_cast_assets(custom_cast, mode="06", upload_to_bank=True)
        except Exception as _ex:
            print(f"⚠️ [Mode 06 AutoCast] {_ex}", flush=True)

    req = set()
    if "WALK" in mode_u or "NEN" in mode_u or "COMIC" in mode_u:
        if "NEN" in mode_u:
            # Dedicated Mode 06 sprites satisfy the cast gate immediately if present
            if (M06_SPRITES_DIR / "m06_nen_neutral.png").is_file() and (M06_SPRITES_DIR / "m06_monk_neutral.png").is_file():
                return
            req.update(["m06_nen_neutral", "m06_monk_neutral"])
        else:
            req.update(["ton", "friend"])
    elif "JONG" in mode_u:
        req.add("jong")
    for sc in (script_data.get("scenes") or []):
        for k_id in ("char_id", "speaker"):
            cid = str(sc.get(k_id) or "").strip().lower()
            if cid and cid not in ("narrator", "none", "auto", "system"):
                if "NEN" in mode_u and cid in ("nen", "dharma", "monk", "m06_nen", "m06_monk"):
                    continue
                req.add(cid)
    if not req:
        return
    try:
        from cast_gatekeeper import check_and_enqueue_missing_cast
        ep_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(script_data.get("episode_code") or script_data.get("episode_id") or script_data.get("title") or mode_u))[:28] or mode_u
        missing = check_and_enqueue_missing_cast(ep_id, sorted(req))
        if missing:
            try:
                import missing_assets_queue as _maq

                _maq.record_and_notify_missing_assets(
                    [
                        {
                            "mode": str(os.environ.get("MODE_CODE") or "06"),
                            "asset_type": "sprite",
                            "name": str(m_id),
                            "target_path": f"assets/sprites/m06/{m_id}.png",
                            "style_prompt": f"2D Thai storybook character sprite '{m_id}' clean transparent PNG cutout, dark brown outline, no white sticker halo",
                        }
                        for m_id in missing
                    ],
                    mode=str(os.environ.get("MODE_CODE") or "06"),
                )
            except Exception:
                pass
        if missing and str(os.environ.get("ALLOW_SVG_FALLBACK", "")).lower() not in ("1", "true"):
            _v7_sync_drive_and_sheet(script_data, mode_key, [], status_label="รอสร้างตัวละคร")
            gh_env = os.environ.get("GITHUB_ENV", "")
            if gh_env:
                with open(gh_env, "a", encoding="utf-8") as _ef:
                    _ef.write("CAST_WAITING=true\n")
                    _ef.write("DHARMA_CAST_WAITING=true\n")
            print(f"⏸️ [V12.3 Cast Gatekeeper] หยุดก่อนเรนเดอร์เพื่อรอสร้างตัวละครบน Tampermonkey: {missing} (แจ้ง Telegram + เก็บสถานะ 'รอสร้างตัวละคร' แล้ว)", flush=True)
            sys.exit(0)
    except SystemExit:
        raise
    except Exception as e:
        print(f"⚠️ Cast Gatekeeper check skipped: {e}", flush=True)

def _v7_sync_drive_and_sheet(script_data: dict, mode_key: str, img_files: list, status_label: str = "ผลิตแล้ว"):
    try:
        from dharma_drive_sync import sync_episode_to_sheet_v7
        sync_episode_to_sheet_v7(
            script_data=script_data,
            story_mode=mode_key,
            status=status_label,
            image_paths=img_files,
            idea_text=str(os.environ.get("EP_QUERY", "") or script_data.get("title", "")),
        )
    except Exception as e:
        print(f"⚠️ V7 Drive/Sheet sync skipped: {e}", flush=True)

HF_FPS = 24
FINAL_TAIL_HOLD_SEC = 0.70
WALK_POSE_HOLD_SEC = 2.50


def _pick_responsive_title_font_px(text: str, base_px: int = 34, mid_px: int = 28, compact_px: int = 24) -> int:
    """Auto-scale Thai header/title font size when text wraps to 2 lines so words never truncate."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    n = len(clean)
    if n <= 18:
        return base_px
    if n <= 32:
        return mid_px
    return compact_px


_THAI_DIGITS = "๐๑๒๓๔๕๖๗๘๙"
_ARABIC_TO_THAI = str.maketrans("0123456789", _THAI_DIGITS)
_THAI_TO_ARABIC = str.maketrans(_THAI_DIGITS, "0123456789")
_CARD_COUNT_RE = re.compile(
    r"(?<![0-9๐-๙])([1-9]|[๑-๙])(\s*(?:วิธี|ข้อคิด|ข้อห้าม|ข้อ|เคล็ดลับ|หลัก|อย่าง|ประการ|เรื่อง|ขั้น|สิ่ง|แนวทาง|ทาง|บทเรียน|เทคนิค|กฎ|นิสัย))"
)


def sync_bullet_card_heading_count(heading: str, items: list) -> str:
    """Sync any numeric count in a summary card heading with the actual rendered bullet item count."""
    h = str(heading or "").strip()
    n = len([x for x in (items or []) if str(x).strip()][:4])
    if not h or n <= 0:
        return h

    def _repl(m: re.Match) -> str:
        raw_num = m.group(1)
        use_thai = raw_num in _THAI_DIGITS
        cur_val = int(raw_num.translate(_THAI_TO_ARABIC))
        if cur_val == n:
            return m.group(0)
        rep = str(n).translate(_ARABIC_TO_THAI) if use_thai else str(n)
        return f"{rep}{m.group(2)}"

    return _CARD_COUNT_RE.sub(_repl, h, count=1)


_BULLET_LEADING_NUM_RE = re.compile(
    r"^\s*(?:ข้อ(?:ที่)?\s*)?(?:[0-9๐-๙]{1,2}\s*[\.\)\:\-]|[\•\-\*–—])\s*"
)


def strip_bullet_leading_number(text: str) -> str:
    """Strip duplicate manual numbering (e.g. '1. ', '01) ', '๑. ', 'ข้อ 1: ') from glass-card bullets."""
    s = str(text or "").strip()
    for _ in range(2):
        cleaned = _BULLET_LEADING_NUM_RE.sub("", s).strip()
        if cleaned == s:
            break
        s = cleaned
    return s


def normalize_mode06_speaker_label(speaker: str, speaker_name: str, mode_key: str = "") -> str:
    """Normalize Mode 06 speaker pill label so monk speaker always renders as 'หลวงพี่ธรรม' and novice as 'เณรน้อย'."""
    spk = str(speaker or "").strip().lower()
    raw_name = str(speaker_name or "").strip()
    mk = str(mode_key or "").upper()
    is_m06 = ("NEN" in mk) or ("DHARMA_FRIENDS" in mk) or spk in ("nen", "dharma", "monk", "m06_nen", "m06_monk")
    if not is_m06:
        return raw_name
    if spk in ("dharma", "monk", "m06_monk") or raw_name in ("พี่ธรรม", "หลวงพี่ธรรม", "หลวงพี่"):
        return "หลวงพี่ธรรม"
    if spk in ("nen", "m06_nen") or "เณร" in raw_name:
        return "เณรน้อย"
    return raw_name


def synthesize_mode_ambient(dur_sec: float, mode_key: str, out_wav: Path) -> bool:
    import random as _rand
    repo_root = Path(__file__).resolve().parent.parent
    cands = []
    kit_dharma = repo_root / "assets" / "bgm" / "dharma" / "bgm_dharma_01_River_Meditation.mp3"
    if kit_dharma.is_file() and kit_dharma.stat().st_size > 20_000:
        cands.append(kit_dharma)
    if not cands:
        for d in (repo_root / "assets" / "bgm" / "dharma", repo_root / "assets" / "bgm"):
            if d.exists():
                cands.extend(
                    p for p in sorted(d.iterdir())
                    if p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a") and p.stat().st_size > 20_000
                )
            if cands:
                break
    if not cands:
        return False
    src = _rand.choice(cands)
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


def build_jcut_master_audio(
    scene_wavs: list,
    scene_durs: list,
    mode_key: str,
    out_wav: Path,
    work_dir: Path,
    overlap: float = 0.22,
    sfx_events: Optional[list] = None,
):
    assert scene_wavs, "No scene wav files"
    starts = []
    cur = 0.0
    for idx, dur in enumerate(scene_durs):
        starts.append(cur)
        step = max(0.8, dur - (overlap if idx < len(scene_durs) - 1 else 0.0))
        cur += step
    total_dur = starts[-1] + scene_durs[-1] + FINAL_TAIL_HOLD_SEC

    voice_track = work_dir / "master_voice_only.wav"
    if len(scene_wavs) == 1:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(scene_wavs[0]), "-af", f"apad=whole_dur={total_dur:.3f}", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(voice_track)],
            check=True,
        )
    else:
        cmd = ["ffmpeg", "-y", "-v", "error"]
        for w in scene_wavs:
            cmd += ["-i", str(w)]
        filters = []
        labels = []
        for idx, st in enumerate(starts):
            ms = int(round(st * 1000.0))
            filters.append(f"[{idx}:a]adelay={ms}|{ms},apad[a{idx}]")
            labels.append(f"[a{idx}]")
        fc = ";".join(filters) + f";{''.join(labels)}amix=inputs={len(scene_wavs)}:duration=longest:normalize=0[vout]"
        cmd += ["-filter_complex", fc, "-map", "[vout]", "-t", f"{total_dur:.3f}", "-ar", "44100", "-ac", "2", str(voice_track)]
        subprocess.run(cmd, check=True)

    amb_wav = work_dir / "mode_ambient.wav"
    if synthesize_mode_ambient(total_dur, mode_key, amb_wav) and amb_wav.exists() and amb_wav.stat().st_size > 4000:
        import audio_mastering as _am

        _m_hint = str(os.environ.get("MODE_CODE") or ("06" if "NEN" in str(mode_key or "").upper() else "10")).strip()
        duck_fc = _am.build_ducking_and_master_filter(
            duration_sec=total_dur,
            target_lufs=-14.5,
            true_peak_db=-1.5,
            bgm_volume=_am.get_default_bgm_volume(_m_hint),
            fade_in_sec=1.0,
            fade_out_sec=1.8,
        )
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(voice_track),
                "-i", str(amb_wav),
                "-filter_complex", duck_fc,
                "-map", "[aout]",
                "-t", f"{total_dur:.3f}",
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                str(out_wav),
            ],
            check=True,
        )
    else:
        print("ℹ️ [HyperFrames] ไม่พบไฟล์ BGM จริงใน assets/bgm/ -> คงเสียงพากย์ล้วน (ไม่สร้าง sine drone)", flush=True)
        try:
            import shared_media_core as _smc

            _smc.select_bgm_for_mood("dharma", mode=str(os.environ.get("MODE_CODE") or "06"), min_tracks=1)
        except Exception:
            pass
        shutil.copyfile(voice_track, out_wav)

    if sfx_events:
        try:
            import audio_mastering as _am

            _am.mix_sfx_events_into_wav(out_wav, sfx_events, sfx_gain_db=-7.5)
        except Exception:
            pass
    return starts, total_dur


def clamp_global_subtitles(scenes_meta: list) -> list:
    """กันซับซ้อนทับกันข้ามบรรทัดและข้ามซีน 100% (Audit Gate)"""
    flat = []
    for sc_i, sc in enumerate(scenes_meta):
        st0 = sc["start"]
        sc_end = st0 + sc["dur"]
        for sub in sc.get("subtitles", []):
            gs = st0 + sub["s"]
            ge = min(sc_end - 0.08, st0 + sub["e"])
            flat.append([sc_i, gs, ge, sub["text"]])
    for i in range(len(flat) - 1):
        max_end = flat[i + 1][1] - 0.12
        if flat[i][2] > max_end:
            flat[i][2] = max(flat[i][1] + 0.18, max_end)
    for sc in scenes_meta:
        sc["subtitles"] = []
    for sc_i, gs, ge, txt in flat:
        st0 = scenes_meta[sc_i]["start"]
        scenes_meta[sc_i]["subtitles"].append({
            "s": round(max(0.0, gs - st0), 3),
            "e": round(max(0.20, ge - st0), 3),
            "text": txt,
        })
    return scenes_meta


def build_hyperframes_html(script: dict, timeline_scenes: list, total_dur: float, mode_key: str, has_local_fonts: bool) -> str:
    raw_title = core.sanitize_display_text(script.get("title") or "ธรรมใกล้ใจ")
    title_safe = html_lib.escape(raw_title)
    title_font_px = _pick_responsive_title_font_px(raw_title, base_px=34, mid_px=28, compact_px=24)
    is_montage = "MONTAGE" in str(mode_key or "").upper()

    font_faces = ""
    if has_local_fonts:
        font_faces = (
            "    @font-face { font-family: 'KanitLocal'; src: url('./assets/fonts/Kanit-Regular.ttf') format('truetype'); font-weight: 400; font-style: normal; }\n"
            "    @font-face { font-family: 'KanitLocal'; src: url('./assets/fonts/Kanit-Medium.ttf') format('truetype'); font-weight: 500; font-style: normal; }\n"
            "    @font-face { font-family: 'KanitLocal'; src: url('./assets/fonts/Kanit-Bold.ttf') format('truetype'); font-weight: 700; font-style: normal; }\n"
        )

    normalized_scenes = []
    for sc in (timeline_scenes or []):
        sc_copy = dict(sc)
        sc_copy["speaker_name"] = normalize_mode06_speaker_label(
            str(sc_copy.get("speaker") or ""),
            str(sc_copy.get("speaker_name") or ""),
            mode_key=mode_key,
        )
        b_items = [
            strip_bullet_leading_number(b)
            for b in (sc_copy.get("bullet_card") or [])
            if strip_bullet_leading_number(b)
        ]
        if b_items:
            sc_copy["bullet_card"] = b_items[:4]
            sc_copy["caption_pop"] = sync_bullet_card_heading_count(
                sc_copy.get("caption_pop") or "",
                sc_copy["bullet_card"],
            )
            # Never render a competing hero_quote banner over a glass-card summary
            sc_copy["hero_quote"] = ""
        normalized_scenes.append(sc_copy)

    payload_json = json.dumps(
        {
            "title": raw_title,
            "sutta_ref": core.sanitize_display_text(script.get("sutta_ref") or ""),
            "mode": mode_key,
            "is_montage": is_montage,
            "pose_hold_sec": WALK_POSE_HOLD_SEC,
            "tail_hold_sec": FINAL_TAIL_HOLD_SEC,
            "total_dur": round(total_dur, 3),
            "scenes": normalized_scenes,
        },
        ensure_ascii=False,
    )

    tpl = '''<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=1080, height=1920, initial-scale=1.0" />
  <title>__TITLE__</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Kanit:wght@300;400;500;700&display=swap" rel="stylesheet" />
  <script src="https://cdn.jsdelivr.net/npm/gsap@3/dist/gsap.min.js"></script>
  <style>
__FONT_FACES__
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body {
      width: 1080px; height: 1920px; background: #07080c;
      overflow: hidden; font-family: 'KanitLocal', 'Kanit', 'Noto Sans Thai', 'Garuda', 'Loma', sans-serif;
      -webkit-font-smoothing: antialiased;
    }
    #stage {
      position: relative; width: 720px; height: 1280px;
      transform: scale(1.5); transform-origin: top left;
      overflow: hidden; background: #0a0c12; color: #fffbf4;
    }
    #shots-layer { position: absolute; inset: 0; z-index: 1; }
    .clip { position: absolute; inset: 0; overflow: hidden; }
    .scene-inner { position: absolute; inset: 0; opacity: 0; visibility: hidden; will-change: transform, opacity, clip-path, filter; }
    .shot-img { position: absolute; inset: -6%; width: 112%; height: 112%; object-fit: cover; will-change: transform, filter; }
    #paper-frame {
      position: absolute; inset: 0; z-index: 9; pointer-events: none;
      box-shadow: inset 0 0 0 10px rgba(249, 243, 232, 0.12), inset 0 0 70px rgba(24, 18, 12, 0.42);
    }
    #hero-quote-layer {
      position: absolute; inset: 0; z-index: 24; pointer-events: none;
      display: flex; align-items: center; justify-content: center; padding: 0 54px;
    }
    .hq-box {
      position: absolute; max-width: 624px; text-align: center; opacity: 0; visibility: hidden;
      padding: 18px 24px; border-radius: 18px; background: rgba(16, 14, 12, 0.56);
      backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px);
    }
    .hq-text {
      font-size: 32px; line-height: 1.32; font-weight: 700; color: #fffaf0;
      text-shadow: 0 4px 22px rgba(0, 0, 0, 0.85);
      white-space: normal; word-break: keep-all; overflow-wrap: break-word; text-wrap: balance;
    }
    .hq-underline { display: block; width: 160px; height: 10px; margin: 12px auto 0; }
    #mood-grade {
      position: absolute; inset: 0; z-index: 5; pointer-events: none;
      mix-blend-mode: soft-light; opacity: 0.35;
      background: radial-gradient(circle at 50% 35%, rgba(255, 214, 153, 0.28), rgba(14, 22, 38, 0.52));
    }
    #light-leak {
      position: absolute; top: -180px; left: -240px; width: 560px; height: 760px;
      z-index: 6; pointer-events: none; border-radius: 50%;
      background: radial-gradient(circle, rgba(255, 198, 120, 0.24) 0%, rgba(255, 160, 82, 0.08) 45%, rgba(0, 0, 0, 0) 75%);
      mix-blend-mode: screen; opacity: 0.55;
    }
    #film-grain {
      position: absolute; inset: -40px; z-index: 7; pointer-events: none; opacity: 0.055;
      background-image:
        radial-gradient(rgba(255,255,255,0.6) 1px, transparent 0),
        radial-gradient(rgba(255,240,210,0.4) 1px, transparent 0);
      background-size: 4px 4px, 7px 7px; background-position: 0 0, 2px 3px;
    }
    #scrim {
      position: absolute; inset: 0; z-index: 8; pointer-events: none;
      background:
        linear-gradient(to bottom, rgba(8, 10, 16, 0.52) 0%, rgba(8, 10, 16, 0.0) 20%),
        linear-gradient(to top, rgba(8, 10, 16, 0.86) 0%, rgba(8, 10, 16, 0.56) 24%, rgba(8, 10, 16, 0.0) 46%);
    }
    /* Universal 9:16 Safe-Zone (720x1280 stage @ 1.5x = 1080x1920): top >= 210px, right >= 155px, bottom >= 380px */
    #top-progress-track {
      position: absolute; top: 142px; left: 32px; right: 104px; height: 2px;
      background: rgba(255, 250, 240, 0.18); z-index: 15; overflow: hidden; border-radius: 2px;
    }
    #top-progress-bar { width: 100%; height: 100%; background: linear-gradient(90deg, #e8c27c, #fff5dc); transform-origin: left center; }
    #brand-watermark {
      position: absolute; top: 154px; left: 32px; right: 104px; text-align: center;
      font-size: 16px; font-weight: 500; letter-spacing: 3.5px;
      color: rgba(255, 248, 234, 0.78); text-shadow: 0 2px 8px rgba(0, 0, 0, 0.55);
      z-index: 15; opacity: 0; visibility: hidden;
    }
    /* Locked consistent opening header from t=0.0s (no 0:00->0:01 title flash, clean 2-line wrap, safe right margin) */
    #opening-title {
      position: absolute; top: 176px; left: 32px; right: 104px;
      text-align: center; z-index: 20; pointer-events: none;
    }
    .ot-eyebrow {
      font-size: 15px; font-weight: 400; letter-spacing: 5px; color: #f4d69c;
      text-shadow: 0 2px 10px rgba(0, 0, 0, 0.65); margin-bottom: 10px; opacity: 1; visibility: visible;
    }
    .ot-line {
      width: 96px; height: 2px; margin: 0 auto;
      background: linear-gradient(90deg, transparent, #e8c27c, transparent);
      transform-origin: center; opacity: 0.9; visibility: visible;
    }
    .ot-main {
      margin: 12px auto; max-width: 584px;
      font-size: __TITLE_FONT_PX__px; line-height: 1.30; font-weight: 700; color: #fffcf5;
      text-shadow: 0 4px 20px rgba(0, 0, 0, 0.76), 0 1px 4px rgba(0, 0, 0, 0.92);
      white-space: normal; word-break: keep-all; overflow-wrap: break-word; text-wrap: balance;
      opacity: 1; visibility: visible;
    }
    #end-fade-curtain {
      position: absolute; inset: 0; z-index: 90; pointer-events: none;
      background: #07080c; opacity: 0;
    }
    /* Layer 4.5: Mode 12-Parity 2.5D Two-Shot Stage anchored directly above lifted subtitle box & right >= 12.2% */
    #walk-stage {
      position: absolute; left: 0; right: 0; bottom: 364px; height: 350px;
      z-index: 20; pointer-events: none; display: none;
      align-items: flex-end; justify-content: space-between; padding: 0 88px 0 22px;
    }
    #walk-fg-bar {
      position: absolute; left: 32px; right: 104px; bottom: 356px; height: 14px;
      z-index: 26; pointer-events: none; display: none; border-radius: 6px;
      background: linear-gradient(180deg, rgba(226, 186, 120, 0.92) 0%, rgba(120, 78, 36, 0.96) 55%, rgba(56, 34, 16, 0.98) 100%);
      border-top: 2px solid rgba(255, 236, 194, 0.72);
      box-shadow: 0 -6px 18px rgba(8, 10, 16, 0.45), 0 4px 12px rgba(0, 0, 0, 0.55);
    }
    .walk-actor { position: relative; width: 285px; height: 350px; transform-origin: center bottom; transition: filter 0.25s ease; }
    .walk-png { width: 100%; height: 100%; object-fit: contain; object-position: bottom center; transform-origin: center bottom; filter: drop-shadow(0 12px 18px rgba(0,0,0,0.34)); }
    .emote-pop { position: absolute; top: 8px; right: 18px; font-size: 40px; opacity: 0; transform: scale(0.4); filter: drop-shadow(0 4px 10px rgba(0,0,0,0.4)); pointer-events: none; }

    /* Layer 4.6: Surreal Dharma Art (Letterbox + Double Exposure) */
    body.surreal-mode { background: #000000 !important; }
    body.surreal-mode #bg-layer,
    body.surreal-mode #shots-layer {
      top: 22% !important; bottom: 22% !important; left: 0; right: 0;
      overflow: hidden; border-top: 1px solid rgba(255,255,255,0.08); border-bottom: 1px solid rgba(255,255,255,0.08);
    }
    body.surreal-mode #paper-frame,
    body.surreal-mode #mood-grade,
    body.surreal-mode #title-card,
    body.surreal-mode #opening-title { display: none !important; }
    body.surreal-mode .sub-box {
      bottom: 27% !important; background: transparent !important; backdrop-filter: none !important;
      box-shadow: none !important; border: none !important;
    }
    body.surreal-mode .sub-speaker { display: none !important; }
    body.surreal-mode .sub-text {
      font-size: 32px !important; font-weight: 500 !important; color: #ffffff !important;
      text-shadow: 0 3px 18px rgba(0,0,0,0.95), 0 1px 4px rgba(0,0,0,0.98) !important;
      letter-spacing: 0.4px;
    }
    #surreal-centerpiece {
      position: absolute; top: 22%; bottom: 22%; left: 0; right: 0;
      z-index: 14; pointer-events: none; display: none; overflow: hidden;
    }
    #surreal-centerpiece img {
      width: 100%; height: 100%; object-fit: cover;
      mix-blend-mode: screen; opacity: 0.76; filter: contrast(1.12) saturate(1.15);
    }
    #surreal-particles {
      position: absolute; top: 22%; bottom: 22%; left: 0; right: 0;
      z-index: 16; pointer-events: none; display: none; overflow: hidden;
    }
    .s-mote {
      position: absolute; width: 6px; height: 6px; border-radius: 50%;
      background: radial-gradient(circle, rgba(255,244,214,0.95), rgba(255,220,150,0));
    }
    /* V6.6 Sprite-Swap Stack + Hero Quote Upper Safe Zone in WALK_ mode */
    .sprite-stack { position: relative; width: 100%; height: 100%; transform-origin: center bottom; }
    .sprite-frame {
      position: absolute; inset: 0; width: 100%; height: 100%;
      object-fit: contain; object-position: bottom center;
      filter: drop-shadow(0 12px 18px rgba(0,0,0,0.34));
      will-change: opacity;
    }
    body.walk-mode #hero-quote-layer,
    body.walk-mode #hero-layer,
    body.walk-mode .hero-quote-box,
    body.walk-mode .hero-quote-wrap,
    body.walk-mode .hero-quote,
    body.walk-mode #hero-quote {
      top: 196px !important;
      left: 32px !important;
      right: 104px !important;
      bottom: auto !important;
      padding: 0 !important;
      transform: none !important;
    }
    /* Safe-zone clearance: closing summary card starts below y=14% (204px stage = 306px @ 1080x1920), clears right TikTok column, stays above characters */
    body.walk-mode #cards-layer {
      top: 204px !important;
      bottom: auto !important;
      left: 32px !important;
      right: 104px !important;
      width: auto !important;
      align-items: flex-start !important;
      justify-content: flex-start !important;
      padding-top: 0 !important;
    }
    body.walk-mode .bullet-card,
    body.walk-mode .summary-card,
    body.walk-mode #cards-layer > div {
      max-height: 295px !important;
      padding: 14px 18px !important;
      margin-top: 0 !important;
      transform-origin: top center !important;
    }
    #cards-layer { position: absolute; top: 204px; left: 32px; right: 104px; width: auto; z-index: 22; pointer-events: none; }
    .glass-card {
      position: absolute; top: 0; left: 0; width: 100%; padding: 14px 18px 12px;
      border-radius: 20px; background: rgba(252, 247, 236, 0.92);
      backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
      border: 1px solid rgba(206, 170, 106, 0.72);
      box-shadow: 0 18px 42px rgba(8, 10, 16, 0.38), inset 0 1px 0 rgba(255, 255, 255, 0.75);
      opacity: 0; visibility: hidden;
    }
    .gc-head { font-size: 20px; font-weight: 700; color: #704216; padding-bottom: 8px; border-bottom: 1px solid rgba(206, 170, 106, 0.45); margin-bottom: 10px; }
    .gc-item { display: flex; align-items: flex-start; gap: 10px; margin-bottom: 8px; opacity: 0; visibility: hidden; }
    .gc-num { font-size: 16px; font-weight: 700; color: #b27a2a; min-width: 24px; padding-top: 2px; }
    .gc-txt { font-size: 18px; line-height: 1.32; font-weight: 500; color: #26221e; }
    .gc-ref { margin-top: 6px; font-size: 13px; color: #806c54; }
    /* Universal 9:16 Safe-Zone subtitle dock (bottom:254px stage = 381px @ 1080x1920, left:48px, right:156px) */
    #sub-layer {
      position: absolute; left: 32px; right: 104px; width: auto; bottom: 254px; min-height: 76px;
      display: flex; flex-direction: column; justify-content: flex-end; align-items: stretch;
      z-index: 42; pointer-events: none;
    }
    .sub-block {
      position: absolute; bottom: 0; left: 0; right: 0;
      display: flex; flex-direction: column; align-items: flex-start;
      opacity: 0; visibility: hidden;
    }
    /* Speaker pill docked cleanly to the top-left edge of the subtitle box (never over character faces) */
    .sub-speaker {
      position: relative; z-index: 48; align-self: flex-start;
      display: inline-flex; align-items: center; gap: 6px;
      padding: 3px 14px; margin-left: 10px; margin-bottom: -8px;
      border-radius: 10px 10px 10px 4px;
      background: rgba(20, 24, 34, 0.94);
      border: 1.5px solid rgba(246, 210, 128, 0.78);
      font-size: 16px; font-weight: 600; letter-spacing: 0.4px; color: #f8d692;
      box-shadow: 0 4px 12px rgba(0, 0, 0, 0.45);
    }
    .sub-text {
      width: 100%; padding: 12px 15px 10px;
      border-radius: 14px;
      background: rgba(10, 14, 24, 0.86);
      border: 1px solid rgba(248, 224, 170, 0.24);
      box-shadow: 0 8px 24px rgba(0, 0, 0, 0.50);
      font-size: 23px; line-height: 1.36; font-weight: 600; color: #fffbf4;
      text-align: center;
      text-shadow: 0 2px 8px rgba(0, 0, 0, 0.90);
      word-break: keep-all; overflow-wrap: break-word;
    }
      /* === Mode 12-Parity 2.5D Studio Thai Typography & Universal 9:16 Safe-Zone === */
    body {
      font-family: 'IBM Plex Sans Thai', 'Noto Sans Thai', 'Kanit', sans-serif !important;
      -webkit-font-smoothing: antialiased;
      text-rendering: optimizeLegibility;
    }
    /* Characters positioned directly ABOVE lifted subtitle box (364px stage = 546px @ 1080x1920) & nudged inward right >= 12.2% */
    body.walk-mode #walk-stage {
      bottom: 364px !important;
      height: 350px !important;
      z-index: 20 !important;
      justify-content: space-between !important;
      padding: 0 88px 0 22px !important;
    }
    body.walk-mode #walk-fg-bar {
      display: block !important;
      left: 32px !important;
      right: 104px !important;
      bottom: 356px !important;
      border-radius: 6px !important;
    }
    body.walk-mode .walk-actor {
      width: 285px !important;
      height: 350px !important;
    }
    /* Universal 9:16 Safe-Zone subtitle dock (bottom:254px stage = 381px @ 1080x1920, left:48px, right:156px) */
    body.walk-mode #caption-layer,
    body.walk-mode #sub-layer,
    body.walk-mode #sub-wrap,
    body.walk-mode #subtitle-layer,
    body.walk-mode #subtitle-wrap,
    body.walk-mode .sub-box,
    body.walk-mode .subtitle-box {
      bottom: 254px !important;
      left: 32px !important;
      right: 104px !important;
      width: auto !important;
      max-width: none !important;
      top: auto !important;
      z-index: 45 !important;
      padding-left: 0 !important;
      padding-right: 0 !important;
    }
    /* Clean Thai subtitle readability inside docked subtitle box (zero character body overlap) */
    #sub-line,
    #sub-text,
    #subtitle-text,
    .caption-text,
    .sub-text,
    .subtitle-text {
      font-family: 'IBM Plex Sans Thai', 'Noto Sans Thai', 'Kanit', sans-serif !important;
      font-weight: 600 !important;
      font-size: 24px !important;
      line-height: 1.38 !important;
      letter-spacing: 0.01em !important;
      color: #ffffff !important;
      text-shadow: 0 2px 8px rgba(0, 0, 0, 0.92) !important;
      background: rgba(10, 14, 24, 0.86) !important;
      border: 1px solid rgba(248, 224, 170, 0.24) !important;
      border-radius: 14px !important;
      padding: 13px 16px 11px !important;
      display: block !important;
      width: 100% !important;
      max-width: 100% !important;
    }
    #speaker-pill,
    #spk-badge,
    .speaker,
    .speaker-badge,
    .speaker-pill,
    .speaker_name,
    .sub-speaker {
      font-family: 'IBM Plex Sans Thai', 'Noto Sans Thai', 'Kanit', sans-serif !important;
      font-weight: 600 !important;
      font-size: 16px !important;
      letter-spacing: 0.02em !important;
      padding: 3px 14px !important;
      margin-left: 10px !important;
      margin-bottom: -8px !important;
      align-self: flex-start !important;
      background: rgba(20, 24, 34, 0.94) !important;
      color: #f8d692 !important;
      border: 1.5px solid rgba(246, 210, 128, 0.78) !important;
    }
    body.surreal-mode #sub-layer {
      bottom: 27% !important; background: transparent !important; backdrop-filter: none !important;
      box-shadow: none !important; border: none !important;
    }
  </style>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Thai:wght@400;500;600;700&family=Noto+Sans+Thai:wght@400;500;600;700&display=swap" />
</head>
<body>
  <div id="stage" data-composition-id="ep_stage" data-expect-characters="__EXPECT_CHARS__" data-start="0" data-duration="__DUR__" data-width="__W__" data-height="__H__">
    <div id="shots-layer"></div>
    <div id="mood-grade"></div>
    <div id="light-leak"></div>
    <div id="film-grain"></div>
    <div id="scrim"></div>
    <div id="top-progress-track"><div id="top-progress-bar"></div></div>
    <div id="brand-watermark">ธรรมใกล้ใจ</div>
    <div id="opening-title">
      <div class="ot-eyebrow">ธ ร ร ม ใ ก ล้ ใ จ</div>
      <div class="ot-line ot-line-top"></div>
      <div class="ot-main">__TITLE__</div>
      <div class="ot-line ot-line-bot"></div>
    </div>
    <div id="paper-frame"></div>
    <div id="hero-quote-layer"></div>
    <div id="walk-stage"></div>
    <div id="walk-fg-bar"></div>
    <div id="surreal-centerpiece"></div>
    <div id="surreal-particles"></div>
    <div id="cards-layer"></div>
    <div id="sub-layer"></div>
    <div id="end-fade-curtain"></div>
  </div>
  <script>
    const DATA = __PAYLOAD__;
    const shotsLayer = document.getElementById("shots-layer");
    const cardsLayer = document.getElementById("cards-layer");
    const subLayer = document.getElementById("sub-layer");

    window.__timelines = window.__timelines || {};
    const tl = gsap.timeline({
      paused: true,
      onUpdate: function () {
        const curT = tl.time();
        window.__HF_TIME__ = curT;
        if (typeof window.__V92_RENDER_AT__ === "function") {
          window.__V92_RENDER_AT__(curT);
        }
      }
    });

    tl.fromTo("#top-progress-bar", { scaleX: 0 }, { scaleX: 1, duration: DATA.total_dur, ease: "none" }, 0);
    tl.fromTo("#light-leak", { x: -40, y: -20, scale: 0.92, autoAlpha: 0.35 }, { x: 260, y: 180, scale: 1.18, autoAlpha: 0.58, duration: DATA.total_dur, ease: "sine.inOut" }, 0);

    const grainSteps = Math.max(8, Math.floor(DATA.total_dur * 6));
    for (let g = 0; g < grainSteps; g++) {
      const gx = ((g * 17) % 24) - 12;
      const gy = ((g * 29) % 24) - 12;
      tl.set("#film-grain", { x: gx, y: gy }, g / 6);
    }

    // Lock ONE consistent header title cleanly visible from t=0.0s (no 0:00->0:01 flash/snap)
    tl.set(["#opening-title .ot-eyebrow", "#opening-title .ot-main"], { y: 0, scale: 1, autoAlpha: 1 }, 0);
    tl.set("#opening-title .ot-line", { scaleX: 1, autoAlpha: 0.9 }, 0);
    tl.to(["#opening-title .ot-eyebrow", "#opening-title .ot-line", "#opening-title .ot-main"], {
      y: -12, autoAlpha: 0, filter: "blur(5px)", duration: 0.55, ease: "power2.in", stagger: 0.03
    }, 3.05);
    // Prevent double watermarking: Mode 06 / walk-mode uses central broadcast PNG (06.png @suttadailyth)
    const _modePreview = String(DATA.mode || "").toUpperCase();
    const _isWalkBrandSkip = _modePreview.includes("WALK") || _modePreview.includes("NEN") || _modePreview.includes("DHARMA_FRIENDS");
    if (!_isWalkBrandSkip) {
      tl.fromTo("#brand-watermark", { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.55, ease: "power2.out" }, 3.55);
    } else {
      tl.set("#brand-watermark", { autoAlpha: 0, display: "none" }, 0);
    }

    const MOOD_BG = {
      sad: "radial-gradient(circle at 50% 35%, rgba(64, 112, 185, 0.28), rgba(10, 16, 32, 0.65))",
      warm: "radial-gradient(circle at 50% 35%, rgba(255, 206, 134, 0.34), rgba(34, 22, 12, 0.38))",
      calm: "radial-gradient(circle at 50% 35%, rgba(164, 194, 226, 0.20), rgba(12, 18, 30, 0.50))",
      teach: "radial-gradient(circle at 50% 35%, rgba(252, 232, 192, 0.32), rgba(28, 22, 16, 0.36))",
      shock: "radial-gradient(circle at 50% 35%, rgba(255, 178, 118, 0.28), rgba(20, 16, 36, 0.45))",
      smug: "radial-gradient(circle at 50% 35%, rgba(255, 196, 126, 0.28), rgba(24, 16, 26, 0.45))"
    };

    // Mode Setup: SURREAL_DHARMA_ART (Letterbox + Double Exposure) & WALK_ / NEN_DHARMA_WALK (2.5D)
    const modeStr = String(DATA.mode || "").toUpperCase();
    const isSurrealMode = modeStr.includes("SURREAL");
    const isWalkMode = modeStr.includes("WALK") || modeStr.includes("NEN") || modeStr.includes("DHARMA_FRIENDS");
    const isNenCast = modeStr.includes("NEN") || modeStr.includes("DHARMA_FRIENDS");

    if (isSurrealMode) {
      document.body.classList.add("surreal-mode");
      const cpBox = document.getElementById("surreal-centerpiece");
      const pBox = document.getElementById("surreal-particles");
      const firstShot = (DATA.scenes && DATA.scenes[0] && DATA.scenes[0].shots && DATA.scenes[0].shots[0]) || "";
      if (cpBox && firstShot) {
        cpBox.style.display = "block";
        const cpImg = document.createElement("img");
        cpImg.src = firstShot;
        cpBox.appendChild(cpImg);
        tl.fromTo(cpImg, { scale: 1.0, opacity: 0.68 }, { scale: 1.08, opacity: 0.84, duration: DATA.total_dur, ease: "sine.inOut" }, 0);
      }
      if (pBox) {
        pBox.style.display = "block";
        for (let i = 0; i < 18; i++) {
          const m = document.createElement("div");
          m.className = "s-mote";
          const x0 = (i * 41) % 700;
          const y0 = 60 + ((i * 53) % 580);
          m.style.left = x0 + "px";
          m.style.top = y0 + "px";
          pBox.appendChild(m);
          tl.fromTo(m,
            { x: 0, y: 0, opacity: 0.15, scale: 0.7 },
            { x: (i % 2 === 0 ? 45 : -45), y: -90 - (i % 4) * 25, opacity: 0.85, scale: 1.3, duration: DATA.total_dur, ease: "none" },
            0
          );
        }
      }
    }

    const walkStage = document.getElementById("walk-stage");
    let leftActor = null, rightActor = null;
    const CHAR_PNG_MAP = __CHAR_PNG_MAP__;
    const EMOTE_BY_MOOD = { tense: '💢', sad: '💧', calm: '✨', warm: '✨', epiphany: '💡', question: '❓' };
    function renderWalkActorHtml(kind) {
      const m06Key = (kind === "nen" || kind === "m06_nen") ? "m06_nen" : ((kind === "dharma" || kind === "monk" || kind === "m06_monk") ? "m06_monk" : kind);
      const baseSrc = (CHAR_PNG_MAP && (CHAR_PNG_MAP[m06Key + "_neutral"] || CHAR_PNG_MAP[m06Key] || CHAR_PNG_MAP[kind])) || "";
      const stepSrc = (CHAR_PNG_MAP && (CHAR_PNG_MAP[m06Key + "_step"] || CHAR_PNG_MAP[kind + "_step"])) || "";
      const talkSrc = (CHAR_PNG_MAP && (CHAR_PNG_MAP[m06Key + "_talk"] || CHAR_PNG_MAP[kind + "_talk"])) || "";
      const blinkSrc = (CHAR_PNG_MAP && (CHAR_PNG_MAP[m06Key + "_blink"] || CHAR_PNG_MAP[kind + "_blink"])) || "";
      let imgs = baseSrc ? `<img class="sprite-frame sp-base" data-actor="${m06Key}" src="${baseSrc}" style="opacity:1;" />` : "";
      if (stepSrc) imgs += `<img class="sprite-frame sp-step" data-actor="${m06Key}" src="${stepSrc}" style="opacity:0;" />`;
      if (talkSrc) imgs += `<img class="sprite-frame sp-talk" data-actor="${m06Key}" src="${talkSrc}" style="opacity:0;" />`;
      if (blinkSrc) imgs += `<img class="sprite-frame sp-blink" data-actor="${m06Key}" src="${blinkSrc}" style="opacity:0;z-index:5;" />`;
      return `<div class="actor-bob sprite-stack" style="will-change:transform;transform-origin:bottom center;">${imgs}<div class="emote-pop">✨</div></div>`;
    }

    if (isWalkMode && walkStage) {
      document.body.classList.add("walk-mode");
      walkStage.style.display = "flex";
      leftActor = document.createElement("div");
      leftActor.className = "walk-actor";
      leftActor.innerHTML = renderWalkActorHtml(isNenCast ? "m06_nen" : "friend");
      rightActor = document.createElement("div");
      rightActor.className = "walk-actor";
      rightActor.innerHTML = renderWalkActorHtml(isNenCast ? "m06_monk" : "ton");
      walkStage.appendChild(leftActor);
      walkStage.appendChild(rightActor);

      // Keep listening character completely still (0px movement, zero idle bobbing/jitter) — only allow rare natural blink
      const talkWindows = [[], []];
      (DATA.scenes || []).forEach((sc) => {
        const s0 = Number(sc.start || 0);
        const s1 = s0 + Number(sc.dur || sc.duration || 0);
        const spk = String(sc.speaker || sc.side || "").toLowerCase();
        const isLeft = spk === "left" || spk === "friend" || spk === "nen" || spk === "m06_nen";
        const isRight = spk === "right" || spk === "ton" || spk === "dharma" || spk === "monk" || spk === "m06_monk";
        if (isLeft) talkWindows[0].push([s0 - 0.05, s1 + 0.05]);
        if (isRight) talkWindows[1].push([s0 - 0.05, s1 + 0.05]);
      });
      const isTalkingAt = (ai, t) => talkWindows[ai].some(([a, b]) => t >= a && t <= b);

      [leftActor, rightActor].forEach((act, ai) => {
        const spBlink = act.querySelector(".sp-blink");
        if (spBlink) {
          for (let bt = 2.2 + ai * 1.4; bt < DATA.total_dur - 0.3; bt += 4.6) {
            if (isTalkingAt(ai, bt)) continue;
            tl.set(spBlink, { opacity: 1 }, bt);
            tl.set(spBlink, { opacity: 0 }, bt + 0.14);
          }
        }
      });
    }

    let globalShotCounter = 0;

    DATA.scenes.forEach((sc, scIdx) => {
      const scStart = sc.start;
      const scDur = sc.dur;
      const shots = sc.shots && sc.shots.length ? sc.shots : [];
      const nShots = Math.max(1, shots.length);
      const weights = nShots === 2 ? (scIdx % 2 === 0 ? [0.60, 0.40] : [0.40, 0.60])
                    : nShots === 3 ? [0.44, 0.26, 0.30]
                    : Array(nShots).fill(1 / nShots);
      let accOffset = 0;

      if (isWalkMode && leftActor && rightActor) {
        const spkLow = String(sc.speaker || "").toLowerCase();
        const isLeftSpk = (spkLow === "friend" || spkLow === "nen" || spkLow === "m06_nen");
        const isRightSpk = (spkLow === "ton" || spkLow === "dharma" || spkLow === "monk" || spkLow === "m06_monk");
        // Mode 12 parity: active speaker brightness(1.0) & gentle 1.03x scale; listener dimmed brightness(0.72), completely still (0px movement)
        tl.to(leftActor, {
          scale: isLeftSpk ? 1.03 : 0.985,
          opacity: 1.0,
          filter: isLeftSpk ? "brightness(1.0) saturate(1.03)" : (isRightSpk ? "brightness(0.72) saturate(0.86)" : "brightness(1.0)"),
          duration: 0.28,
          ease: "power2.out"
        }, scStart);
        tl.to(rightActor, {
          scale: isRightSpk ? 1.03 : 0.985,
          opacity: 1.0,
          filter: isRightSpk ? "brightness(1.0) saturate(1.03)" : (isLeftSpk ? "brightness(0.72) saturate(0.86)" : "brightness(1.0)"),
          duration: 0.28,
          ease: "power2.out"
        }, scStart);
        const talkAct = isLeftSpk ? leftActor : (isRightSpk ? rightActor : null);
        if (talkAct) {
          const bobEl = talkAct.querySelector(".actor-bob");
          const emoteEl = talkAct.querySelector(".emote-pop");
          const spBase = talkAct.querySelector(".sp-base");
          const spStep = talkAct.querySelector(".sp-step");
          const spTalk = talkAct.querySelector(".sp-talk");
          const spBlinkT = talkAct.querySelector(".sp-blink");
          if (spStep) tl.set(spStep, { opacity: 0 }, scStart);
          if (spBlinkT) tl.set(spBlinkT, { opacity: 0 }, scStart);

          if (emoteEl) {
            const em = EMOTE_BY_MOOD[sc.mood] || "✨";
            tl.set(emoteEl, { textContent: em }, scStart);
            tl.fromTo(emoteEl, { opacity: 0, scale: 0.4, y: 12 }, { opacity: 1, scale: 1.10, y: -6, duration: 0.35, ease: "back.out(2)" }, scStart + 0.1);
            tl.to(emoteEl, { opacity: 0, y: -20, duration: 0.35, ease: "power2.in" }, scStart + Math.min(scDur - 0.15, 2.0));
          }

          // Calm pose-hold cadence (2.2-3.0s hold, max 1-2 switches per shot)
          // + single ultra-slow GPU-composited sine breathing ONLY (scaleY 1.000 -> 1.006 over 5.0s cycle, zero vertical jitter)
          const POSE_HOLD_SEC = Math.max(2.2, Math.min(3.0, Number(DATA.pose_hold_sec || 2.5)));
          const maxSwitches = Math.min(2, Math.floor((scDur - 0.8) / POSE_HOLD_SEC));
          if (spTalk) {
            tl.set(spTalk, { opacity: 1 }, scStart);
            if (spBase) tl.set(spBase, { opacity: 0 }, scStart);
            if (spStep) tl.set(spStep, { opacity: 0 }, scStart);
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
        }
      }

      tl.set("#mood-grade", { background: MOOD_BG[sc.mood] || MOOD_BG.calm }, scStart);

      shots.forEach((shotSrc, shIdx) => {
        const clip = document.createElement("div");
        clip.className = "clip";
        const inner = document.createElement("div");
        inner.className = "scene-inner";
        const img = document.createElement("img");
        img.className = "shot-img";
        img.src = shotSrc;
        inner.appendChild(img);
        clip.appendChild(inner);
        shotsLayer.appendChild(clip);

        const shotDur = scDur * (weights[shIdx] || (1 / nShots));
        const sStart = scStart + accOffset;
        const sEnd = sStart + shotDur;
        accOffset += shotDur;
        const isFirstEver = (scIdx === 0 && shIdx === 0);
        const moveType = (globalShotCounter++) % 4;
        const transDur = DATA.is_montage ? 0.16 : 0.42;

        if (DATA.is_montage) {
          tl.fromTo(
            img,
            { scale: 1.09, x: (shIdx % 2 === 0 ? -8 : 8), y: 4, rotation: (shIdx % 2 === 0 ? -0.45 : 0.45) },
            { scale: 1.02, x: 0, y: -4, rotation: 0, duration: shotDur + transDur, ease: "power2.out" },
            sStart
          );
        } else if (moveType === 0) {
          tl.fromTo(img, { scale: 1.02, x: 0, y: 0 }, { scale: 1.11, x: -6, y: -8, duration: shotDur + transDur, ease: "sine.inOut" }, sStart);
        } else if (moveType === 1) {
          tl.fromTo(img, { scale: 1.12, x: 8, y: -6 }, { scale: 1.02, x: -4, y: 4, duration: shotDur + transDur, ease: "sine.inOut" }, sStart);
        } else if (moveType === 2) {
          tl.fromTo(img, { scale: 1.08, x: -20, y: 0 }, { scale: 1.08, x: 20, y: -6, duration: shotDur + transDur, ease: "sine.inOut" }, sStart);
        } else {
          tl.fromTo(img, { scale: 1.08, x: 20, y: -8 }, { scale: 1.06, x: -18, y: 8, duration: shotDur + transDur, ease: "sine.inOut" }, sStart);
        }

        if (isFirstEver) {
          tl.set(inner, { autoAlpha: 1 }, 0);
        } else if (shIdx === 0 && !DATA.is_montage && (scIdx % 2 === 1)) {
          tl.fromTo(
            inner,
            { autoAlpha: 1, clipPath: "inset(0% 0% 100% 0%)", filter: "blur(3px)" },
            { autoAlpha: 1, clipPath: "inset(0% 0% 0% 0%)", filter: "blur(0px)", duration: 0.55, ease: "power3.out" },
            Math.max(0, sStart - 0.12)
          );
        } else {
          tl.fromTo(
            inner,
            { autoAlpha: 0, filter: DATA.is_montage ? "brightness(1.16)" : "blur(4px)" },
            { autoAlpha: 1, filter: "blur(0px) brightness(1)", duration: transDur, ease: "power2.out" },
            Math.max(0, sStart - (DATA.is_montage ? 0.04 : 0.18))
          );
        }

        const isLastEver = (scIdx === DATA.scenes.length - 1 && shIdx === nShots - 1);
        if (!isLastEver) {
          tl.set(inner, { autoAlpha: 0 }, sEnd + (DATA.is_montage ? 0.12 : 0.45));
        }
      });

      const hasBulletCard = Boolean(sc.bullet_card && sc.bullet_card.length);
      if (hasBulletCard) {
        const visibleItems = sc.bullet_card
          .map((b) => String(b || "").trim().replace(/^\\s*(?:ข้อ(?:ที่)?\\s*)?(?:[0-9๐-๙]{1,2}\\s*[\\.\\)\\:\\-]|[•\\-\\*–—])\\s*/, "").trim())
          .filter(Boolean)
          .slice(0, 4);
        const card = document.createElement("div");
        card.className = "glass-card";
        const head = document.createElement("div");
        head.className = "gc-head";
        let rawHead = String(sc.caption_pop || "ข้อคิดฝากไว้ในคืนนี้").trim();
        if (visibleItems.length > 0) {
          const thaiDigits = "๐๑๒๓๔๕๖๗๘๙";
          rawHead = rawHead.replace(
            /(^|[^0-9๐-๙])([1-9]|[๑-๙])(\\s*(?:วิธี|ข้อคิด|ข้อห้าม|ข้อ|เคล็ดลับ|หลัก|อย่าง|ประการ|เรื่อง|ขั้น|สิ่ง|แนวทาง|ทาง|บทเรียน|เทคนิค))/,
            (_m, pre, d, suf) => {
              const isThai = thaiDigits.indexOf(d) >= 0;
              const rep = isThai ? String(visibleItems.length).replace(/\\d/g, (c) => thaiDigits[Number(c)]) : String(visibleItems.length);
              return pre + rep + suf;
            }
          );
        }
        head.textContent = rawHead;
        card.appendChild(head);

        const itemEls = [];
        visibleItems.forEach((btxt, bi) => {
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
          itemEls.push(row);
        });

        if (DATA.sutta_ref) {
          const refEl = document.createElement("div");
          refEl.className = "gc-ref";
          refEl.textContent = "อ้างอิง: " + DATA.sutta_ref;
          card.appendChild(refEl);
        }

        cardsLayer.appendChild(card);

        const isLastSceneCard = (scIdx === DATA.scenes.length - 1);
        // Guarantee #opening-title is cleared before any .glass-card enters (zero card overlap)
        tl.to("#opening-title", { autoAlpha: 0, duration: 0.20, ease: "power2.out" }, Math.max(0, scStart));
        tl.fromTo(card, { y: 22, scale: 0.96, autoAlpha: 0 }, { y: 0, scale: 1, autoAlpha: 1, duration: 0.48, ease: "power3.out" }, scStart + 0.15);
        itemEls.forEach((el, bi) => {
          const revealT = scStart + 0.35 + (bi / Math.max(1, itemEls.length)) * (scDur * 0.48);
          tl.fromTo(el, { x: -16, autoAlpha: 0 }, { x: 0, autoAlpha: 1, duration: 0.38, ease: "back.out(1.4)" }, revealT);
        });
        if (!isLastSceneCard) {
          tl.to(card, { y: -12, autoAlpha: 0, duration: 0.35, ease: "power2.in" }, Math.max(scStart + 0.8, scStart + scDur - 0.38));
        }
      }

      const hqLayer = document.getElementById("hero-quote-layer");
      // Suppress competing Scene 1 hero_quote while locked opening header is on screen AND never overlap .glass-card
      if (!hasBulletCard && sc.hero_quote && sc.hero_quote.trim() && hqLayer && scIdx > 0 && scStart >= 3.55) {
        const hqTxt = String(sc.hero_quote).trim();
        const hqPx = hqTxt.length <= 18 ? 32 : (hqTxt.length <= 32 ? 27 : 23);
        const hq = document.createElement("div");
        hq.className = "hq-box";
        const hqTextEl = document.createElement("div");
        hqTextEl.className = "hq-text";
        hqTextEl.style.fontSize = hqPx + "px";
        hqTextEl.textContent = hqTxt;
        hq.appendChild(hqTextEl);
        hq.insertAdjacentHTML("beforeend", '<svg class="hq-underline" viewBox="0 0 160 10"><path d="M4 6 Q 80 1, 156 6" fill="none" stroke="#f0c878" stroke-width="3.2" stroke-linecap="round" stroke-dasharray="160" stroke-dashoffset="160"/></svg>');
        hqLayer.appendChild(hq);
        const pathEl = hq.querySelector("path");
        const hqStart = scStart + Math.min(0.6, scDur * 0.15);
        const hqEnd = Math.max(hqStart + 1.4, scStart + scDur - 0.45);
        tl.fromTo(hq, { y: 26, scale: 0.94, autoAlpha: 0 }, { y: 0, scale: 1, autoAlpha: 1, duration: 0.55, ease: "power3.out" }, hqStart);
        if (pathEl) tl.to(pathEl, { strokeDashoffset: 0, duration: 0.65, ease: "power2.out" }, hqStart + 0.18);
        tl.to(hq, { y: -14, autoAlpha: 0, duration: 0.38, ease: "power2.in" }, hqEnd);
      }

      const spkName = sc.speaker_name || "";
      (sc.subtitles || []).forEach((sub) => {
        const block = document.createElement("div");
        block.className = "sub-block";
        if (spkName) {
          const spkEl = document.createElement("div");
          spkEl.className = "sub-speaker";
          spkEl.textContent = spkName;
          block.appendChild(spkEl);
        }
        const txtEl = document.createElement("div");
        txtEl.className = "sub-text";
        txtEl.textContent = sub.text;
        block.appendChild(txtEl);
        subLayer.appendChild(block);

        const st = scStart + sub.s;
        const et = scStart + sub.e;
        const sd = Math.max(0.25, et - st);
        const fadeIn = Math.min(0.22, sd * 0.25);
        const fadeOut = Math.min(0.18, sd * 0.22);

        tl.fromTo(block, { y: 0, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: Math.min(0.08, fadeIn), ease: "none" }, st);
        tl.to(block, { y: 0, autoAlpha: 0, duration: Math.min(0.08, fadeOut), ease: "none" }, Math.max(st + 0.08, et - Math.min(0.08, fadeOut)));
      });
    });

    // Smooth 0.55s end fade-out inside the 0.70s end-of-video tail hold (never cuts abruptly on final syllable)
    const endFadeDur = Math.min(0.55, Math.max(0.35, Number(DATA.tail_hold_sec || 0.7) * 0.78));
    const endFadeAt = Math.max(0, Number(DATA.total_dur || 1) - endFadeDur);
    tl.fromTo("#end-fade-curtain", { opacity: 0 }, { opacity: 1, duration: endFadeDur, ease: "power2.inOut" }, endFadeAt);
    tl.to({}, { duration: 0.01 }, DATA.total_dur);
    window.__timelines["ep_stage"] = tl;
    if (!window.__HYPERFRAMES__) {
      tl.play();
    }
  </script>
</body>
</html>
'''
    expect_chars = _is_walk_2d_mode(mode_key)
    char_map_json = _load_character_png_map_json(mode_key)
    if expect_chars and "NEN" in str(mode_key or "").upper():
        parsed_cmap = json.loads(char_map_json)
        for req_k in ("m06_nen_neutral", "m06_monk_neutral"):
            val = str(parsed_cmap.get(req_k) or "")
            if not val.startswith("data:image/png;base64,") or len(val) < 1000:
                raise RuntimeError(f"❌ [Mode 06 Anti-Blank Guard] Missing base64 PNG sprite for '{req_k}' in {M06_SPRITES_DIR}")

    return (
        tpl.replace("__TITLE__", title_safe)
        .replace("__TITLE_FONT_PX__", str(title_font_px))
        .replace("__FONT_FACES__", font_faces)
        .replace("__W__", str(HF_W))
        .replace("__H__", str(HF_H))
        .replace("__DUR__", f"{total_dur:.3f}")
        .replace("__EXPECT_CHARS__", "true" if expect_chars else "false")
        .replace("__PAYLOAD__", payload_json)
        .replace("__CHAR_PNG_MAP__", char_map_json)
    )


def _synthesize_and_verify_scene_voice(sc: dict, wav_path: Path, spoken_text: str, mode_code: str = "") -> None:
    """Synthesize scene voice via core engine, normalize via build_thai_tts_audio_filter, and validate via _analyze_wav_health."""
    import shared_media_core as _smc
    try:
        from audiobook_qc_agent import _analyze_wav_health as _check_wav_health
    except Exception as _imp_ex:
        print(f"⚠️ [HF TTS QC] โหลด _analyze_wav_health ไม่ได้: {str(_imp_ex)[:80]}", flush=True)
        _check_wav_health = None

    clean_txt = str(spoken_text or sc.get("text") or "").strip()
    af_norm = _smc.build_thai_tts_audio_filter(
        trim_silence=False,
        speed=1.0,
        pad_tail=0.20,
        highpass_hz=80,
        fade_in_sec=0.015,
        loudnorm=False,
        threshold_db=-46,
        lead_silence_sec=0.04,
        tail_silence_sec=0.14,
    )

    def _run_core_and_check(attempt: int) -> bool:
        core.synthesize_scene_voice(sc, wav_path)
        if not wav_path.exists() or wav_path.stat().st_size < 2500:
            print(f"⚠️ [HF TTS attempt {attempt}] ไม่พบไฟล์เสียงหรือเล็กเกินไป: {wav_path.name}", flush=True)
            return False
        tmp_norm = wav_path.with_name(f"{wav_path.stem}_afnorm.wav")
        try:
            _smc.postprocess_tts_to_wav(wav_path, tmp_norm, af_filter=af_norm)
            if tmp_norm.exists() and tmp_norm.stat().st_size >= 2500:
                tmp_norm.replace(wav_path)
        except Exception as _af_ex:
            print(f"⚠️ [HF TTS AF] postprocess ไม่ผ่าน ({wav_path.name}): {str(_af_ex)[:80]}", flush=True)
        finally:
            tmp_norm.unlink(missing_ok=True)
        if _check_wav_health is None or not clean_txt:
            return True
        ok_h, reason_h, dur_h = _check_wav_health(wav_path, clean_txt, qc_profile="THAI_DIALOGUE")
        if not ok_h:
            print(f"⚠️ [HF TTS QC attempt {attempt}] {wav_path.name} (mode={mode_code}): {reason_h} ({dur_h:.2f}s)", flush=True)
        return ok_h

    for _att in range(1, 3):
        if _run_core_and_check(_att):
            return

    # Fallback: Edge-TTS -> tail-safe Thai audio filter
    preset_key = core.resolve_scene_voice_preset(sc) if hasattr(core, "resolve_scene_voice_preset") else ""
    is_fem = any(k in str(preset_key or "").lower() for k in ("female", "aoede", "kore", "premwadee", "achara", "nen"))
    edge_voice = "th-TH-PremwadeeNeural" if is_fem else "th-TH-NiwatNeural"
    edge_raw = wav_path.with_name(f"{wav_path.stem}_edge_qc_fb.mp3")
    print(f"↪️ [HF TTS QC Fallback] สลับใช้ Edge-TTS ({edge_voice}) สำหรับ {wav_path.name}", flush=True)
    try:
        _smc.synthesize_edge_tts_safe(
            clean_txt or "ธรรมใกล้ใจ",
            edge_raw,
            voice=edge_voice,
            rate="+0%",
            pitch="+0Hz",
            timeout=45,
            fallback_gtts=False,
        )
        if edge_raw.exists() and edge_raw.stat().st_size > 1200:
            af_e = _smc.build_thai_tts_audio_filter(trim_silence=False, speed=1.0, pad_tail=0.25)
            _smc.postprocess_tts_to_wav(edge_raw, wav_path, af_filter=af_e)
            if _check_wav_health is not None and clean_txt and wav_path.exists():
                ok_e, reason_e, dur_e = _check_wav_health(wav_path, clean_txt, qc_profile="THAI_DIALOGUE")
                if not ok_e:
                    print(f"⚠️ [HF TTS Edge QC WARNING] {wav_path.name}: {reason_e} ({dur_e:.2f}s)", flush=True)
    except Exception as _fb_ex:
        print(f"⚠️ [HF TTS Edge Fallback Error] {wav_path.name}: {str(_fb_ex)[:90]}", flush=True)
    finally:
        edge_raw.unlink(missing_ok=True)


def main():
    try:
        from channel_profile_loader import active_profile, apply_profile_to_topic
        _prof = active_profile()
    except Exception:
        _prof = {}
    if _prof:  # CHANNEL_PROFILE set: inject cast/topic guidance (unset -> unchanged)
        _cp0 = str(os.environ.get("CUSTOM_PROMPT", "") or "").strip()
        if not str(os.environ.get("EP_QUERY", "") or "").strip():
            os.environ["CUSTOM_PROMPT"] = apply_profile_to_topic(_prof, _cp0)
        print(f"📺 [CHANNEL_PROFILE] {os.environ.get('CHANNEL_PROFILE')} | {_prof.get('label', '')}", flush=True)
    project_dir = Path("_hf_project")
    assets_dir = project_dir / "assets"
    fonts_out = assets_dir / "fonts"
    work_dir = Path("_hf_work")
    for d in (project_dir, assets_dir, fonts_out, work_dir):
        d.mkdir(parents=True, exist_ok=True)

    has_local_fonts = False
    for fn in ("Kanit-Regular.ttf", "Kanit-Medium.ttf", "Kanit-Bold.ttf"):
        src_f = Path("_fonts") / fn
        if src_f.exists() and src_f.stat().st_size > 20000:
            shutil.copyfile(src_f, fonts_out / fn)
            has_local_fonts = True
    if not has_local_fonts:
        found_sys_thai = []
        for cand in (
            Path("/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf"),
            Path("/usr/share/fonts/truetype/tlwg/Garuda.ttf"),
            Path("/usr/share/fonts/truetype/tlwg/Loma.ttf"),
        ):
            if cand.is_file():
                found_sys_thai.append(cand.name)
        print(
            f"⚠️ [HyperFrames Font] ไม่พบ _fonts/Kanit-*.ttf -> ใช้ฟอนต์ระบบสำรอง "
            f"({', '.join(found_sys_thai) if found_sys_thai else 'Noto Sans Thai / Garuda / Loma'})",
            flush=True,
        )

    print(f"🔑 [HyperFrames V6.0] Cloudflare Pool: {len(core.CF_POOL)} บัญชี | Fallback: {'NVIDIA_NIM+' if os.environ.get('NVIDIA_API_KEY') else ''}VisualBank", flush=True)

    sm_key = core._parse_story_mode_key(core.STORY_MODE)
    gas_data = None
    src_upper = str(core.SCRIPT_SOURCE or "RANDOM").upper()
    is_code_or_kw = (core.EP_QUERY.upper() in ("", "LATEST", "LAST", "NEXT", "AUTO")) or bool(re.match(r"^[A-Za-z0-9_-]{2,28}$", core.EP_QUERY))

    if core.EP_QUERY and not is_code_or_kw:
        print(f"✍️ ใช้ไอเดียที่พิมพ์เอง: {core.EP_QUERY}", flush=True)
        script = core.resolve_script_by_source({}, direct_idea=core.EP_QUERY)
    elif ("RANDOM" in src_upper) and ("JSON" not in src_upper):
        script = core.resolve_script_by_source({})
    elif str(os.environ.get("CUSTOM_PROMPT", "") or "").strip() and not core.EP_QUERY:
        _cp_in = str(os.environ.get("CUSTOM_PROMPT", "")).strip()
        print(f"✍️ ใช้พร้อมท์จากกล่อง Custom Prompt: {_cp_in[:60]}...", flush=True)
        script = core.resolve_script_by_source({}, direct_idea=_cp_in)
    elif is_code_or_kw and core.DHARMA_GAS_URL:
        try:
            gas_data = core.fetch_idea_from_gas(core.EP_QUERY)
            script = core.resolve_script_by_source(gas_data)
        except Exception as _ge:
            _cp_fb = str(os.environ.get("CUSTOM_PROMPT", "") or "").strip()
            if _cp_fb:
                print(f"⚠️ ดึงชีตไม่เจอ ({_ge}) -> สลับใช้ Custom Prompt แทนทันที!", flush=True)
                script = core.resolve_script_by_source({}, direct_idea=_cp_fb)
            else:
                raise
    else:
        script = core.resolve_script_by_source({})

    resolved_mode = str(script.get("story_mode") or sm_key)
    print(f"🎬 HyperFrames Cinema V6.2 | {script.get('title', 'ธรรมใกล้ใจ')} | Mode={resolved_mode}", flush=True)
    _gatekeep_cast_before_render(script, script.get("story_mode") or script.get("mode") or os.environ.get("STORY_MODE", ""))
    _exec_stage = str(os.environ.get('EXECUTION_STAGE', 'FULL_VIDEO')).strip().upper()
    if _exec_stage == 'SCRIPT_ONLY_REVIEW':
        _v7_sync_drive_and_sheet(script, str(script.get('story_mode') or os.environ.get('STORY_MODE', '')), [], status_label='รอผู้รู้รีเช็ก')
        _stale_meta = project_dir / "meta.json"
        if _stale_meta.exists():
            _stale_meta.unlink(missing_ok=True)
        print('📝 [SCRIPT_ONLY_REVIEW] บันทึกบทพูด + หลักธรรม + JSON ลงชีตครบ 13 คอลัมน์แล้ว (หยุดก่อนเรนเดอร์ตามสั่ง)', flush=True)
        return

    import visual_bank as _vb_hf

    _hf_mode_code = str(os.environ.get("MODE_CODE") or ("06" if "NEN" in str(resolved_mode or "").upper() else "10")).strip()
    _vb_hf.preflight_image_quota_check(
        mode=_hf_mode_code,
        aspect_ratio="9:16",
        current_ep=1,
        raise_on_block=True,
    )

    scene_wavs = []
    scene_durs = []
    scene_meta_raw = []
    raw_scene_sfx: list = []
    used_temple_bgs: set = set()
    is_m06_walk = "NEN" in str(resolved_mode or "").upper() or _hf_mode_code == "06"
    if is_m06_walk and hasattr(core, "enforce_mode06_monk_speech"):
        script = core.enforce_mode06_monk_speech(script, resolved_mode)

    for idx, sc in enumerate(script.get("scenes") or []):
        sid = int(sc.get("id") or (idx + 1))
        sc["id"] = sid
        # Strip inline [sfx=...] triggers before TTS & subtitles
        try:
            import audio_mastering as _am_sfx

            clean_t, inline_ev = _am_sfx.extract_inline_sfx_tags(str(sc.get("text") or ""))
            sc["text"] = clean_t
            raw_scene_sfx.append((idx, str(sc.get("sfx") or "").strip().lower(), inline_ev))
        except Exception:
            raw_scene_sfx.append((idx, str(sc.get("sfx") or "").strip().lower(), []))

        sc["bg_prompt"] = (
            sc.get("bg_prompt")
            or sc.get("video_prompt")
            or sc.get("image_prompt")
            or "serene empty Thai Buddhist temple courtyard in warm morning golden light, completely uninhabited, no people, no monks, no text, no watermark, no letters, vertical 9:16"
        )
        wav_path = work_dir / f"voice_{sid:02d}.wav"
        _synthesize_and_verify_scene_voice(sc, wav_path, str(sc.get("text") or ""), mode_code=_hf_mode_code)
        dur, _, sub_timeline = core.analyze_audio_and_subtitles(wav_path, str(sc.get("text") or ""))
        scene_wavs.append(wav_path)
        scene_durs.append(dur)

        shot_prompts = [str(sp).strip() for sp in (sc.get("shots") or []) if str(sp).strip()] or [sc["bg_prompt"]]
        rel_shots = []
        for shot_i, sp in enumerate(shot_prompts):
            shot_name = f"bg_{sid:02d}_s{shot_i+1:02d}.png"
            shot_path = assets_dir / shot_name
            got_temple_bg = False
            if is_m06_walk:
                # Prefer people-free temple backgrounds from AFS_Visual_Bank/02_backgrounds (e.g. bg_temple_morning.jpg)
                # so Mode 06 characters never overlap painted people in AI backgrounds.
                got_temple_bg = (
                    _resolve_mode06_people_free_temple_bg(
                        sp, shot_path, used_names=used_temple_bgs, shot_index=idx * 2 + shot_i
                    )
                    is not None
                )
            if not got_temple_bg:
                clean_sp = sp
                if is_m06_walk:
                    clean_sp = (
                        f"2D Thai storybook anime empty temple scenery, {sp}, "
                        "completely uninhabited courtyard, no people, no monks, no figures, no text, no watermark, no letters, vertical 9:16"
                    )
                print(f"🎞️ [ซีน {sid} | ช็อต {shot_i+1}/{len(shot_prompts)}] เจนภาพต่อเนื่อง...", flush=True)
                core.generate_hybrid_scene_image(clean_sp, shot_path, seed=100 + sid * 13 + shot_i, mood=sc.get("mood", "calm"))
            rel_shots.append(f"./assets/{shot_name}")

        spk_key = str(sc.get("speaker") or "narrator").lower()
        spk_name = ""
        if spk_key in ("friend", "ton", "nen", "dharma", "monk", "m06_nen", "m06_monk"):
            meta_k = "nen" if "nen" in spk_key else ("dharma" if spk_key in ("monk", "m06_monk") else spk_key)
            spk_meta = core.CHAR_META.get(meta_k, core.CHAR_META["narrator"])
            raw_spk_name = core.sanitize_display_text(sc.get("speaker_name") or spk_meta["label"])[:14]
            spk_name = normalize_mode06_speaker_label(spk_key, raw_spk_name, mode_key=resolved_mode)

        bullet_clean = [
            strip_bullet_leading_number(core.sanitize_display_text(b))
            for b in (sc.get("bullet_card") or [])
            if strip_bullet_leading_number(core.sanitize_display_text(b))
        ][:4]
        caption_clean = sync_bullet_card_heading_count(
            core.sanitize_display_text(sc.get("caption_pop") or ""),
            bullet_clean,
        )
        scene_meta_raw.append(
            {
                "id": sid,
                "dur": round(dur, 3),
                "mood": str(sc.get("mood") or "calm").lower(),
                "speaker": spk_key,
                "speaker_name": spk_name,
                "hero_quote": "" if bullet_clean else core.sanitize_display_text(sc.get("hero_quote") or ""),
                "caption_pop": caption_clean,
                "bullet_card": bullet_clean,
                "shots": rel_shots,
                "subtitles": [{"s": round(s, 3), "e": round(e, 3), "text": txt} for (s, e, txt) in sub_timeline if txt.strip()],
            }
        )

    # Pre-compute scene starts to schedule intro temple_bell & inline [sfx=...] stingers cleanly
    est_starts = []
    _c = 0.0
    for _i, _d in enumerate(scene_durs):
        est_starts.append(_c)
        _c += max(0.8, _d - (0.22 if _i < len(scene_durs) - 1 else 0.0))
    sfx_timeline: list = [(0.08, "temple_bell")] if is_m06_walk else []
    for sc_i, shot_sfx, inline_evs in raw_scene_sfx:
        if sc_i >= len(est_starts):
            continue
        st0 = est_starts[sc_i]
        d0 = scene_durs[sc_i]
        if shot_sfx and shot_sfx != "none":
            sfx_timeline.append((st0 + 0.08, shot_sfx))
        for ev in inline_evs:
            cue = str(ev.get("sfx") or "").strip().lower()
            if cue and cue != "none":
                sfx_timeline.append((st0 + d0 * float(ev.get("position_ratio", 0.0)), cue))

    master_wav = project_dir / "master_audio.wav"
    starts, total_dur = build_jcut_master_audio(
        scene_wavs, scene_durs, resolved_mode, master_wav, work_dir, overlap=0.22, sfx_events=sfx_timeline
    )
    for sc_m, st in zip(scene_meta_raw, starts):
        sc_m["start"] = round(st, 3)

    scene_meta_raw = clamp_global_subtitles(scene_meta_raw)
    html_code = build_hyperframes_html(script, scene_meta_raw, total_dur, resolved_mode, has_local_fonts)
    if "__CHAR_PNG_MAP__" in html_code:
        html_code = html_code.replace("__CHAR_PNG_MAP__", _load_character_png_map_json(resolved_mode))
    (project_dir / "index.html").write_text(html_code, encoding="utf-8")

    safe_code = re.sub(r"[^a-zA-Z0-9_-]", "", str(script.get("episode_code") or "hf")).lower() or "hf"
    final_mp4 = f"dharma_hf_{safe_code}.mp4"
    disc = f"\n⚠️ {script['disclaimer']}" if script.get("disclaimer") else ""
    ref_line = f"\n📖 อ้างอิง: {script['sutta_ref']}" if script.get("sutta_ref") else ""
    caption = (
        f"🎬 [{script.get('episode_code', '')}] {script.get('title', 'ธรรมใกล้ใจ')}\n"
        f"✨ Engine: HyperFrames + GSAP Cinema ({resolved_mode}){ref_line}{disc}\n\n"
        f"{script.get('hashtags', '#ธรรมใกล้ใจ #หนังสั้น')}"
    )

    _ep_imgs = sorted(assets_dir.glob("bg_*.png"))[:35]
    meta = {
        "episode_code": script.get("episode_code", ""),
        "mode_code": _hf_mode_code,
        "aspect_ratio": "9:16",
        "title": script.get("title", ""),
        "dharma_principle": script.get("dharma_principle", ""),
        "sutta_ref": script.get("sutta_ref", ""),
        "hashtags": script.get("hashtags", "#ธรรมใกล้ใจ #ข้อคิดชีวิต"),
        "story_mode": resolved_mode,
        "expect_characters": _is_walk_2d_mode(resolved_mode),
        "total_duration": round(total_dur, 3),
        "fps": HF_FPS,
        "width": HF_W,
        "height": HF_H,
        "audio_wav": str(master_wav),
        "final_mp4": final_mp4,
        "scene_images": [str(p.resolve()) for p in _ep_imgs if p.is_file()],
        "caption": caption,
    }
    (project_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    if gas_data:
        core.mark_done_in_gas(gas_data, script)

    core.write_gh_env_multiline("DHARMA_MP4", final_mp4)
    core.write_gh_env_multiline("DHARMA_CAPTION", caption)
    print(f"✅ [HyperFrames Project Ready] _hf_project/index.html ({total_dur:.1f}s | {len(scene_meta_raw)} ซีน) -> {final_mp4}", flush=True)
    import time as _v7_time
    _now_ts = _v7_time.time()
    _v7_sync_drive_and_sheet(script, str(script.get("story_mode") or os.environ.get("STORY_MODE", "")), _ep_imgs, status_label="ผลิตแล้ว")





# === [V9.2 STEP_B_DHARMA_FX START] ===
def _v92_attach_dharma_motion_fx():
    import json as _json, os as _os, sys as _sys
    from pathlib import Path as _Path
    try:
        if _os.environ.get("EXECUTION_STAGE", "").strip().upper() == "SCRIPT_ONLY_REVIEW":
            return
        _sc = _Path(__file__).resolve().parent
        if str(_sc) not in _sys.path:
            _sys.path.insert(0, str(_sc))
        from beat_analyzer import pick_and_lock_episode_bgm as _lock_bgm
        _root = _sc.parent
        _hf_idx = _root / "_hf_project" / "index.html"
        if not _hf_idx.exists():
            _cands = sorted(
                [p for p in _root.rglob("index.html") if "vendor" not in str(p) and ("_hf_project" in str(p) or "dharma" in str(p).lower())],
                key=lambda p: p.stat().st_mtime, reverse=True,
            )
            if not _cands:
                return
            _hf_idx = _cands[0]
        _is_comic = _os.environ.get("COMIC_ACTION_FX", "false").strip().lower() in ("true", "1", "yes", "on")
        _lock_bgm(_hf_idx.parent, category="dharma", html_path=_hf_idx, fx_mode=("comic" if _is_comic else "dharma"))
    except Exception as _de:
        print(f"⚠️ [V9.2-H Dharma FX] skip: {str(_de)[:90]}", flush=True)
# === [V9.2 STEP_B_DHARMA_FX END] ===

if __name__ == "__main__":
    main()
    if os.environ.get("EXECUTION_STAGE", "").strip().upper() != "SCRIPT_ONLY_REVIEW":
        _v92_attach_dharma_motion_fx()
