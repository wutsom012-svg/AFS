#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hybrid Visual Bank, NVIDIA NIM fallback, and Pre-Flight Quota Circuit Breaker.

Policy:
  - Never commit image binaries into GitHub; Drive stores `AFS_Visual_Bank/<mode>/`
    and the repo stores only lightweight metadata in `config/visual_bank_index.json`.
  - Normal ratio: 60-70% fresh generated images (forced fresh for opening shot,
    important/hero shots, and cover/climax) + 30-40% bank images.
  - Strict deduplication: no repeat within the same episode, 5-episode cooldown,
    and Ken Burns direction alternation.
  - Strict fallback chain (Zero Placeholder / Zero HF / Zero Paid):
    CF_ACCOUNTS pool -> optional NVIDIA_API_KEY (FLUX.1-schnell) -> Visual Bank.
  - Pre-Flight Quota Circuit Breaker: aborts within < 10s with `WAITING_CF_RESET`
    and notifies Telegram when CF pool is exhausted, NVIDIA_API_KEY is absent,
    and Visual Bank has no eligible images for the mode.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import requests

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

INDEX_PATH = REPO_ROOT / "config" / "visual_bank_index.json"
CACHE_DIR = REPO_ROOT / "_visual_bank_cache"
DRIVE_ROOT_FOLDER = "AFS_Visual_Bank"

FRESH_RATIO_MIN = 0.60
FRESH_RATIO_MAX = 0.70
DEFAULT_FRESH_RATIO = 0.65
COOLDOWN_EPISODES = 5
MIN_QC_SCORE_TO_SAVE = 8.0
PHASH_DUP_MAX_DIST = 4

# YouTube Monetization Protection:
# Full-screen narrative / Ken-Burns modes MUST generate 100% fresh scenes every episode
# (zero background reuse across videos). Visual Bank reuse is strictly restricted to:
# 1) Per-mode transparent PNG character sprites (m06_*, m07_*, m12_*), and
# 2) Recurring stage locations for 2.5D character drama modes (06, 07, 12).
FULL_SCREEN_NARRATIVE_MODES: frozenset[str] = frozenset({"02", "03", "05", "09", "10", "11"})
STAGE_REUSE_MODES: frozenset[str] = frozenset({"06", "07", "12"})

KEN_BURNS_DIRECTIONS: Tuple[str, ...] = ("zoom_in", "zoom_out", "pan_left", "pan_right")
_KB_OPPOSITES: Dict[str, str] = {
    "zoom_in": "zoom_out",
    "zoom_out": "zoom_in",
    "pan_left": "pan_right",
    "pan_right": "pan_left",
}

STATUS_READY = "READY"
STATUS_WAITING_CF_RESET = "WAITING_CF_RESET"

NVIDIA_NIM_FLUX_URL = "https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux.1-schnell"

_STOP_TAGS = frozenset({
    "the", "and", "with", "from", "into", "over", "under", "soft", "very", "clean",
    "style", "image", "scene", "shot", "no", "text", "watermark", "letters", "logo",
    "wide", "vertical", "horizontal", "portrait", "landscape", "frame", "framing",
    "lighting", "light", "composition", "background", "color", "colors", "palette",
    "ratio", "quality", "film", "still", "art", "illustration", "16", "9",
})


