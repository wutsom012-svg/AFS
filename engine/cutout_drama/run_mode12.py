#!/usr/bin/env python3
"""
CLI Entry Point for Mode 12 (`12_cutout_longform_drama`).

Usage examples:
  python -m engine.cutout_drama.run_mode12 --mode script_only --topic "ย้อนเวลา 30 วัน พิชิต TGAT/TPAT & A-Level" --target_minutes 25
  python -m engine.cutout_drama.run_mode12 --mode auto_full --target_minutes 1 --output_dir output/mode12_preview
  python -m engine.cutout_drama.run_mode12 --mode render_from_script --script_path output/mode12_preview/script.md
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Allow running both as `python -m engine.cutout_drama.run_mode12` and `python engine/cutout_drama/run_mode12.py`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.cutout_drama import DEFAULT_MANIFEST_PATH
from engine.cutout_drama.audio_mixer import (
    assert_episode_voice_consistency,
    mix_chapter_audio,
    register_dynamic_cast_voice,
)
from engine.cutout_drama.delivery import DRIVE_SUBFOLDER_DEFAULT, deliver_mode12_outputs
from engine.cutout_drama.scene_renderer import (
    FPS,
    SHOT_CACHE_DIRNAME,
    _emotion_rel_path,
    load_resolved_manifest,
    render_all_chapters,
)
from engine.cutout_drama.story_queue import (
    build_episode_id_candidates,
    fetch_next_ready_story,
    mark_story_rendered,
    parse_repair_shots,
)
from engine.cutout_drama.story_writer import (
    DEFAULT_TOPIC,
    _infer_dynamic_cast_spec,
    generate_story_bible,
    load_manifest,
    load_script_or_bible,
    normalize_bg_id,
    normalize_prop_id,
    parse_script_markdown,
    resolve_local_fallback_bg,
    write_story_artifacts,
)
from engine.cutout_drama.visual_director import hydrate_flux_insert_broll, plan_episode_visuals
from engine.shared_voice_sub import DEFAULT_VOICE_MODE


VALID_PIPELINE_MODES = ("auto_full", "idea_intake", "custom_topic", "script_only", "render_from_script")


def make_safe_slug(topic: str) -> str:
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "_", topic).strip("_").lower()
    if len(ascii_part) < 4:
        return "mode12_cutout_drama"
    return f"mode12_{ascii_part[:42]}"


def resolve_episode_selection(
    *,
    series_slot: str = "AUTO_NEXT",
    ep_no: str = "AUTO_NEXT",
    episode_id: str = "",
    custom_episode_id: str = "",
    script_path: str = "",
    env_episode_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Resolve Mode 12 episode selection from the 2-dropdown (`series_slot`, `ep_no`) + `custom_episode_id`:
    1. `custom_episode_id` non-empty:
       - If ending with `.md` or `.json`, treat directly as `script_path`.
       - Otherwise use directly as explicit `episode_id`.
    2. Legacy explicit `episode_id` (or `MODE12_EPISODE_ID` env when not `AUTO_NEXT`) -> explicit `episode_id`.
    3. `AUTO_NEXT` + `AUTO_NEXT` -> pop next `SCRIPT_READY` row from `Story_Queue`.
    4. Specific `series_slot` + `ep_no` -> probe ordered candidate IDs (`{slot}_DAY{n:02d}`, `{slot}_EP{n:02d}`,
       and for `ONESHOT`: `OS{n:02d}_EP01`, `ONESHOT_{n:02d}`, ...).
    5. Specific `series_slot` + `AUTO_NEXT` -> pop next `SCRIPT_READY` row matching that `series_slot`.
    6. `AUTO_NEXT` + specific `ep_no` -> default slot to `S01` and probe `S01_DAY{n:02d}` / `S01_EP{n:02d}`.
    """
    eff_script_path = str(script_path or "").strip()
    custom = str(custom_episode_id or "").strip()
    if custom:
        if custom.lower().endswith((".md", ".json")):
            return {
                "episode_id": "",
                "candidate_episode_ids": [],
                "series_slot": "",
                "ep_no": "",
                "script_path": custom,
                "is_explicit": False,
            }
        return {
            "episode_id": custom,
            "candidate_episode_ids": [custom],
            "series_slot": "",
            "ep_no": "",
            "script_path": eff_script_path,
            "is_explicit": True,
        }

    ep = str(episode_id or "").strip()
    if not ep:
        ep = str(os.getenv("MODE12_EPISODE_ID", "") if env_episode_id is None else env_episode_id).strip()
    if ep and ep.upper() != "AUTO_NEXT":
        return {
            "episode_id": ep,
            "candidate_episode_ids": [ep],
            "series_slot": "",
            "ep_no": "",
            "script_path": eff_script_path,
            "is_explicit": True,
        }

    slot = str(series_slot or "").strip().upper()
    if slot == "AUTO_NEXT":
        slot = ""
    ep_n = str(ep_no or "").strip().upper()
    if ep_n == "AUTO_NEXT":
        ep_n = ""

    if ep_n:
        cands = build_episode_id_candidates(slot or "AUTO_NEXT", ep_n)
        eff_slot = slot or "S01"
        return {
            "episode_id": cands[0] if cands else "",
            "candidate_episode_ids": cands,
            "series_slot": eff_slot,
            "ep_no": ep_n,
            "script_path": eff_script_path,
            "is_explicit": bool(cands),
        }

    if slot:
        return {
            "episode_id": "",
            "candidate_episode_ids": [],
            "series_slot": slot,
            "ep_no": "",
            "script_path": eff_script_path,
            "is_explicit": True,
        }

    return {
        "episode_id": "",
        "candidate_episode_ids": [],
        "series_slot": "",
        "ep_no": "",
        "script_path": eff_script_path,
        "is_explicit": False,
    }


def resolve_effective_episode_id(
    episode_id: str = "",
    custom_episode_id: str = "",
    env_episode_id: Optional[str] = None,
    *,
    series_slot: str = "AUTO_NEXT",
    ep_no: str = "AUTO_NEXT",
) -> str:
    """
    Resolve effective Mode 12 primary episode ID with precedence:
      1. `custom_episode_id` (if non-empty and not a `.md`/`.json` script path)
      2. Explicit `episode_id` (or `MODE12_EPISODE_ID` env when not `AUTO_NEXT`)
      3. First candidate from `(series_slot, ep_no)` when `ep_no` is specified
      4. `''` for `AUTO_NEXT`
    """
    return str(
        resolve_episode_selection(
            series_slot=series_slot,
            ep_no=ep_no,
            episode_id=episode_id,
            custom_episode_id=custom_episode_id,
            env_episode_id=env_episode_id,
        )["episode_id"]
    )


def resolve_target_minutes(
    target_minutes: Any = "AUTO_FROM_SHEET",
    *,
    mode: str = "auto_full",
    queue_target_minutes: Any = None,
) -> int:
    """
    Resolve effective target duration in minutes:
    - `'AUTO_FROM_SHEET'` / empty: uses Sheet `Target_Minutes` when available,
      otherwise defaults to `25` for `custom_topic` / `script_only`, and `8` for queue/other modes.
    - Explicit numeric string/int (e.g. `'1'`, `'8'`, `'15'`, `'25'`, `'40'`): respected directly.
    """
    raw = str("" if target_minutes is None else target_minutes).strip()
    if not raw or raw.upper() == "AUTO_FROM_SHEET":
        if queue_target_minutes is not None and str(queue_target_minutes).strip():
            try:
                return max(1, int(float(str(queue_target_minutes).strip())))
            except (TypeError, ValueError):
                pass
        return 25 if str(mode or "").strip().lower() in ("custom_topic", "script_only") else 8
    try:
        return max(1, int(float(raw)))
    except (TypeError, ValueError):
        return 25 if str(mode or "").strip().lower() in ("custom_topic", "script_only") else 8


def _effective_mode12_gas_url() -> str:
    return (os.environ.get("MODE12_GAS_URL") or os.environ.get("DHARMA_GAS_URL") or "").strip()


def _list_visual_bank_safe(folder_name: str, gas_url: str, repo_root: Path) -> List[Dict[str, Any]]:
    """Safely list image files inside Drive `AFS_Visual_Bank/<folder_name>/` without ever crashing offline."""
    if not gas_url:
        return []
    prev_dharma = os.environ.get("DHARMA_GAS_URL")
    try:
        _sc_dir = str(repo_root / "scripts")
        if _sc_dir not in sys.path:
            sys.path.insert(0, _sc_dir)
        if not (prev_dharma or "").strip():
            os.environ["DHARMA_GAS_URL"] = gas_url
        import dharma_drive_sync as dds

        items = dds.list_visual_bank_images(folder_name)
        return list(items) if isinstance(items, list) else []
    except Exception as ex:
        print(f"⚠️ [Mode 12 Visual Bank] Drive list {folder_name} skipped: {str(ex)[:90]}", flush=True)
        return []
    finally:
        if not (prev_dharma or "").strip():
            if prev_dharma is None:
                os.environ.pop("DHARMA_GAS_URL", None)
            else:
                os.environ["DHARMA_GAS_URL"] = prev_dharma


def _download_visual_bank_safe(
    file_id: str,
    dest: Path,
    gas_url: str,
    repo_root: Path,
    *,
    min_bytes: int = 1000,
) -> bool:
    """Safely download a Visual Bank image by file_id without ever crashing offline."""
    if not file_id or not gas_url:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    prev_dharma = os.environ.get("DHARMA_GAS_URL")
    try:
        _sc_dir = str(repo_root / "scripts")
        if _sc_dir not in sys.path:
            sys.path.insert(0, _sc_dir)
        if not (prev_dharma or "").strip():
            os.environ["DHARMA_GAS_URL"] = gas_url
        import dharma_drive_sync as dds

        ok = dds.download_visual_bank_image(str(file_id), dest)
        return bool(ok and dest.is_file() and dest.stat().st_size > min_bytes)
    except Exception as ex:
        print(f"⚠️ [Mode 12 Visual Bank] Download '{dest.name}' failed: {str(ex)[:90]}", flush=True)
        return False
    finally:
        if not (prev_dharma or "").strip():
            if prev_dharma is None:
                os.environ.pop("DHARMA_GAS_URL", None)
            else:
                os.environ["DHARMA_GAS_URL"] = prev_dharma