class PreFlightCircuitBreakerError(RuntimeError):
    """Raised when no real image source (CF / NVIDIA NIM / Visual Bank) is available."""

    def __init__(self, message: str, report: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.status = STATUS_WAITING_CF_RESET
        self.report = dict(report or {})


def normalize_bank_mode(mode: str) -> str:
    """Normalize a mode code or alias to canonical 2-digit code when applicable."""
    raw = str(mode or "").strip()
    if not raw:
        return "generic"
    if raw.isdigit() and len(raw) <= 2:
        return raw.zfill(2)
    up = raw.upper()
    aliases = {
        "AUDIOBOOK": "01",
        "BOOK_FILE": "01",
        "DUAL_MOM_SON": "01",
        "TRIPITAKA": "02",
        "TRIPITAKA_SERIES": "02",
        "SUTTACENTRAL": "02",
        "SUTTACENTRAL_VERBATIM": "02",
        "HISTORY": "03",
        "HISTORY_LONGFORM": "03",
        "PROMPT_HISTORY": "03",
        "PSYCH_COMEDY": "05",
        "PSYCH_COMEDY_2D": "05",
        "TON_FREESTYLE_TALK": "05",
        "DHARMA_FRIENDS_2D": "06",
        "WALK_TON_FRIEND": "06",
        "WALK_NEN_DHARMA": "06",
        "SHADIAN": "07",
        "SHADIAN_2D": "07",
        "SHADIAN_ASSET_DIRECTOR": "07",
        "ARCADE_ASMR": "08",
        "PHYSICS_ASMR": "08",
        "ANIME": "09",
        "AUTO_ANIME": "09",
        "DHARMA_60S_PURE": "10",
        "DHARMA_STUDIO": "10",
        "THAI_MV_2D": "11",
        "THAI_MV_SHORTS": "11",
        "MV11": "11",
        "MODE12": "12",
        "CUTOUT_LONGFORM_DRAMA": "12",
        "AUTO_COMPILATION": "92",
    }
    return aliases.get(up, up.lower())


def is_full_screen_narrative_mode(mode: str) -> bool:
    """Return True for full-screen narrative/Ken-Burns modes (02, 03, 05, 09, 10, 11) requiring 100% fresh scenes."""
    return normalize_bank_mode(mode) in FULL_SCREEN_NARRATIVE_MODES


def allows_visual_bank_scene_reuse(mode: str) -> bool:
    """Return True ONLY for 2.5D character drama stage modes (06, 07, 12)."""
    return normalize_bank_mode(mode) in STAGE_REUSE_MODES


def load_index(index_path: Union[str, Path] = INDEX_PATH) -> Dict[str, Any]:
    """Load `config/visual_bank_index.json`, returning a valid empty index if missing."""
    ip = Path(index_path)
    default_data: Dict[str, Any] = {
        "version": 1,
        "drive_root_folder": DRIVE_ROOT_FOLDER,
        "updated_at": "",
        "items": [],
    }
    if not ip.is_file():
        return default_data
    try:
        data = json.loads(ip.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default_data
        if not isinstance(data.get("items"), list):
            data["items"] = []
        data.setdefault("version", 1)
        data.setdefault("drive_root_folder", DRIVE_ROOT_FOLDER)
        data.setdefault("updated_at", "")
        return data
    except Exception:
        return default_data


def save_index(data: Dict[str, Any], index_path: Union[str, Path] = INDEX_PATH) -> Path:
    """Atomically write lightweight metadata index JSON (rejecting embedded binary/base64 payloads)."""
    ip = Path(index_path)
    ip.parent.mkdir(parents=True, exist_ok=True)
    clean_items: List[Dict[str, Any]] = []
    forbidden_keys = {"base64", "image_bytes", "data_uri", "raw_bytes"}
    for it in data.get("items") or []:
        if not isinstance(it, dict):
            continue
        cleaned = {k: v for k, v in it.items() if k not in forbidden_keys}
        clean_items.append(cleaned)
    out_obj = {
        "version": int(data.get("version") or 1),
        "drive_root_folder": str(data.get("drive_root_folder") or DRIVE_ROOT_FOLDER),
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": clean_items,
    }
    tmp_p = ip.with_name(f"{ip.name}.tmp")
    tmp_p.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp_p), str(ip))
    return ip


def extract_scene_tags(prompt_or_text: str, max_tags: int = 8) -> List[str]:
    """Extract compact normalized scene keywords from an English prompt or short caption."""
    tokens = re.findall(r"[a-zA-Z0-9\u0E00-\u0E7F]{3,}", str(prompt_or_text or "").lower())
    tags: List[str] = []
    seen: Set[str] = set()
    for tok in tokens:
        if tok in _STOP_TAGS or tok.isdigit() or tok in seen:
            continue
        seen.add(tok)
        tags.append(tok)
        if len(tags) >= int(max_tags):
            break
    return tags


def next_ken_burns_direction(
    prev_dir: str = "",
    last_item_dir: str = "",
    shot_idx: int = 0,
) -> str:
    """Alternate Ken Burns direction, flipping opposite of `last_item_dir` and avoiding `prev_dir`."""
    candidates: List[str] = []
    if last_item_dir in _KB_OPPOSITES:
        candidates.append(_KB_OPPOSITES[last_item_dir])
    base = KEN_BURNS_DIRECTIONS[abs(int(shot_idx)) % len(KEN_BURNS_DIRECTIONS)]
    candidates.append(base)
    candidates.extend(KEN_BURNS_DIRECTIONS)
    for cand in candidates:
        if cand != prev_dir and cand != last_item_dir:
            return cand
    for cand in candidates:
        if cand != last_item_dir:
            return cand
    return base


def is_item_eligible(
    item: Dict[str, Any],
    *,
    mode: str,
    aspect_ratio: str,
    current_ep: int,
    used_file_ids: Optional[Set[str]] = None,
    cooldown_episodes: int = COOLDOWN_EPISODES,
) -> bool:
    """Return True iff bank item matches mode & aspect ratio, passes QC >= 8, isn't duplicated, and clears 5-ep cooldown."""
    if not isinstance(item, dict):
        return False
    fid = str(item.get("file_id") or "").strip()
    if not fid:
        return False
    if used_file_ids and fid in used_file_ids:
        return False
    if normalize_bank_mode(str(item.get("mode") or "")) != normalize_bank_mode(mode):
        return False
    item_ar = str(item.get("aspect_ratio") or "").strip()
    if aspect_ratio and item_ar and item_ar != str(aspect_ratio).strip():
        return False
    try:
        qc_sc = float(item.get("qc_score") or 0.0)
    except (TypeError, ValueError):
        return False
    if qc_sc < MIN_QC_SCORE_TO_SAVE:
        return False
    raw_last = item.get("last_used_ep")
    if raw_last not in (None, "", 0, "0"):
        try:
            last_ep = int(raw_last)
            if last_ep > 0 and (int(current_ep) - last_ep) <= int(cooldown_episodes):
                return False
        except (TypeError, ValueError):
            pass
    return True


def count_eligible_assets(
    mode: str,
    aspect_ratio: str,
    current_ep: int = 1,
    *,
    index_data: Optional[Dict[str, Any]] = None,
    index_path: Union[str, Path] = INDEX_PATH,
    used_file_ids: Optional[Set[str]] = None,
) -> int:
    data = index_data if index_data is not None else load_index(index_path)
    return sum(
        1
        for it in (data.get("items") or [])
        if is_item_eligible(
            it,
            mode=mode,
            aspect_ratio=aspect_ratio,
            current_ep=current_ep,
            used_file_ids=used_file_ids,
        )
    )


def select_bank_asset(
    mode: str,
    aspect_ratio: str,
    scene_tags: Sequence[str],
    current_ep: int,
    *,
    used_file_ids: Set[str],
    index_data: Dict[str, Any],
    prev_kb_dir: str = "",
    shot_idx: int = 0,
    cooldown_episodes: int = COOLDOWN_EPISODES,
) -> Optional[Tuple[Dict[str, Any], str]]:
    """Select the best eligible Visual Bank asset for a shot and reserve its `file_id`."""
    q_tags = {str(t).strip().lower() for t in (scene_tags or ()) if str(t).strip()}
    ranked: List[Tuple[Tuple[int, float, int], Dict[str, Any]]] = []
    for it in index_data.get("items") or []:
        if not is_item_eligible(
            it,
            mode=mode,
            aspect_ratio=aspect_ratio,
            current_ep=current_ep,
            used_file_ids=used_file_ids,
            cooldown_episodes=cooldown_episodes,
        ):
            continue
        it_tags = {str(t).strip().lower() for t in (it.get("scene_tags") or ()) if str(t).strip()}
        overlap = len(q_tags & it_tags) if q_tags else 0
        qc_sc = float(it.get("qc_score") or 0.0)
        try:
            last_ep = int(it.get("last_used_ep") or 0)
        except (TypeError, ValueError):
            last_ep = 0
        # Higher tag overlap, higher QC score, older last_used_ep
        ranked.append(((overlap, qc_sc, -last_ep), it))

    if not ranked:
        return None
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    chosen = ranked[0][1]
    used_file_ids.add(str(chosen["file_id"]))
    kb_dir = next_ken_burns_direction(
        prev_dir=prev_kb_dir,
        last_item_dir=str(chosen.get("ken_burns_dir") or ""),
        shot_idx=shot_idx,
    )
    return chosen, kb_dir