def _parse_drive_bg_stem(filename: str) -> Tuple[str, bool, bool]:
    """
    Parse a Drive background filename into `(base_bg_id, has_16x9_suffix, has_bg_prefix)`.
    Supports `<bg_id>.*`, `bg_<id>.*`, `bg_<id>_16x9.*`, `<id>_16x9.*`, and `-16x9` variants.
    """
    stem = Path(str(filename or "").strip()).stem.strip().lower()
    if not stem:
        return "", False, False
    has_16x9 = bool(re.search(r"[_-]16x9$", stem))
    if has_16x9:
        stem = re.sub(r"[_-]16x9$", "", stem)
    has_bg_prefix = stem.startswith("bg_") and len(stem) > 3
    base_id = normalize_bg_id(stem)
    return base_id, has_16x9, has_bg_prefix


def _build_drive_bg_lookup(
    drive_16x9_items: List[Dict[str, Any]],
    drive_legacy_items: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """
    Build normalized Drive background lookup prioritizing landscape 16:9 assets:
      1. `AFS_Visual_Bank/02_backgrounds_16x9/` (`<bg_id>.*`, `bg_<id>.*`, `bg_<id>_16x9.*`) -> priority=1, is_16x9=True
      2. `AFS_Visual_Bank/02_backgrounds/` with explicit `_16x9` / `-16x9` suffix -> priority=2, is_16x9=True
      4. Legacy `AFS_Visual_Bank/02_backgrounds/` (`bg_<id>.*` -> `<id>.*`) -> priority=4, is_16x9=False
    """
    lookup: Dict[str, Dict[str, Any]] = {}
    best_rank: Dict[str, Tuple[int, int]] = {}

    def _consider(item: Dict[str, Any], *, from_16x9_folder: bool) -> None:
        if not isinstance(item, dict):
            return
        nm = str(item.get("name") or "").strip()
        fid = str(item.get("id") or "").strip()
        if not nm or not fid:
            return
        base_id, has_16x9, has_bg_prefix = _parse_drive_bg_stem(nm)
        if not base_id:
            return

        if from_16x9_folder:
            priority = 1
            is_16x9 = True
            source = "drive_02_backgrounds_16x9"
            if not has_bg_prefix and not has_16x9:
                sub_rank = 0
            elif has_bg_prefix and not has_16x9:
                sub_rank = 1
            elif has_bg_prefix and has_16x9:
                sub_rank = 2
            else:
                sub_rank = 3
        elif has_16x9:
            priority = 2
            is_16x9 = True
            source = "drive_02_backgrounds_16x9_suffix"
            sub_rank = 0 if has_bg_prefix else 1
        else:
            priority = 4
            is_16x9 = False
            source = "drive_02_backgrounds"
            sub_rank = 0 if has_bg_prefix else 1

        rank = (priority, sub_rank)
        if base_id not in best_rank or rank < best_rank[base_id]:
            best_rank[base_id] = rank
            entry = dict(item)
            entry["bg_id"] = base_id
            entry["priority"] = priority
            entry["is_16x9"] = is_16x9
            entry["source"] = source
            lookup[base_id] = entry

    for it in drive_16x9_items or []:
        _consider(it, from_16x9_folder=True)
    for it in drive_legacy_items or []:
        _consider(it, from_16x9_folder=False)

    return lookup


def _bg_id_aliases(filename_or_id: str) -> List[str]:
    """
    Build all lookup aliases for a background filename or ID:
    full filename, stem, `bg_`-stripped stem, and `_16x9`-stripped stem.
    """
    raw = str(filename_or_id or "").strip().lower()
    if not raw:
        return []
    stem = Path(raw).stem.strip().lower()
    no_16x9 = re.sub(r"[_-]16x9$", "", stem)
    no_bg = stem[3:] if stem.startswith("bg_") and len(stem) > 3 else stem
    base_id = normalize_bg_id(raw)
    cands = [raw, stem, no_bg, no_16x9, base_id]
    if base_id:
        cands.extend([f"bg_{base_id}", f"{base_id}_16x9", f"bg_{base_id}_16x9"])
    out: List[str] = []
    for c in cands:
        if c and c not in out:
            out.append(c)
    return out


def _preregister_drive_backgrounds(
    manifest: Dict[str, Any],
    asset_root: Path,
) -> List[str]:
    """
    Pre-register hydrated local (`02_backgrounds/`, `backgrounds/`) and Drive
    `AFS_Visual_Bank/02_backgrounds_16x9/` + `02_backgrounds/` backgrounds into
    `manifest["backgrounds"]` BEFORE `parse_script_markdown(...)` so valid Drive
    backgrounds (e.g. `bg_penthouse_spotlight_16x9.jpg`) are recognized under full
    filename, stem, `bg_`-stripped stem, and `_16x9`-stripped stem instead of falling
    back to `classroom_day`. Does NOT download Drive files yet.
    """
    bg_list = manifest.setdefault("backgrounds", [])
    existing: Dict[str, Dict[str, Any]] = {}
    for entry in bg_list:
        if isinstance(entry, dict) and entry.get("id"):
            norm_b = normalize_bg_id(str(entry["id"]))
            if norm_b:
                existing[norm_b] = entry
                aliases = list(entry.get("aliases") or [])
                for al in _bg_id_aliases(str(entry["id"])):
                    if al not in aliases:
                        aliases.append(al)
                if aliases:
                    entry["aliases"] = aliases

    preregistered: List[str] = []
    exts = (".jpg", ".jpeg", ".png", ".webp")
    repo_root = Path(__file__).resolve().parents[2]

    # 1) Pre-register any locally hydrated files in `02_backgrounds/` or `backgrounds/`
    local_scan_dirs = [
        asset_root / "02_backgrounds",
        asset_root / "backgrounds",
        repo_root / "assets" / "backgrounds",
    ]
    for d in local_scan_dirs:
        if not d.is_dir():
            continue
        for fp in sorted(d.iterdir()):
            if not fp.is_file() or fp.suffix.lower() not in exts or fp.stat().st_size <= 1000:
                continue
            base_id, has_16x9, _has_bg = _parse_drive_bg_stem(fp.name)
            if not base_id:
                continue
            rel_str = os.path.relpath(fp.resolve(), asset_root.resolve()).replace("\\", "/")
            aliases = _bg_id_aliases(fp.name)
            cur = existing.get(base_id)
            if cur is None:
                entry = {
                    "id": base_id,
                    "path": rel_str,
                    "source": "local_disk_16x9" if has_16x9 else "local_disk",
                    "drive_name": fp.name,
                    "is_16x9": has_16x9,
                    "aliases": aliases,
                }
                bg_list.append(entry)
                existing[base_id] = entry
                preregistered.append(base_id)
            else:
                cur_aliases = list(cur.get("aliases") or [])
                for al in aliases:
                    if al not in cur_aliases:
                        cur_aliases.append(al)
                cur["aliases"] = cur_aliases
                cur_rel = str(cur.get("path") or "").strip()
                cur_on_disk = bool(cur_rel and (asset_root / cur_rel).is_file() and (asset_root / cur_rel).stat().st_size > 1000)
                if not cur_on_disk or (has_16x9 and not cur.get("is_16x9")):
                    cur["path"] = rel_str
                    cur["source"] = "local_disk_16x9" if has_16x9 else "local_disk"
                    cur["is_16x9"] = has_16x9

    # 2) Pre-register Drive `02_backgrounds_16x9` and `02_backgrounds` listings (no download yet)
    gas_url = _effective_mode12_gas_url()
    if gas_url:
        drive_16x9_items = _list_visual_bank_safe("02_backgrounds_16x9", gas_url, repo_root)
        drive_legacy_items = _list_visual_bank_safe("02_backgrounds", gas_url, repo_root)
        drive_lookup = _build_drive_bg_lookup(drive_16x9_items, drive_legacy_items)
        for base_id, item in drive_lookup.items():
            nm = str(item.get("name") or "").strip()
            fid = str(item.get("id") or "").strip()
            if not nm or not fid:
                continue
            ext = Path(nm).suffix.lower()
            if ext not in exts:
                ext = ".jpg"
            aliases = _bg_id_aliases(nm)
            cur = existing.get(base_id)
            if cur is None:
                entry = {
                    "id": base_id,
                    "path": f"backgrounds/{base_id}{ext}",
                    "source": "drive_02_backgrounds_pending",
                    "drive_file_id": fid,
                    "drive_name": nm,
                    "is_16x9": bool(item.get("is_16x9")),
                    "aliases": aliases,
                }
                bg_list.append(entry)
                existing[base_id] = entry
                preregistered.append(base_id)
            else:
                cur_aliases = list(cur.get("aliases") or [])
                for al in aliases:
                    if al not in cur_aliases:
                        cur_aliases.append(al)
                cur["aliases"] = cur_aliases
                cur["drive_file_id"] = fid
                cur["drive_name"] = nm
                if item.get("is_16x9"):
                    cur["is_16x9"] = True

    if preregistered:
        print(
            f"🖼️ [Mode 12 BGs] Pre-registered {len(preregistered)} background(s): {', '.join(preregistered[:20])}"
            + (f" (+{len(preregistered) - 20} more)" if len(preregistered) > 20 else ""),
            flush=True,
        )
    return preregistered


def _ensure_missing_backgrounds(
    bible: Dict[str, Any],
    manifest: Dict[str, Any],
    asset_root: Path,
) -> List[str]:
    """
    Hydrate/resolve every background ID referenced by the episode in strict 16:9 priority order:
    1. `AFS_Visual_Bank/02_backgrounds_16x9/` (`<bg_id>.*`, `bg_<id>.*`, `bg_<id>_16x9.*`) — upgrades even if local exists.
    2. `AFS_Visual_Bank/02_backgrounds/` with explicit `_16x9` or `-16x9` suffix (`bg_<id>_16x9.*`, `<id>_16x9.*`) — upgrades even if local exists.
    3. Local disk (`*_16x9.*` -> `bg_<id>.*` -> `<id>.*`) / existing manifest entry.
    4. Legacy `AFS_Visual_Bank/02_backgrounds/` (`bg_<id>.*` -> `<id>.*`).
    5. Deterministic semantic local fallback (`resolve_local_fallback_bg`).
    """
    bg_list = manifest.setdefault("backgrounds", [])
    by_norm: Dict[str, Dict[str, Any]] = {}
    pending_by_norm: Dict[str, Dict[str, Any]] = {}
    local_valid_ids: List[str] = []
    for entry in bg_list:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        bid = str(entry["id"]).strip()
        norm_b = normalize_bg_id(bid)
        rel = str(entry.get("path") or "").strip()
        if rel and (asset_root / rel).is_file() and (asset_root / rel).stat().st_size > 1000:
            by_norm[norm_b] = entry
            local_valid_ids.append(bid)
        elif entry.get("source") == "drive_02_backgrounds_pending":
            pending_by_norm[norm_b] = entry

    referenced_ids: List[str] = []
    for ch in bible.get("chapters") or []:
        for sh in ch.get("shots") or []:
            raw_bg = str(sh.get("bg") or "").strip()
            norm_bg = normalize_bg_id(raw_bg)
            if not norm_bg:
                continue
            if norm_bg != raw_bg:
                sh["bg"] = norm_bg
            if norm_bg not in referenced_ids:
                referenced_ids.append(norm_bg)

    if not referenced_ids:
        bg_list[:] = [
            b
            for b in bg_list
            if not (
                isinstance(b, dict)
                and b.get("source") == "drive_02_backgrounds_pending"
                and not (str(b.get("path") or "").strip() and (asset_root / str(b["path"])).is_file())
            )
        ]
        return []

    repo_root = Path(__file__).resolve().parents[2]
    local_dirs = [asset_root / "02_backgrounds", asset_root / "backgrounds", repo_root / "assets" / "backgrounds"]
    exts = (".png", ".jpg", ".jpeg", ".webp")
    gas_url = _effective_mode12_gas_url()

    # Safely list both Drive 16:9 landscape folder and legacy 02_backgrounds folder
    drive_16x9_items = _list_visual_bank_safe("02_backgrounds_16x9", gas_url, repo_root) if gas_url else []
    drive_legacy_items = _list_visual_bank_safe("02_backgrounds", gas_url, repo_root) if gas_url else []
    drive_lookup = _build_drive_bg_lookup(drive_16x9_items, drive_legacy_items)

    def _find_local_bg(bg_id: str, stems: Tuple[str, ...]) -> Optional[Path]:
        for stem in stems:
            for d in local_dirs:
                if not d.is_dir():
                    continue
                for ext in exts:
                    cand = d / f"{stem}{ext}"
                    if cand.is_file() and cand.stat().st_size > 1000:
                        return cand
        return None

    resolved: List[str] = []
    unresolved: List[str] = []

    for bg_id in referenced_ids:
        hit = drive_lookup.get(bg_id)
        existing_entry = by_norm.get(bg_id)
        pending_entry = pending_by_norm.get(bg_id)
        if hit is None and pending_entry and pending_entry.get("drive_file_id"):
            hit = {
                "id": str(pending_entry["drive_file_id"]),
                "name": str(pending_entry.get("drive_name") or f"{bg_id}.jpg"),
                "is_16x9": bool(pending_entry.get("is_16x9")),
                "source": "drive_02_backgrounds_16x9" if pending_entry.get("is_16x9") else "drive_02_backgrounds",
            }

        # Priority 0: 3D Room Studio (`tools/room_studio/`) + Creation-vs-Skill-Reuse Registry
        # Auto-renders or reuses verified 1920x1080 BG + paired `_fg_mask.png` for `z-index: 34` occlusion.
        try:
            from .skill_reuse_registry import (
                DEFAULT_ROOM_REGISTRY_PATH,
                parse_3d_room_bg_spec,
                resolve_or_render_room,
            )

            room_spec = parse_3d_room_bg_spec(bg_id)
        except Exception:
            room_spec = None
        if room_spec is not None:
            room_id_3d, angle_3d, lighting_3d = room_spec
            reg_env = os.environ.get("AFS_ROOM_REGISTRY_PATH", "").strip()
            reg_path_3d = Path(reg_env) if reg_env else DEFAULT_ROOM_REGISTRY_PATH
            ledger_env = os.environ.get("AFS_QC_LEDGER_PATH", "").strip()
            ledger_path_3d = Path(ledger_env) if ledger_env else None
            try:
                res_3d = resolve_or_render_room(
                    room_id_3d,
                    asset_root / "backgrounds",
                    angles=(angle_3d,),
                    lighting=lighting_3d,
                    registry_path=reg_path_3d,
                    ledger_path=ledger_path_3d,
                )
                exp_list = res_3d.get("exported") or []
                if exp_list:
                    rec_3d = exp_list[0]
                    rel_bg = os.path.relpath(Path(rec_3d["bg"]).resolve(), asset_root.resolve()).replace("\\", "/")
                    rel_fg = os.path.relpath(Path(rec_3d["fg_mask"]).resolve(), asset_root.resolve()).replace("\\", "/")
                    src_tag = f"room_studio_3d:{rec_3d.get('status', 'verified')}"
                    if existing_entry is not None:
                        existing_entry["path"] = rel_bg
                        existing_entry["fg_mask_path"] = rel_fg
                        existing_entry["source"] = src_tag
                    elif pending_entry is not None:
                        pending_entry["path"] = rel_bg
                        pending_entry["fg_mask_path"] = rel_fg
                        pending_entry["source"] = src_tag
                        by_norm[bg_id] = pending_entry
                    else:
                        new_entry = {
                            "id": bg_id,
                            "path": rel_bg,
                            "fg_mask_path": rel_fg,
                            "source": src_tag,
                        }
                        bg_list.append(new_entry)
                        by_norm[bg_id] = new_entry
                    local_valid_ids.append(bg_id)
                    resolved.append(bg_id)
                    print(
                        f"🏠 [Mode 12 3D Room] '{bg_id}' ({rec_3d.get('status')}, weight={rec_3d.get('weight_after')}) -> {rel_bg} + {rel_fg}",
                        flush=True,
                    )
                    continue
            except Exception as exc_3d:
                print(
                    f"⚠️ [Mode 12 3D Room] '{bg_id}' fallback to 2D Drive/local ({type(exc_3d).__name__}: {exc_3d})",
                    flush=True,
                )

        # Priority 1 & 2: Drive 16:9 landscape BG upgrades even if bg_id already exists locally
        if hit and hit.get("is_16x9") and gas_url:
            ext = Path(str(hit["name"])).suffix.lower()
            if ext not in exts:
                ext = ".jpg"
            is_upgrade = existing_entry is not None
            dest_name = f"{bg_id}_16x9{ext}" if is_upgrade else f"{bg_id}{ext}"
            dest = asset_root / "backgrounds" / dest_name
            if _download_visual_bank_safe(str(hit["id"]), dest, gas_url, repo_root, min_bytes=1000):
                rel_str = os.path.relpath(dest.resolve(), asset_root.resolve()).replace("\\", "/")
                if is_upgrade:
                    existing_entry["path"] = rel_str
                    existing_entry["source"] = str(hit.get("source") or "drive_02_backgrounds_16x9")
                elif pending_entry is not None:
                    pending_entry["path"] = rel_str
                    pending_entry["source"] = str(hit.get("source") or "drive_02_backgrounds_16x9")
                    by_norm[bg_id] = pending_entry
                    local_valid_ids.append(bg_id)
                else:
                    entry = {
                        "id": bg_id,
                        "path": rel_str,
                        "source": str(hit.get("source") or "drive_02_backgrounds_16x9"),
                    }
                    bg_list.append(entry)
                    by_norm[bg_id] = entry
                    local_valid_ids.append(bg_id)
                resolved.append(bg_id)
                print(
                    f"🖼️ [Mode 12 BG Hydrate] {'Upgraded' if is_upgrade else 'Downloaded'} 16:9 '{hit['name']}' "
                    f"({hit.get('source')}) -> {rel_str}",
                    flush=True,
                )
                continue

        # Priority 3: Local disk (`*_16x9.*` -> `bg_<id>.*` -> `<id>.*`) or existing manifest entry
        if existing_entry is not None:
            cur_path_low = str(existing_entry.get("path") or "").lower()
            if "_16x9" not in cur_path_low and "-16x9" not in cur_path_low:
                local_16x9 = _find_local_bg(bg_id, (f"{bg_id}_16x9", f"bg_{bg_id}_16x9"))
                if local_16x9 is not None:
                    rel_str = os.path.relpath(local_16x9.resolve(), asset_root.resolve()).replace("\\", "/")
                    existing_entry["path"] = rel_str
                    existing_entry["source"] = "local_disk_16x9"
                    resolved.append(bg_id)
            continue

        found_local = _find_local_bg(
            bg_id,
            (f"{bg_id}_16x9", f"bg_{bg_id}_16x9", f"bg_{bg_id}", bg_id),
        )
        if found_local is not None:
            rel_str = os.path.relpath(found_local.resolve(), asset_root.resolve()).replace("\\", "/")
            if pending_entry is not None:
                pending_entry["path"] = rel_str
                pending_entry["source"] = "local_disk"
                by_norm[bg_id] = pending_entry
            else:
                entry = {"id": bg_id, "path": rel_str, "source": "local_disk"}
                bg_list.append(entry)
                by_norm[bg_id] = entry
            local_valid_ids.append(bg_id)
            resolved.append(bg_id)
            continue

        # Priority 4: Legacy Drive `AFS_Visual_Bank/02_backgrounds/` (`bg_<id>.*` -> `<id>.*`)
        if hit and not hit.get("is_16x9") and gas_url:
            ext = Path(str(hit["name"])).suffix.lower()
            if ext not in exts:
                ext = ".jpg"
            dest = asset_root / "backgrounds" / f"{bg_id}{ext}"
            if _download_visual_bank_safe(str(hit["id"]), dest, gas_url, repo_root, min_bytes=1000):
                rel_str = os.path.relpath(dest.resolve(), asset_root.resolve()).replace("\\", "/")
                if pending_entry is not None:
                    pending_entry["path"] = rel_str
                    pending_entry["source"] = "drive_02_backgrounds"
                    by_norm[bg_id] = pending_entry
                else:
                    entry = {"id": bg_id, "path": rel_str, "source": "drive_02_backgrounds"}
                    bg_list.append(entry)
                    by_norm[bg_id] = entry
                local_valid_ids.append(bg_id)
                resolved.append(bg_id)
                print(
                    f"🖼️ [Mode 12 BG Hydrate] Downloaded '{hit['name']}' from Drive 02_backgrounds -> {rel_str}",
                    flush=True,
                )
                continue

        unresolved.append(bg_id)

    # Priority 4.5: Free CF FLUX 16:9 fallback ONLY when missing from both Drive 02_backgrounds and local disk ($0, never paid)
    still_unresolved: List[str] = []
    cf_bg_gen_count = 0
    for bg_id in unresolved:
        if cf_bg_gen_count < 3 and os.environ.get("CF_ACCOUNTS", "").strip():
            try:
                _sc_dir = str(repo_root / "scripts")
                if _sc_dir not in sys.path:
                    sys.path.insert(0, _sc_dir)
                import shared_media_core as smc

                scene_words = bg_id.replace("_", " ").strip()
                flux_prompt = (
                    f"Korean webtoon 2D paper cutout anime background art, wide 16:9 cinematic scene of {scene_words}, "
                    f"clean architectural lighting, rich depth, empty background ready for characters, "
                    f"no people, no characters, no text, no watermark, no letters"
                )
                dest_flux = asset_root / "backgrounds" / f"{bg_id}_16x9.jpg"
                dest_flux.parent.mkdir(parents=True, exist_ok=True)
                if smc.generate_cf_flux_only(flux_prompt, dest_flux, target_size=(1280, 720)):
                    rel_str = os.path.relpath(dest_flux.resolve(), asset_root.resolve()).replace("\\", "/")
                    pending_entry = pending_by_norm.get(bg_id)
                    if pending_entry is not None:
                        pending_entry["path"] = rel_str
                        pending_entry["source"] = "cf_flux_16x9_fallback"
                        by_norm[bg_id] = pending_entry
                    else:
                        entry = {"id": bg_id, "path": rel_str, "source": "cf_flux_16x9_fallback"}
                        bg_list.append(entry)
                        by_norm[bg_id] = entry
                    local_valid_ids.append(bg_id)
                    resolved.append(bg_id)
                    cf_bg_gen_count += 1
                    print(f"🎨 [Mode 12 BG CF-FLUX] Generated 16:9 fallback '{bg_id}' -> {rel_str}", flush=True)
                    continue
            except Exception as ex:
                print(f"⚠️ [Mode 12 BG CF-FLUX] '{bg_id}' skipped: {str(ex)[:90]}", flush=True)
        still_unresolved.append(bg_id)

    # Priority 5: Deterministic semantic local fallback for any BG unavailable on disk, Drive, or CF FLUX
    for bg_id in still_unresolved:
        fb_id = resolve_local_fallback_bg(bg_id, local_valid_ids)
        fb_entry = by_norm.get(normalize_bg_id(fb_id))
        if fb_entry and fb_entry.get("path"):
            pending_entry = pending_by_norm.get(bg_id)
            if pending_entry is not None:
                pending_entry["path"] = fb_entry["path"]
                pending_entry["source"] = f"fallback:{fb_id}"
                by_norm[bg_id] = pending_entry
            else:
                alias_entry = {"id": bg_id, "path": fb_entry["path"], "source": f"fallback:{fb_id}"}
                bg_list.append(alias_entry)
                by_norm[bg_id] = alias_entry
            resolved.append(f"{bg_id}->{fb_id}")
            print(
                f"⚠️ [Mode 12 BG Hydrate] '{bg_id}' unavailable in Drive 02_backgrounds -> local fallback '{fb_id}'",
                flush=True,
            )

    # Prune any unreferenced/unhydrated pending Drive BG placeholders so manifest["backgrounds"] stays clean
    bg_list[:] = [
        b
        for b in bg_list
        if not (
            isinstance(b, dict)
            and b.get("source") == "drive_02_backgrounds_pending"
            and not (str(b.get("path") or "").strip() and (asset_root / str(b["path"])).is_file())
        )
    ]

    return resolved


def _preregister_drive_props(
    manifest: Dict[str, Any],
    asset_root: Path,
) -> List[str]:
    """
    Pre-register transparent PNG props from local (`04_props/`, `props/`) and Drive
    `AFS_Visual_Bank/04_props/` (`prop_<id>.png` or `<id>.png`) into `manifest["props"]`
    BEFORE `parse_script_markdown(...)` so valid props are recognized by the parser under
    `prop_<id>.png`, `prop_<id>`, and `<id>` instead of being stripped. Does NOT download Drive files yet.
    """
    props_list = manifest.setdefault("props", [])
    existing: Dict[str, Dict[str, Any]] = {}
    for entry in props_list:
        if isinstance(entry, dict) and entry.get("id"):
            norm_p = normalize_prop_id(str(entry["id"]))
            if norm_p:
                existing[norm_p] = entry

    preregistered: List[str] = []
    exts = (".png", ".webp", ".jpg", ".jpeg")

    # 1) Pre-register locally hydrated `04_props/` or `props/` files
    for local_dir in (asset_root / "04_props", asset_root / "props"):
        if not local_dir.is_dir():
            continue
        for fp in sorted(local_dir.iterdir()):
            if not fp.is_file() or fp.suffix.lower() not in exts or fp.stat().st_size <= 100:
                continue
            prop_id = normalize_prop_id(fp.name)
            if not prop_id:
                continue
            rel_str = os.path.relpath(fp.resolve(), asset_root.resolve()).replace("\\", "/")
            aliases = list(dict.fromkeys([fp.name, fp.name.lower(), fp.stem.lower(), prop_id, f"prop_{prop_id}", f"prop_{prop_id}.png"]))
            cur = existing.get(prop_id)
            if cur is None:
                entry = {
                    "id": prop_id,
                    "path": rel_str,
                    "source": "local_disk",
                    "drive_name": fp.name,
                    "aliases": aliases,
                }
                props_list.append(entry)
                existing[prop_id] = entry
                preregistered.append(prop_id)
            else:
                cur_aliases = list(cur.get("aliases") or [])
                for al in aliases:
                    if al not in cur_aliases:
                        cur_aliases.append(al)
                cur["aliases"] = cur_aliases
                cur_rel = str(cur.get("path") or "").strip()
                if not (cur_rel and (asset_root / cur_rel).is_file() and (asset_root / cur_rel).stat().st_size > 100):
                    cur["path"] = rel_str
                    cur["source"] = "local_disk"

    # 2) Pre-register Drive `AFS_Visual_Bank/04_props/` listing (no download yet)
    gas_url = _effective_mode12_gas_url()
    if gas_url:
        repo_root = Path(__file__).resolve().parents[2]
        drive_items = _list_visual_bank_safe("04_props", gas_url, repo_root)
        best_drive: Dict[str, Tuple[int, Dict[str, Any]]] = {}
        for item in drive_items or []:
            if not isinstance(item, dict):
                continue
            nm = str(item.get("name") or "").strip()
            fid = str(item.get("id") or "").strip()
            if not nm or not fid:
                continue
            prop_id = normalize_prop_id(nm)
            if not prop_id:
                continue
            is_png = Path(nm).suffix.lower() == ".png"
            rank = 0 if is_png else 1
            if prop_id not in best_drive or rank < best_drive[prop_id][0]:
                best_drive[prop_id] = (rank, item)

        for prop_id, (_rank, item) in best_drive.items():
            nm = str(item.get("name") or "").strip()
            fid = str(item.get("id") or "").strip()
            aliases = list(dict.fromkeys([nm, nm.lower(), Path(nm).stem.lower(), prop_id, f"prop_{prop_id}", f"prop_{prop_id}.png"]))
            cur = existing.get(prop_id)
            if cur is None:
                entry = {
                    "id": prop_id,
                    "path": f"props/{prop_id}.png",
                    "source": "drive_04_props_pending",
                    "drive_file_id": fid,
                    "drive_name": nm,
                    "aliases": aliases,
                }
                props_list.append(entry)
                existing[prop_id] = entry
                preregistered.append(prop_id)
            else:
                cur_aliases = list(cur.get("aliases") or [])
                for al in aliases:
                    if al not in cur_aliases:
                        cur_aliases.append(al)
                cur["aliases"] = cur_aliases
                rel = str(cur.get("path") or "").strip()
                on_disk = bool(rel and (asset_root / rel).is_file() and (asset_root / rel).stat().st_size > 100)
                if not on_disk:
                    cur["drive_file_id"] = fid
                    cur["drive_name"] = nm

    if preregistered:
        print(
            f"🧩 [Mode 12 Props] Pre-registered {len(preregistered)} Drive 04_props item(s): {', '.join(preregistered)}",
            flush=True,
        )
    return preregistered


def _ensure_missing_props(
    bible: Dict[str, Any],
    manifest: Dict[str, Any],
    asset_root: Path,
) -> List[str]:
    """
    Download ONLY the props actually referenced in the episode's shots from Drive `AFS_Visual_Bank/04_props/`
    into `assets/cutout_drama/props/<prop_id>.png` and update `manifest["props"]`.
    """
    props_list = manifest.setdefault("props", [])
    by_norm: Dict[str, Dict[str, Any]] = {}
    for entry in props_list:
        if isinstance(entry, dict) and entry.get("id"):
            norm_p = normalize_prop_id(str(entry["id"]))
            if norm_p:
                by_norm[norm_p] = entry

    referenced_props: List[str] = []
    for ch in bible.get("chapters") or []:
        for sh in ch.get("shots") or []:
            norm_shot_props: List[str] = []
            for raw_p in sh.get("props") or []:
                pid = normalize_prop_id(str(raw_p or ""))
                if not pid:
                    continue
                norm_shot_props.append(pid)
                if pid not in referenced_props:
                    referenced_props.append(pid)
            sh["props"] = norm_shot_props

    resolved: List[str] = []
    still_missing: List[str] = []
    props_dir = asset_root / "props"

    for prop_id in referenced_props:
        existing = by_norm.get(prop_id)
        rel = str((existing or {}).get("path") or "").strip()
        if rel and (asset_root / rel).is_file() and (asset_root / rel).stat().st_size > 100:
            if existing is not None and existing.get("source") == "drive_04_props_pending":
                existing["source"] = "local_disk"
            continue

        # Check local disk (`<prop_id>.png` / `prop_<prop_id>.png`) before hitting Drive
        found_local: Optional[Path] = None
        for pdir in (asset_root / "04_props", props_dir):
            if not pdir.is_dir():
                continue
            for stem in (prop_id, f"prop_{prop_id}"):
                for ext in (".png", ".webp", ".jpg", ".jpeg"):
                    cand = pdir / f"{stem}{ext}"
                    if cand.is_file() and cand.stat().st_size > 100:
                        found_local = cand
                        break
                if found_local is not None:
                    break
            if found_local is not None:
                break
        if found_local is not None:
            rel_str = os.path.relpath(found_local.resolve(), asset_root.resolve()).replace("\\", "/")
            if existing is not None:
                existing["path"] = rel_str
                existing["source"] = "local_disk"
            else:
                entry = {"id": prop_id, "path": rel_str, "source": "local_disk"}
                props_list.append(entry)
                by_norm[prop_id] = entry
            resolved.append(prop_id)
            continue

        still_missing.append(prop_id)

    if still_missing:
        gas_url = _effective_mode12_gas_url()
        repo_root = Path(__file__).resolve().parents[2]
        drive_props_by_norm: Dict[str, Dict[str, Any]] = {}
        need_drive_list = any(not str((by_norm.get(pid) or {}).get("drive_file_id") or "").strip() for pid in still_missing)
        if need_drive_list and gas_url:
            for item in _list_visual_bank_safe("04_props", gas_url, repo_root):
                if not isinstance(item, dict):
                    continue
                nm = str(item.get("name") or "").strip()
                fid = str(item.get("id") or "").strip()
                if not nm or not fid:
                    continue
                pid = normalize_prop_id(nm)
                if pid and pid not in drive_props_by_norm:
                    drive_props_by_norm[pid] = item

        for prop_id in still_missing:
            existing = by_norm.get(prop_id)
            fid = str((existing or {}).get("drive_file_id") or "").strip()
            d_name = str((existing or {}).get("drive_name") or f"{prop_id}.png").strip()
            if not fid:
                hit = drive_props_by_norm.get(prop_id)
                if hit:
                    fid = str(hit.get("id") or "").strip()
                    d_name = str(hit.get("name") or d_name).strip()
            if fid and gas_url:
                dest = asset_root / "props" / f"{prop_id}.png"
                if _download_visual_bank_safe(fid, dest, gas_url, repo_root, min_bytes=100):
                    rel_str = os.path.relpath(dest.resolve(), asset_root.resolve()).replace("\\", "/")
                    if existing is not None:
                        existing["path"] = rel_str
                        existing["source"] = "drive_04_props"
                    else:
                        entry = {"id": prop_id, "path": rel_str, "source": "drive_04_props"}
                        props_list.append(entry)
                        by_norm[prop_id] = entry
                    resolved.append(prop_id)
                    print(
                        f"🧩 [Mode 12 Prop Hydrate] Downloaded '{d_name}' from Drive 04_props -> {rel_str}",
                        flush=True,
                    )

    # Prune any unreferenced/unhydrated pending Drive prop placeholders so manifest["props"] stays clean
    props_list[:] = [
        p
        for p in props_list
        if not (
            isinstance(p, dict)
            and p.get("source") == "drive_04_props_pending"
            and not (str(p.get("path") or "").strip() and (asset_root / str(p["path"])).is_file())
        )
    ]

    return resolved


def _ensure_missing_cast_sprites(
    bible: Dict[str, Any],
    manifest: Dict[str, Any],
    asset_root: Path,
    *,
    upload_to_bank: bool = False,
) -> List[str]:
    """Ensure every character referenced by the bible (including `mom`, recurring cast, & `> CAST:`) exists on disk with female/male voice binding."""
    manifest_chars = {c["id"]: c for c in manifest.get("characters", []) if isinstance(c, dict) and c.get("id")}
    needed_specs: Dict[str, Dict[str, Any]] = {}
    all_referenced_specs: Dict[str, Dict[str, Any]] = {}

    on_screen_char_ids: set[str] = set()
    for ch in bible.get("chapters") or []:
        for sh in ch.get("shots") or []:
            for c_ref in sh.get("characters") or []:
                cid_s = str(c_ref.get("id") or "").strip().lower()
                if cid_s and cid_s != "narrator":
                    on_screen_char_ids.add(cid_s)

    for c_spec in bible.get("cast") or []:
        if isinstance(c_spec, dict) and c_spec.get("id"):
            cid = str(c_spec["id"]).strip().lower()
            spec_copy = dict(c_spec)
            spec_copy.setdefault("emotions", ["neutral"])
            all_referenced_specs[cid] = spec_copy
            if cid in on_screen_char_ids:
                needed_specs[cid] = spec_copy

    def _register_char_usage(cid: str, emo: str, *, on_screen: bool = True) -> None:
        if not cid or cid == "narrator":
            return
        c_entry = manifest_chars.get(cid)
        if cid not in all_referenced_specs:
            if c_entry:
                all_referenced_specs[cid] = {
                    "id": cid,
                    "name": str(c_entry.get("name_th") or cid),
                    "gender": str(c_entry.get("gender") or "male"),
                }
            else:
                all_referenced_specs[cid] = _infer_dynamic_cast_spec(cid, emotions=["neutral", emo])
        if not on_screen and cid not in on_screen_char_ids:
            # Voice-only off-screen speaker (e.g. news_anchor): bind voice only, never generate unused sprites
            return
        emo_info = (c_entry.get("emotions") or {}).get(emo) if c_entry else None
        rel_p = _emotion_rel_path(emo_info)
        disk_ok = bool(rel_p and (asset_root / rel_p).is_file() and (asset_root / rel_p).stat().st_size > 1000)
        if not disk_ok:
            local_candidates = (
                asset_root / "03_characters" / f"m12_{cid}_{emo}.png",
                asset_root.parent / "sprites" / "m12" / cid / f"{emo}.png",
                asset_root / "sprites" / "m12" / cid / f"{emo}.png",
            )
            found_alt = next((p for p in local_candidates if p.is_file() and p.stat().st_size > 1000), None)
            if found_alt is not None:
                rel_alt = os.path.relpath(found_alt.resolve(), asset_root.resolve()).replace("\\", "/")
                if c_entry is None:
                    spec_meta = all_referenced_specs[cid]
                    c_entry = {
                        "id": cid,
                        "name_th": str(spec_meta.get("name") or cid),
                        "role": "custom_cast",
                        "gender": str(spec_meta.get("gender") or "male"),
                        "emotions": {},
                    }
                    manifest.setdefault("characters", []).append(c_entry)
                    manifest_chars[cid] = c_entry
                c_entry.setdefault("emotions", {})[emo] = {"path": rel_alt}
            else:
                base_spec = _infer_dynamic_cast_spec(cid, emotions=["neutral", emo])
                if cid == "mom":
                    base_spec["visual_prompt"] = (
                        "warm kind Thai mother in casual home apron, gentle smile, Korean webtoon 2D paper cutout"
                    )
                if c_entry:
                    base_spec["name"] = str(c_entry.get("name_th") or base_spec["name"])
                    base_spec["gender"] = str(c_entry.get("gender") or base_spec["gender"])
                spec = needed_specs.setdefault(cid, base_spec)
                if emo not in spec["emotions"]:
                    spec["emotions"].append(emo)

    for ch in bible.get("chapters") or []:
        for sh in ch.get("shots") or []:
            for c_ref in sh.get("characters") or []:
                cid = str(c_ref.get("id") or "").strip().lower()
                emo = str(c_ref.get("emotion") or "neutral").strip().lower() or "neutral"
                _register_char_usage(cid, emo, on_screen=True)
            for ln_ref in sh.get("lines") or []:
                if not isinstance(ln_ref, dict):
                    continue
                spk = str(ln_ref.get("speaker") or "").strip().lower()
                if spk and spk != "narrator":
                    emo = str(ln_ref.get("emotion") or "neutral").strip().lower() or "neutral"
                    _register_char_usage(spk, emo, on_screen=(spk in on_screen_char_ids))

    # Always bind gender-locked voices for every recurring/extra character even if AutoCast skips or sprites exist locally
    for cid, spec in all_referenced_specs.items():
        register_dynamic_cast_voice(cid, str(spec.get("gender") or "male"), name=str(spec.get("name") or cid))

    resolved_ids: List[str] = []
    if needed_specs:
        try:
            _sc_dir = str(Path(__file__).resolve().parents[2] / "scripts")
            if _sc_dir not in sys.path:
                sys.path.insert(0, _sc_dir)
            import auto_cast_builder as _acb

            cast_res = _acb.ensure_script_cast_assets(
                list(needed_specs.values()),
                mode="12",
                manifest=manifest,
                asset_root=asset_root,
                upload_to_bank=upload_to_bank,
            )
            resolved_ids = sorted(cast_res.keys())
        except Exception as _ex:
            print(f"⚠️ [Mode 12 AutoCast] skipped: {_ex}", flush=True)

    # Last-resort Anti-Blank Guard: ensure every referenced character in manifest has an existing PNG on disk
    refreshed_chars = {c["id"]: c for c in manifest.get("characters", []) if isinstance(c, dict) and c.get("id")}
    male_fb = _emotion_rel_path(((refreshed_chars.get("ton") or {}).get("emotions") or {}).get("neutral")) or "../sprites/m12/ton/neutral.png"
    female_fb = _emotion_rel_path(((refreshed_chars.get("may") or {}).get("emotions") or {}).get("neutral")) or "../sprites/m12/may/neutral.png"
    for cid, spec in all_referenced_specs.items():
        if cid not in on_screen_char_ids:
            continue
        entry = refreshed_chars.get(cid)
        fb_rel = female_fb if str(spec.get("gender") or "male").lower() == "female" else male_fb
        if entry is None:
            entry = {
                "id": cid,
                "name_th": str(spec.get("name") or cid),
                "role": "custom_cast",
                "gender": str(spec.get("gender") or "male"),
                "emotions": {"neutral": {"path": fb_rel}},
            }
            manifest.setdefault("characters", []).append(entry)
            refreshed_chars[cid] = entry
        emos_dict = entry.setdefault("emotions", {})
        valid_self_rel = ""
        for e_info in emos_dict.values():
            rp = _emotion_rel_path(e_info)
            if rp and (asset_root / rp).is_file() and (asset_root / rp).stat().st_size > 1000:
                valid_self_rel = rp
                break
        safe_rel = valid_self_rel or fb_rel
        for emo_key in list(emos_dict.keys()) or ["neutral"]:
            rp = _emotion_rel_path(emos_dict.get(emo_key))
            if not (rp and (asset_root / rp).is_file() and (asset_root / rp).stat().st_size > 1000):
                emos_dict[emo_key] = {"path": safe_rel}
        if "neutral" not in emos_dict:
            emos_dict["neutral"] = {"path": safe_rel}

    return resolved_ids


def _merge_director_metadata(
    bible: Dict[str, Any],
    queue_entry: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Merge optional L:Q Story_Queue columns (`Director_Style`, `Voice_Mode`, `FLUX_Insert_Budget`,
    `Camera_Pace_Sec`, `Director_Notes`, `Repair_Shots`) into `bible` while giving explicit
    `script.md` header values precedence. Guarantees backward-compatible defaults.
    """
    q = queue_entry if isinstance(queue_entry, dict) else {}

    def _pick(key: str, default: Any) -> Any:
        b_val = bible.get(key)
        if b_val not in (None, "", []):
            return b_val
        q_val = q.get(key)
        if q_val not in (None, "", []):
            return q_val
        return default

    director_style = str(_pick("director_style", "LHOPLAY_HYBRID")).strip().upper() or "LHOPLAY_HYBRID"
    voice_mode = str(_pick("voice_mode", DEFAULT_VOICE_MODE)).strip().upper() or DEFAULT_VOICE_MODE
    try:
        flux_budget = max(0, min(12, int(float(_pick("flux_insert_budget", 4)))))
    except (TypeError, ValueError):
        flux_budget = 4
    try:
        cam_pace = max(2.5, min(8.0, float(_pick("camera_pace_sec", 4.0))))
    except (TypeError, ValueError):
        cam_pace = 4.0
    director_notes = str(_pick("director_notes", "")).strip()
    repair_shots = parse_repair_shots(bible.get("repair_shots")) or parse_repair_shots(q.get("repair_shots"))

    bible["director_style"] = director_style
    bible["voice_mode"] = voice_mode
    bible["flux_insert_budget"] = flux_budget
    bible["camera_pace_sec"] = cam_pace
    if director_notes:
        bible["director_notes"] = director_notes
    if repair_shots:
        bible["repair_shots"] = repair_shots
    return bible


def run_pipeline(
    mode: str = "auto_full",
    topic: str = "",
    target_minutes: Any = "AUTO_FROM_SHEET",
    watermark_handle: str = "@mititamnan",
    output_dir: str = "output/mode12_cutout_drama",
    script_path: str = "",
    manifest_path: str = str(DEFAULT_MANIFEST_PATH),
    deliver: bool = False,
    drive_subfolder: str = DRIVE_SUBFOLDER_DEFAULT,
    fps: int = FPS,
    max_workers: Optional[int] = None,
    use_queue: bool = True,
    episode_id: str = "",
    custom_episode_id: str = "",
    series_slot: str = "AUTO_NEXT",
    ep_no: str = "AUTO_NEXT",
    only_shots: str = "",
) -> Dict[str, Any]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    m_path = Path(manifest_path)
    manifest = load_manifest(m_path)
    asset_root = m_path.parent
    queue_entry: Optional[Dict[str, Any]] = None
    eff_mode = str(mode or "auto_full").strip().lower()
    raw_topic = str(topic or "").strip()
    eff_topic = raw_topic or DEFAULT_TOPIC
    selection = resolve_episode_selection(
        series_slot=series_slot,
        ep_no=ep_no,
        episode_id=episode_id,
        custom_episode_id=custom_episode_id,
        script_path=script_path,
    )
    eff_script_path = str(selection["script_path"] or "").strip()
    eff_episode_id = str(selection["episode_id"] or "").strip()
    eff_candidates: List[str] = list(selection["candidate_episode_ids"] or [])
    eff_slot = str(selection["series_slot"] or "").strip()
    eff_ep_no = str(selection["ep_no"] or "").strip()
    is_explicit_target = bool(selection["is_explicit"])
    resolved_minutes = resolve_target_minutes(target_minutes, mode=eff_mode)

    def _fetch_selected_story() -> Optional[Dict[str, Any]]:
        if eff_candidates:
            return fetch_next_ready_story(
                episode_id=eff_candidates[0] if len(eff_candidates) == 1 else "",
                series_slot=eff_slot,
                ep_no=eff_ep_no,
                candidate_episode_ids=eff_candidates,
            )
        return fetch_next_ready_story(
            episode_id=eff_episode_id,
            series_slot=eff_slot,
            ep_no=eff_ep_no,
        )

    def _target_label() -> str:
        if eff_candidates:
            return ", ".join(eff_candidates)
        if eff_episode_id:
            return eff_episode_id
        if eff_slot:
            return f"series_slot={eff_slot}"
        return "AUTO_NEXT"

    if eff_mode == "render_from_script":
        candidate = Path(eff_script_path) if eff_script_path else (out / "script.md")
        loaded_from_queue = False
        if not candidate.exists():
            alt = out / "story_bible.json"
            if not eff_script_path and alt.exists():
                candidate = alt
            elif not eff_script_path and use_queue:
                queue_entry = _fetch_selected_story()
                if queue_entry and queue_entry.get("script_md"):
                    _preregister_drive_backgrounds(manifest, asset_root)
                    _preregister_drive_props(manifest, asset_root)
                    bible = parse_script_markdown(queue_entry["script_md"], manifest=manifest)
                    if queue_entry.get("ep_id"):
                        bible["episode_id"] = queue_entry["ep_id"]
                    resolved_minutes = resolve_target_minutes(
                        target_minutes,
                        mode=eff_mode,
                        queue_target_minutes=queue_entry.get("target_minutes"),
                    )
                    bible["target_minutes"] = resolved_minutes
                    bible_path, md_path = write_story_artifacts(bible, out)
                    loaded_from_queue = True
                    print(
                        f"🎬 [Mode 12 Render From Script] Fetched REAL Drive script {queue_entry['ep_id']} "
                        f"because local '{candidate}' was absent "
                        f"({bible['title']} | {resolved_minutes} min | {bible['total_chapters']} ch | "
                        f"{bible['total_shots']} shots | {bible['total_thai_chars']} chars)",
                        flush=True,
                    )
                else:
                    raise FileNotFoundError(f"Script or story bible not found: {candidate}")
            else:
                raise FileNotFoundError(f"Script or story bible not found: {candidate}")
        if not loaded_from_queue:
            if candidate.suffix.lower() != ".json":
                _preregister_drive_backgrounds(manifest, asset_root)
                _preregister_drive_props(manifest, asset_root)
                bible = parse_script_markdown(candidate.read_text(encoding="utf-8"), manifest=manifest)
            else:
                bible = load_script_or_bible(candidate, manifest_path=m_path)
            if str(target_minutes or "").strip().upper() in ("", "AUTO_FROM_SHEET") and bible.get("target_minutes"):
                resolved_minutes = max(1, int(bible["target_minutes"]))
            bible_path, md_path = write_story_artifacts(bible, out)
    elif eff_mode == "custom_topic":
        resolved_minutes = resolve_target_minutes(target_minutes, mode="custom_topic")
        bible = generate_story_bible(topic=eff_topic, target_minutes=resolved_minutes, manifest_path=m_path)
        bible_path, md_path = write_story_artifacts(bible, out)
        print(
            f"✨ [Mode 12 Custom Topic] Generated '{eff_topic}' ({resolved_minutes} min | "
            f"{bible['total_chapters']} ch | {bible['total_shots']} shots | {bible['total_thai_chars']} chars)",
            flush=True,
        )
    elif eff_mode == "idea_intake":
        intake_source = "custom_idea"
        if raw_topic:
            resolved_minutes = resolve_target_minutes(target_minutes, mode="idea_intake")
            bible = generate_story_bible(topic=raw_topic, target_minutes=resolved_minutes, manifest_path=m_path)
        elif eff_script_path:
            intake_source = "local_script"
            sp = Path(eff_script_path)
            if sp.suffix.lower() != ".json":
                _preregister_drive_backgrounds(manifest, asset_root)
                _preregister_drive_props(manifest, asset_root)
                bible = parse_script_markdown(sp.read_text(encoding="utf-8"), manifest=manifest)
            else:
                bible = load_script_or_bible(sp, manifest_path=m_path)
            if str(target_minutes or "").strip().upper() in ("", "AUTO_FROM_SHEET") and bible.get("target_minutes"):
                resolved_minutes = max(1, int(bible["target_minutes"]))
            bible["target_minutes"] = resolved_minutes
        else:
            if use_queue:
                queue_entry = _fetch_selected_story()
            if queue_entry and queue_entry.get("script_md"):
                intake_source = "drive_queue"
                _preregister_drive_backgrounds(manifest, asset_root)
                _preregister_drive_props(manifest, asset_root)
                bible = parse_script_markdown(queue_entry["script_md"], manifest=manifest)
                if queue_entry.get("ep_id"):
                    bible["episode_id"] = queue_entry["ep_id"]
                resolved_minutes = resolve_target_minutes(
                    target_minutes,
                    mode="idea_intake",
                    queue_target_minutes=queue_entry.get("target_minutes"),
                )
                bible["target_minutes"] = resolved_minutes
            elif is_explicit_target and use_queue:
                raise RuntimeError(
                    f"❌ [Mode 12 Idea Intake] Requested target ({_target_label()}) could not be loaded from Google Drive/Sheet."
                )
            else:
                intake_source = "default_draft"
                resolved_minutes = resolve_target_minutes(target_minutes, mode="idea_intake")
                bible = generate_story_bible(topic=eff_topic, target_minutes=resolved_minutes, manifest_path=m_path)
        _merge_director_metadata(bible, queue_entry)
        bible_path, md_path = write_story_artifacts(bible, out)
        slug_seed = f"{queue_entry['ep_id']}_{bible['title']}" if (queue_entry and queue_entry.get("ep_id")) else bible["title"]
        slug = make_safe_slug(slug_seed)
        summary: Dict[str, Any] = {
            "mode": eff_mode,
            "intake_source": intake_source,
            "title": bible["title"],
            "slug": slug,
            "target_minutes": int(resolved_minutes),
            "watermark_handle": watermark_handle,
            "story_bible_json": str(bible_path),
            "script_md": str(md_path),
            "total_chapters": bible["total_chapters"],
            "total_shots": bible["total_shots"],
            "total_thai_chars": bible["total_thai_chars"],
            "director_style": bible.get("director_style", "LHOPLAY_HYBRID"),
            "voice_mode": bible.get("voice_mode", DEFAULT_VOICE_MODE),
        }
        if queue_entry:
            summary["queue_entry"] = {
                "ep_id": queue_entry.get("ep_id", ""),
                "source": queue_entry.get("source", ""),
                "row_index": queue_entry.get("row_index", 2),
                "script_link": queue_entry.get("script_link", ""),
            }
        print(
            f"💡 [Mode 12 Idea Intake] Staged ({intake_source}): {bible['title']} "
            f"({bible['total_chapters']} ch | {bible['total_shots']} shots | {bible['total_thai_chars']} chars) -> {md_path}",
            flush=True,
        )
        if deliver:
            summary["delivery"] = deliver_mode12_outputs(summary, drive_subfolder=drive_subfolder)
        (out / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return summary
    else:
        if eff_script_path and Path(eff_script_path).exists():
            sp = Path(eff_script_path)
            if sp.suffix.lower() != ".json":
                _preregister_drive_backgrounds(manifest, asset_root)
                _preregister_drive_props(manifest, asset_root)
                bible = parse_script_markdown(sp.read_text(encoding="utf-8"), manifest=manifest)
            else:
                bible = load_script_or_bible(sp, manifest_path=m_path)
            if str(target_minutes or "").strip().upper() in ("", "AUTO_FROM_SHEET") and bible.get("target_minutes"):
                resolved_minutes = max(1, int(bible["target_minutes"]))
            bible["target_minutes"] = resolved_minutes
            bible_path, md_path = write_story_artifacts(bible, out)
        else:
            if eff_mode == "auto_full" and use_queue and not eff_script_path:
                queue_entry = _fetch_selected_story()
            if queue_entry and queue_entry.get("script_md"):
                _preregister_drive_backgrounds(manifest, asset_root)
                _preregister_drive_props(manifest, asset_root)
                bible = parse_script_markdown(queue_entry["script_md"], manifest=manifest)
                if queue_entry.get("ep_id"):
                    bible["episode_id"] = queue_entry["ep_id"]
                resolved_minutes = resolve_target_minutes(
                    target_minutes,
                    mode=eff_mode,
                    queue_target_minutes=queue_entry.get("target_minutes"),
                )
                bible["target_minutes"] = resolved_minutes
                bible_path, md_path = write_story_artifacts(bible, out)
                print(
                    f"🎬 [Mode 12 Queue Render] Using REAL Drive script {queue_entry['ep_id']} "
                    f"({bible['title']} | {resolved_minutes} min | {bible['total_chapters']} ch | "
                    f"{bible['total_shots']} shots | {bible['total_thai_chars']} chars)",
                    flush=True,
                )
            elif is_explicit_target and eff_mode == "auto_full" and use_queue and not eff_script_path:
                raise RuntimeError(
                    f"❌ [Mode 12 Story Queue] Requested target ({_target_label()}) could not be loaded from Google Drive/Sheet "
                    f"(check `AFS_Visual_Bank/01_mode12_scripts/`, `story_queue.json`, or `Mode12_Story_Queue`). "
                    f"Refusing to fall back to StoryWriter."
                )
            else:
                resolved_minutes = resolve_target_minutes(target_minutes, mode=eff_mode)
                bible = generate_story_bible(topic=eff_topic, target_minutes=resolved_minutes, manifest_path=m_path)
                bible_path, md_path = write_story_artifacts(bible, out)

    _merge_director_metadata(bible, queue_entry)
    effective_only_shots = (
        parse_repair_shots(only_shots)
        or parse_repair_shots(bible.get("repair_shots"))
        or parse_repair_shots((queue_entry or {}).get("repair_shots"))
    )
    eff_voice_mode = str(bible.get("voice_mode") or DEFAULT_VOICE_MODE).strip().upper() or DEFAULT_VOICE_MODE

    slug_seed = f"{queue_entry['ep_id']}_{bible['title']}" if (queue_entry and queue_entry.get("ep_id")) else bible["title"]
    slug = make_safe_slug(slug_seed)
    summary = {
        "mode": eff_mode,
        "title": bible["title"],
        "slug": slug,
        "target_minutes": int(resolved_minutes),
        "watermark_handle": watermark_handle,
        "story_bible_json": str(bible_path),
        "script_md": str(md_path),
        "total_chapters": bible["total_chapters"],
        "total_shots": bible["total_shots"],
        "total_thai_chars": bible["total_thai_chars"],
        "director_style": bible.get("director_style", "LHOPLAY_HYBRID"),
        "voice_mode": eff_voice_mode,
        "flux_insert_budget": int(bible.get("flux_insert_budget", 4)),
        "camera_pace_sec": float(bible.get("camera_pace_sec", 4.0)),
        "only_shots": effective_only_shots,
    }
    if queue_entry:
        summary["queue_entry"] = {
            "ep_id": queue_entry.get("ep_id", ""),
            "source": queue_entry.get("source", ""),
            "row_index": queue_entry.get("row_index", 2),
            "script_link": queue_entry.get("script_link", ""),
        }

    if eff_mode == "script_only":
        print(
            f"📝 [Mode 12] script_only complete: {bible['total_chapters']} chapters, "
            f"{bible['total_shots']} shots, {bible['total_thai_chars']} Thai chars -> {md_path}",
            flush=True,
        )
        if deliver:
            summary["delivery"] = deliver_mode12_outputs(summary, drive_subfolder=drive_subfolder)
        (out / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return summary

    # Hydrate Drive `02_backgrounds_16x9` / `02_backgrounds` & semantic local fallbacks
    resolved_bgs = _ensure_missing_backgrounds(bible, manifest, asset_root)
    if resolved_bgs:
        summary["hydrated_backgrounds"] = resolved_bgs
        print(f"🖼️ [Mode 12 BG Hydrate] Resolved {len(resolved_bgs)} background(s): {', '.join(resolved_bgs)}", flush=True)

    # Hydrate ONLY referenced transparent PNG props from Drive `04_props/`
    resolved_props = _ensure_missing_props(bible, manifest, asset_root)
    if resolved_props:
        summary["hydrated_props"] = resolved_props
        print(f"🧩 [Mode 12 Prop Hydrate] Resolved {len(resolved_props)} prop(s): {', '.join(resolved_props)}", flush=True)

    # Auto-resolve / auto-cutout any custom `> CAST:` or recurring/extra characters and register gender-locked voices
    resolved_cast = _ensure_missing_cast_sprites(bible, manifest, asset_root, upload_to_bank=deliver)
    if resolved_cast:
        summary["custom_cast"] = resolved_cast
        print(f"🎭 [Mode 12 AutoCast] Resolved {len(resolved_cast)} character(s): {', '.join(resolved_cast)}", flush=True)

    # 1 Free-First Gemini LLM Visual Director pass per episode (deterministic offline fallback if offline/no keys)
    visual_plan_path = out / "visual_plan.json"
    script_md_text = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    visual_plan = plan_episode_visuals(
        bible=bible,
        manifest=manifest,
        asset_root=asset_root,
        script_md=script_md_text,
        use_llm=True,
        output_path=visual_plan_path,
    )
    # Hydrate free Cloudflare FLUX 16:9 B-roll inserts (USE_PAID_IMAGE=false strictly, graceful fallback to prop_badge_side)
    flux_broll_res = hydrate_flux_insert_broll(
        visual_plan=visual_plan,
        bible=bible,
        manifest=manifest,
        asset_root=asset_root,
        output_dir=out,
    )
    summary["visual_plan_json"] = str(visual_plan_path)
    summary["visual_plan_source"] = str(visual_plan.get("source") or "offline_heuristic")
    summary["flux_broll"] = flux_broll_res

    # Audio synthesis + chapter mixing (with fast-path reuse of untouched chapter WAVs during `--only-shots` repair)
    audio_work = out / "_audio_work"
    timelines_path = out / "chapter_timelines.json"
    cached_timelines_by_id: Dict[int, Dict[str, Any]] = {}
    if effective_only_shots and timelines_path.is_file():
        try:
            raw_cached = json.loads(timelines_path.read_text(encoding="utf-8"))
            if isinstance(raw_cached, list):
                for item in raw_cached:
                    if isinstance(item, dict) and item.get("chapter_id") is not None:
                        wav_p = Path(str(item.get("audio_wav") or ""))
                        if wav_p.is_file() and wav_p.stat().st_size > 44:
                            cached_timelines_by_id[int(item["chapter_id"])] = item
        except Exception:
            cached_timelines_by_id = {}
        # Also pull any previously hydrated manifest assets from `_shot_cache/resolved_manifest.json`
        cached_rm = load_resolved_manifest(out / SHOT_CACHE_DIRNAME)
        if cached_rm and isinstance(cached_rm.get("manifest"), dict):
            existing_bg_ids = {str(b.get("id")) for b in manifest.get("backgrounds", []) if isinstance(b, dict)}
            for b in cached_rm["manifest"].get("backgrounds", []) or []:
                if isinstance(b, dict) and b.get("id") and str(b["id"]) not in existing_bg_ids:
                    rel_b = str(b.get("path") or "").strip()
                    if rel_b and (asset_root / rel_b).is_file():
                        manifest.setdefault("backgrounds", []).append(b)
                        existing_bg_ids.add(str(b["id"]))

    chapter_timelines: List[Dict[str, Any]] = []
    reused_audio_chapters: List[int] = []
    for ch in bible["chapters"]:
        ch_id = int(ch["chapter_id"])
        cached_ch = cached_timelines_by_id.get(ch_id) if effective_only_shots else None
        if cached_ch is not None:
            print(
                f"⚡ [Mode 12 Shot Repair] Reusing cached Chapter {ch_id} audio WAV (0 TTS calls) -> {Path(cached_ch['audio_wav']).name}",
                flush=True,
            )
            chapter_timelines.append(cached_ch)
            reused_audio_chapters.append(ch_id)
            continue
        print(
            f"🎙️ [Mode 12] Mixing Chapter {ch_id}/{len(bible['chapters'])} (voice_mode={eff_voice_mode}): {ch['title']}",
            flush=True,
        )
        ch_tl = mix_chapter_audio(
            ch,
            work_dir=audio_work,
            allow_offline_fallback=(not deliver),
            voice_mode=eff_voice_mode,
        )
        chapter_timelines.append(ch_tl)

    if reused_audio_chapters:
        summary["reused_audio_chapters"] = reused_audio_chapters

    timelines_path.write_text(json.dumps(chapter_timelines, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary["chapter_timelines_json"] = str(timelines_path)
    all_tts_engines = sorted({e for ch in chapter_timelines for e in (ch.get("tts_engines") or [])})
    summary["tts_engines"] = all_tts_engines
    voice_report = assert_episode_voice_consistency(chapter_timelines)
    summary["voice_consistency"] = voice_report
    all_sfx = [ev["sfx"] for ch in chapter_timelines for ev in (ch.get("sfx_events") or []) if isinstance(ev, dict) and ev.get("sfx")]
    summary["sfx_fired"] = all_sfx
    print(f"🔊 [Mode 12] TTS engines verified (single-engine OK): {', '.join(all_tts_engines) or 'none'} | SFX fired: {len(all_sfx)}", flush=True)

    # Playwright 1920x1080 render (default 15fps + shot-level cache + selective repair) + lossless chapter concat
    ep_tag = (
        f"DAY {queue_entry['day_no']}"
        if (queue_entry and queue_entry.get("day_no"))
        else "EP.1"
    )
    render_res = render_all_chapters(
        chapter_timelines=chapter_timelines,
        manifest=manifest,
        asset_root=asset_root,
        output_dir=out,
        slug=slug,
        title=bible["title"],
        watermark_handle=watermark_handle,
        fps=fps,
        target_minutes=int(resolved_minutes),
        episode_tag=ep_tag,
        visual_plan=visual_plan,
        max_workers=max_workers,
        only_shots=effective_only_shots or None,
    )
    summary.update(render_res)

    if deliver:
        summary["delivery"] = deliver_mode12_outputs(summary, drive_subfolder=drive_subfolder)

    if queue_entry:
        drive_video_url = str(((summary.get("delivery") or {}).get("drive_links") or {}).get("video") or "")
        q_ok = mark_story_rendered(queue_entry, drive_url=drive_video_url, status="RENDERED")
        summary["queue_status_updated"] = q_ok

    (out / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"✅ [Mode 12] Finished: {summary['final_mp4']} ({summary['duration_sec']:.1f}s)", flush=True)
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Mode 12 — 2.5D Paper-Cutout Long-form 16:9 Thai Drama Engine")
    p.add_argument(
        "--mode",
        choices=VALID_PIPELINE_MODES,
        default="auto_full",
        help="Execution mode (auto_full | idea_intake | custom_topic | script_only | render_from_script)",
    )
    p.add_argument("--topic", default="", help="Custom drama topic in Thai (used for custom_topic / idea_intake)")
    p.add_argument(
        "--target_minutes",
        type=str,
        default="AUTO_FROM_SHEET",
        help="Target duration in minutes ('AUTO_FROM_SHEET' or integer such as 1, 8, 15, 25, 40)",
    )
    p.add_argument("--watermark_handle", default="@mititamnan", help="Subtle top-right watermark handle")
    p.add_argument("--output_dir", default="output/mode12_cutout_drama", help="Output directory")
    p.add_argument("--script_path", default="", help="Path to existing/edited script.md or story_bible.json (for render_from_script)")
    p.add_argument("--manifest_path", default=str(DEFAULT_MANIFEST_PATH), help="Path to assets/cutout_drama/manifest.json")
    p.add_argument("--deliver", action="store_true", help="Upload outputs to Google Drive & notify Telegram Topic 12")
    p.add_argument("--drive_subfolder", default=DRIVE_SUBFOLDER_DEFAULT, help="Google Drive destination subfolder")
    p.add_argument("--fps", type=int, default=FPS, help=f"Render FPS (default {FPS})")
    p.add_argument("--max_workers", type=int, default=None, help="Max parallel render workers (default: auto up to 4 vCPUs)")
    p.add_argument("--no_queue", action="store_true", help="Skip Mode12_Story_Queue lookup in auto_full mode")
    p.add_argument("--series_slot", default="AUTO_NEXT", help="Series slot dropdown ('AUTO_NEXT' | 'S01'..'S05' | 'ONESHOT')")
    p.add_argument("--ep_no", default="AUTO_NEXT", help="Episode number dropdown ('AUTO_NEXT' or '1'..'30')")
    p.add_argument("--episode_id", default="AUTO_NEXT", help="Legacy Episode ID ('AUTO_NEXT' or e.g. 'S01_DAY02')")
    p.add_argument("--custom_episode_id", default="", help="Optional override Episode ID or .md/.json script path")
    p.add_argument(
        "--only-shots",
        "--only_shots",
        dest="only_shots",
        default="",
        help="Optional comma-separated shot IDs to selectively re-render (e.g. 'ch02_s03,ch03_s01')",
    )
    return p


def main(argv: List[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    run_pipeline(
        mode=args.mode,
        topic=args.topic,
        target_minutes=args.target_minutes,
        watermark_handle=args.watermark_handle,
        output_dir=args.output_dir,
        script_path=args.script_path,
        manifest_path=args.manifest_path,
        deliver=args.deliver,
        drive_subfolder=args.drive_subfolder,
        fps=args.fps,
        max_workers=args.max_workers,
        use_queue=(not args.no_queue),
        episode_id=args.episode_id,
        custom_episode_id=args.custom_episode_id,
        series_slot=args.series_slot,
        ep_no=args.ep_no,
        only_shots=args.only_shots,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