def mark_bank_asset_used(
    file_id: str,
    current_ep: int,
    ken_burns_dir: str,
    *,
    index_path: Union[str, Path] = INDEX_PATH,
) -> bool:
    """Persist `last_used_ep` and `ken_burns_dir` for a reused Visual Bank asset."""
    data = load_index(index_path)
    updated = False
    for it in data.get("items") or []:
        if str(it.get("file_id") or "") == str(file_id):
            it["last_used_ep"] = int(current_ep)
            it["ken_burns_dir"] = str(ken_burns_dir)
            updated = True
            break
    if updated:
        save_index(data, index_path)
    return updated


def plan_episode_shot_sources(
    total_shots: int,
    mode: str,
    current_ep: int,
    aspect_ratio: str,
    scene_prompts: Sequence[str],
    *,
    important_indices: Optional[Sequence[int]] = None,
    fresh_ratio: float = DEFAULT_FRESH_RATIO,
    index_path: Union[str, Path] = INDEX_PATH,
) -> List[Dict[str, Any]]:
    """
    Plan shot sources with YouTube Monetization Protection:
    - Full-screen narrative / Ken-Burns modes (`02, 03, 05, 09, 10, 11`): ALWAYS 100% fresh scenes
      (zero background reuse across episodes to prevent YouTube Reused Content flags).
    - 2.5D character stage modes (`06, 07, 12`): allows stage reuse with 5-episode cooldown &
      Ken Burns direction alternation.
    """
    n = max(0, int(total_shots))
    if n == 0:
        return []

    if is_full_screen_narrative_mode(mode):
        prev_kb = ""
        fresh_plan: List[Dict[str, Any]] = []
        for i in range(n):
            prompt_txt = str(scene_prompts[i]) if i < len(scene_prompts) else ""
            tags = extract_scene_tags(prompt_txt)
            kb_dir = next_ken_burns_direction(prev_dir=prev_kb, last_item_dir="", shot_idx=i)
            prev_kb = kb_dir
            fresh_plan.append({
                "shot_index": i,
                "source": "fresh",
                "forced_fresh": True,
                "bank_item": None,
                "scene_tags": tags,
                "ken_burns_dir": kb_dir,
            })
        return fresh_plan

    ratio = max(FRESH_RATIO_MIN, min(FRESH_RATIO_MAX, float(fresh_ratio)))
    min_fresh = max(1, int(round(n * ratio)))
    target_bank = max(0, n - min_fresh)

    forced: Set[int] = {0}
    if n >= 4:
        forced.add(n - 1)
    for idx in important_indices or ():
        if 0 <= int(idx) < n:
            forced.add(int(idx))

    index_data = load_index(index_path)
    used_fids: Set[str] = set()
    plan: List[Optional[Dict[str, Any]]] = [None] * n

    # Pick bank candidates from non-forced interior slots (evenly spaced) up to target_bank
    flex_slots = [i for i in range(n) if i not in forced]
    if target_bank > 0 and flex_slots:
        bank_candidates: List[int] = []
        if len(flex_slots) <= target_bank:
            bank_candidates = list(flex_slots)
        else:
            step = len(flex_slots) / float(target_bank)
            seen_pos: Set[int] = set()
            for k in range(target_bank):
                pos = flex_slots[min(len(flex_slots) - 1, int(round(k * step)))]
                if pos not in seen_pos:
                    bank_candidates.append(pos)
                    seen_pos.add(pos)
            for pos in flex_slots:
                if len(bank_candidates) >= target_bank:
                    break
                if pos not in seen_pos:
                    bank_candidates.append(pos)
                    seen_pos.add(pos)
    else:
        bank_candidates = []

    bank_set = set(bank_candidates)
    prev_kb = ""
    out_plan: List[Dict[str, Any]] = []
    for i in range(n):
        prompt_txt = str(scene_prompts[i]) if i < len(scene_prompts) else ""
        tags = extract_scene_tags(prompt_txt)
        if i in bank_set and i not in forced:
            picked = select_bank_asset(
                mode=mode,
                aspect_ratio=aspect_ratio,
                scene_tags=tags,
                current_ep=current_ep,
                used_file_ids=used_fids,
                index_data=index_data,
                prev_kb_dir=prev_kb,
                shot_idx=i,
            )
            if picked is not None:
                item, kb_dir = picked
                prev_kb = kb_dir
                out_plan.append({
                    "shot_index": i,
                    "source": "bank",
                    "forced_fresh": False,
                    "bank_item": item,
                    "scene_tags": tags,
                    "ken_burns_dir": kb_dir,
                })
                continue

        kb_dir = next_ken_burns_direction(prev_dir=prev_kb, last_item_dir="", shot_idx=i)
        prev_kb = kb_dir
        out_plan.append({
            "shot_index": i,
            "source": "fresh",
            "forced_fresh": i in forced,
            "bank_item": None,
            "scene_tags": tags,
            "ken_burns_dir": kb_dir,
        })
    return out_plan


def save_image_on_pass(
    image_path: Union[str, Path],
    mode: str,
    aspect_ratio: str,
    qc_score: float,
    scene_tags: Sequence[str],
    *,
    episode_no: int = 1,
    episode_id: str = "",
    ken_burns_dir: str = "zoom_in",
    existing_images: Optional[Sequence[Union[str, Path]]] = None,
    index_path: Union[str, Path] = INDEX_PATH,
    upload_fn: Any = None,
) -> Dict[str, Any]:
    """Save a QC-passed (>= 8/10, non-flat, non-duplicate) image to Drive `AFS_Visual_Bank/<mode>/` and update index."""
    import qc_gate

    img_p = Path(image_path)
    norm_mode = normalize_bank_mode(mode)
    if not img_p.is_file():
        return {"saved": False, "reason": "missing_file"}
    if float(qc_score) < MIN_QC_SCORE_TO_SAVE:
        return {"saved": False, "reason": f"qc_score_below_threshold:{float(qc_score):.1f}"}

    is_bad, stats = qc_gate.is_flat_or_gradient_image(img_p)
    if is_bad:
        return {"saved": False, "reason": f"rejected_{stats.get('reason', 'flat_or_gradient')}", "stats": stats}

    phash = qc_gate.compute_image_phash(img_p)
    if not phash:
        return {"saved": False, "reason": "phash_failed"}

    # Check duplicate against existing images passed by caller
    for ex_p in existing_images or ():
        ex_hash = qc_gate.compute_image_phash(ex_p)
        if ex_hash and qc_gate.phash_hamming_distance(phash, ex_hash) <= PHASH_DUP_MAX_DIST:
            return {"saved": False, "reason": "duplicate_in_batch"}

    index_data = load_index(index_path)
    for it in index_data.get("items") or []:
        if normalize_bank_mode(str(it.get("mode") or "")) != norm_mode:
            continue
        old_hash = str(it.get("phash") or "").strip()
        if old_hash and qc_gate.phash_hamming_distance(phash, old_hash) <= PHASH_DUP_MAX_DIST:
            return {"saved": False, "reason": "duplicate_in_index", "existing_file_id": it.get("file_id", "")}

    slug_ep = re.sub(r"[^A-Za-z0-9_-]+", "_", str(episode_id or f"ep{episode_no}")).strip("_") or f"ep{episode_no}"
    filename = f"{norm_mode}_{slug_ep}_{phash[:10]}{img_p.suffix.lower() or '.jpg'}"

    if upload_fn is None:
        import dharma_drive_sync as dds

        upload_fn = dds.upload_visual_bank_image

    up_res = upload_fn(norm_mode, img_p, filename=filename)
    if not isinstance(up_res, dict) or not up_res.get("ok") or not up_res.get("file_id"):
        return {"saved": False, "reason": "drive_upload_failed", "upload_result": up_res}

    entry = {
        "file_id": str(up_res["file_id"]),
        "filename": filename,
        "mode": norm_mode,
        "scene_tags": list(dict.fromkeys(str(t).strip().lower() for t in scene_tags if str(t).strip()))[:10],
        "aspect_ratio": str(aspect_ratio or "9:16").strip(),
        "qc_score": round(float(qc_score), 2),
        "last_used_ep": int(episode_no),
        "ken_burns_dir": str(ken_burns_dir or "zoom_in"),
        "phash": phash,
    }
    index_data.setdefault("items", []).append(entry)
    save_index(index_data, index_path)
    return {"saved": True, "reason": "ok", "entry": entry, "drive_url": str(up_res.get("file_url") or "")}


def try_nvidia_nim_flux(
    prompt: str,
    out_path: Union[str, Path],
    target_size: Optional[Tuple[int, int]] = None,
    *,
    seed: Optional[int] = None,
    timeout: int = 45,
) -> bool:
    """Optional NVIDIA NIM FLUX.1-schnell fallback (zero cost if free credits; skips if NVIDIA_API_KEY unset)."""
    nv_key = os.environ.get("NVIDIA_API_KEY", "").strip()
    if not nv_key:
        return False
    import shared_media_core as smc

    payload: Dict[str, Any] = {
        "prompt": str(prompt or "").strip()[:920],
        "steps": 4,
    }
    if target_size and target_size[0] != target_size[1]:
        tw, th = int(target_size[0]), int(target_size[1])
        payload["width"], payload["height"] = (1024, 576) if tw > th else (576, 1024)
    if seed is not None:
        payload["seed"] = int(seed)
    try:
        r = requests.post(
            NVIDIA_NIM_FLUX_URL,
            headers={
                "Authorization": f"Bearer {nv_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
        if r.status_code != 200:
            print(f"⚠️ [NVIDIA NIM FLUX] HTTP {r.status_code}: {r.text[:120]}", flush=True)
            return False
        body = r.json()
        b64_img = ""
        arts = body.get("artifacts")
        if isinstance(arts, list) and arts and isinstance(arts[0], dict):
            b64_img = str(arts[0].get("base64") or "")
        if not b64_img:
            b64_img = str(body.get("image") or "")
        if not b64_img:
            return False
        raw_b = base64.b64decode(b64_img)
        if len(raw_b) > 6000 and smc._save_image_bytes(raw_b, Path(out_path), target_size):
            print(f"🟢 [NVIDIA NIM FLUX] เจนภาพสำเร็จ ({Path(out_path).stat().st_size // 1024} KB)", flush=True)
            return True
    except Exception as ex:
        print(f"⚠️ [NVIDIA NIM FLUX] error: {str(ex)[:90]}", flush=True)
    return False


def fetch_bank_image_to_path(
    item: Dict[str, Any],
    dest_path: Union[str, Path],
    *,
    target_size: Optional[Tuple[int, int]] = None,
    cache_dir: Union[str, Path] = CACHE_DIR,
    download_fn: Any = None,
) -> bool:
    """Download/cache a Visual Bank asset locally and fit it to `target_size`."""
    import qc_gate
    import shared_media_core as smc

    fid = str(item.get("file_id") or "").strip()
    mode = normalize_bank_mode(str(item.get("mode") or "generic"))
    if not fid:
        return False
    safe_fid = re.sub(r"[^A-Za-z0-9_-]+", "_", fid)[:48]
    c_path = Path(cache_dir) / mode / f"{safe_fid}.jpg"
    if not (c_path.is_file() and c_path.stat().st_size > 2000):
        if download_fn is None:
            import dharma_drive_sync as dds

            download_fn = dds.download_visual_bank_image
        if not download_fn(fid, c_path):
            return False
    is_bad, _ = qc_gate.is_flat_or_gradient_image(c_path)
    if is_bad:
        return False
    raw_b = c_path.read_bytes()
    return smc._save_image_bytes(raw_b, Path(dest_path), target_size)


def generate_image_with_fallback(
    prompt: str,
    out_path: Union[str, Path],
    *,
    mode: str,
    aspect_ratio: str = "9:16",
    target_size: Optional[Tuple[int, int]] = None,
    shot_idx: int = 1,
    current_ep: int = 1,
    used_file_ids: Optional[Set[str]] = None,
    fallback_safe_prompt: str = "",
    seed: Optional[int] = None,
    cf_timeout: int = 35,
    prev_kb_dir: str = "",
    index_path: Union[str, Path] = INDEX_PATH,
    download_fn: Any = None,
) -> Dict[str, Any]:
    """Strict Zero-Placeholder / Zero-HF / Zero-Paid fallback chain: CF -> NVIDIA NIM -> Visual Bank."""
    import shared_media_core as smc

    out_p = Path(out_path)
    used_set = used_file_ids if used_file_ids is not None else set()

    # 1) Cloudflare Workers AI FLUX pool
    if smc.generate_cf_flux_only(
        prompt,
        out_p,
        target_size=target_size,
        shot_idx=shot_idx,
        cf_timeout=cf_timeout,
        fallback_safe_prompt=fallback_safe_prompt,
    ):
        return {"ok": True, "source": "cf", "ken_burns_dir": next_ken_burns_direction(prev_kb_dir, "", shot_idx), "bank_file_id": ""}

    # 2) Optional NVIDIA NIM FLUX.1-schnell (only when NVIDIA_API_KEY is configured)
    if try_nvidia_nim_flux(prompt, out_p, target_size=target_size, seed=seed):
        return {"ok": True, "source": "nvidia_nim", "ken_burns_dir": next_ken_burns_direction(prev_kb_dir, "", shot_idx), "bank_file_id": ""}

    # 3) Visual Bank (strictly restricted to 2.5D character stage modes: 06, 07, 12)
    # Full-screen narrative / Ken-Burns modes (02, 03, 05, 09, 10, 11) enforce 100% fresh scenes.
    if is_full_screen_narrative_mode(mode):
        return {"ok": False, "source": "none", "ken_burns_dir": "", "bank_file_id": ""}

    idx_data = load_index(index_path)
    picked = select_bank_asset(
        mode=mode,
        aspect_ratio=aspect_ratio,
        scene_tags=extract_scene_tags(prompt),
        current_ep=current_ep,
        used_file_ids=used_set,
        index_data=idx_data,
        prev_kb_dir=prev_kb_dir,
        shot_idx=shot_idx,
    )
    if picked is not None:
        item, kb_dir = picked
        if fetch_bank_image_to_path(item, out_p, target_size=target_size, download_fn=download_fn):
            mark_bank_asset_used(str(item["file_id"]), current_ep, kb_dir, index_path=index_path)
            print(f"🏦 [Visual Bank Fallback] mode={normalize_bank_mode(mode)} file={item['file_id']} kb={kb_dir}", flush=True)
            return {"ok": True, "source": "visual_bank", "ken_burns_dir": kb_dir, "bank_file_id": str(item["file_id"])}

    return {"ok": False, "source": "none", "ken_burns_dir": "", "bank_file_id": ""}


def _send_preflight_telegram_alert(text: str) -> bool:
    candidates = [
        (os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()),
        (os.environ.get("TG_YOUTUBE_BOT_TOKEN", "").strip(), os.environ.get("TG_YOUTUBE_CHAT_ID", "").strip()),
        (os.environ.get("TG_TRIPITAKA_BOT_TOKEN", "").strip(), os.environ.get("TG_TRIPITAKA_CHAT_ID", "").strip()),
    ]
    tok, cid = next(((t, c) for t, c in candidates if t and c), ("", ""))
    if not (tok and cid):
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            data={"chat_id": cid, "text": str(text or "")[:3800]},
            timeout=5,
        )
        return r.status_code == 200
    except Exception as ex:
        safe = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(ex))
        print(f"⚠️ [CircuitBreaker TG] {safe[:100]}", flush=True)
        return False


def _probe_single_cf_account(acc_idx: int, aid: str, tok: str, timeout_s: float) -> Tuple[int, str]:
    """Quickly probe one CF account's FLUX availability within `timeout_s`."""
    try:
        r = requests.post(
            f"https://api.cloudflare.com/client/v4/accounts/{aid}/ai/run/@cf/black-forest-labs/flux-1-schnell",
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            json={"prompt": "minimal blue sky, no text", "steps": 1},
            timeout=timeout_s,
        )
        if r.status_code == 200:
            return acc_idx, "alive"
        if r.status_code in (401, 403, 429):
            return acc_idx, "dead"
        return acc_idx, f"http_{r.status_code}"
    except requests.exceptions.Timeout:
        return acc_idx, "timeout"
    except Exception:
        return acc_idx, "error"


def preflight_image_quota_check(
    mode: str,
    aspect_ratio: str = "9:16",
    *,
    current_ep: int = 1,
    max_seconds: float = 9.0,
    notify_telegram: bool = True,
    index_path: Union[str, Path] = INDEX_PATH,
    raise_on_block: bool = False,
) -> Dict[str, Any]:
    """Pre-Flight Quota Circuit Breaker (< 10s). Aborts with WAITING_CF_RESET if all real image sources are down."""
    import shared_media_core as smc

    t0 = time.monotonic()
    norm_mode = normalize_bank_mode(mode)
    deadline = min(float(max_seconds), 9.5)
    nvidia_available = bool(os.environ.get("NVIDIA_API_KEY", "").strip())
    bank_eligible = (
        0
        if is_full_screen_narrative_mode(norm_mode)
        else count_eligible_assets(
            norm_mode,
            aspect_ratio,
            current_ep=current_ep,
            index_path=index_path,
        )
    )

    cf_pool = smc.load_cf_accounts()
    cf_alive = 0
    cf_dead = 0
    cf_errors = 0

    if cf_pool:
        with smc._CF_POOL_LOCK:
            candidate_idxs = [i for i in range(len(cf_pool)) if i not in smc._CF_DEAD_INDICES]
        # FLUX steps=1 typically takes 2.2s–5.5s on Cloudflare; give parallel probes up to 7.5s
        # inside the <10s preflight budget instead of aborting healthy accounts at 3.0s.
        per_req_timeout = max(2.0, min(7.5, deadline - 0.5))
        if candidate_idxs:
            pool = ThreadPoolExecutor(max_workers=min(6, len(candidate_idxs)))
            try:
                futs = {
                    pool.submit(_probe_single_cf_account, idx, cf_pool[idx][0], cf_pool[idx][1], per_req_timeout): idx
                    for idx in candidate_idxs
                }
                try:
                    for fut in as_completed(futs, timeout=max(1.0, deadline)):
                        try:
                            acc_idx, state = fut.result(timeout=0.5)
                        except Exception:
                            cf_errors += 1
                            continue
                        if state == "alive":
                            cf_alive += 1
                            break
                        elif state == "dead":
                            cf_dead += 1
                            with smc._CF_POOL_LOCK:
                                smc._CF_DEAD_INDICES.add(acc_idx)
                        else:
                            cf_errors += 1
                except TimeoutError:
                    cf_errors += max(1, sum(1 for f in futs if not f.done()))
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

    ready = (cf_alive > 0) or nvidia_available or (bank_eligible > 0)
    status = STATUS_READY if ready else STATUS_WAITING_CF_RESET
    elapsed = round(time.monotonic() - t0, 3)
    tg_sent = False

    report: Dict[str, Any] = {
        "mode": norm_mode,
        "aspect_ratio": str(aspect_ratio or "9:16"),
        "status": status,
        "ready": ready,
        "cf_total": len(cf_pool),
        "cf_alive": cf_alive,
        "cf_dead": cf_dead,
        "cf_errors": cf_errors,
        "nvidia_available": nvidia_available,
        "bank_eligible": bank_eligible,
        "elapsed_sec": elapsed,
        "telegram_notified": False,
    }

    if not ready:
        msg = (
            f"⏸️ WAITING_CF_RESET | mode={norm_mode} ({aspect_ratio})\n"
            f"- CF Pool: 0/{len(cf_pool)} พร้อมใช้งาน (dead={cf_dead}, err={cf_errors})\n"
            f"- NVIDIA_API_KEY: {'พร้อม' if nvidia_available else 'ไม่มี'}\n"
            f"- Visual Bank ({DRIVE_ROOT_FOLDER}/{norm_mode}): {bank_eligible} ภาพพร้อมใช้\n"
            "หยุดเรนเดอร์ภายใน Pre-Flight เพื่อไม่สร้างคลิป placeholder พังๆ ขึ้น Drive"
        )
        print(msg, flush=True)
        gh_env = os.environ.get("GITHUB_ENV", "").strip()
        if gh_env:
            try:
                with open(gh_env, "a", encoding="utf-8") as ef:
                    ef.write(f"PREFLIGHT_STATUS={STATUS_WAITING_CF_RESET}\n")
            except OSError:
                pass
        if notify_telegram:
            tg_sent = _send_preflight_telegram_alert(msg)
            report["telegram_notified"] = tg_sent
        if raise_on_block:
            raise PreFlightCircuitBreakerError(
                f"{STATUS_WAITING_CF_RESET}: mode={norm_mode} cf_alive=0 nvidia=False bank_eligible=0",
                report=report,
            )
    else:
        print(
            f"✅ [Pre-Flight OK] mode={norm_mode} | cf_alive={cf_alive}/{len(cf_pool)} "
            f"| nvidia={nvidia_available} | bank={bank_eligible} ({elapsed:.2f}s)",
            flush=True,
        )
    return report
