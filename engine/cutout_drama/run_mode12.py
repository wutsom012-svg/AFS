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
from typing import Any, Dict, List, Optional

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
from engine.cutout_drama.scene_renderer import FPS, _emotion_rel_path, render_all_chapters
from engine.cutout_drama.story_queue import (
    build_episode_id_candidates,
    fetch_next_ready_story,
    mark_story_rendered,
)
from engine.cutout_drama.story_writer import (
    DEFAULT_TOPIC,
    _infer_dynamic_cast_spec,
    generate_story_bible,
    load_manifest,
    load_script_or_bible,
    normalize_bg_id,
    parse_script_markdown,
    resolve_local_fallback_bg,
    write_story_artifacts,
)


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


def _ensure_missing_backgrounds(
    bible: Dict[str, Any],
    manifest: Dict[str, Any],
    asset_root: Path,
) -> List[str]:
    """
    Hydrate/resolve every background ID referenced by the episode:
    1. Already on disk via manifest -> keep.
    2. Local file under `assets/cutout_drama/backgrounds/` or `assets/backgrounds/` (`bg_<id>.*` / `<id>.*`) -> register.
    3. Drive `AFS_Visual_Bank/02_backgrounds` via `MODE12_GAS_URL` / `DHARMA_GAS_URL` -> download & register.
    4. Deterministic semantic local fallback (closest existing local BG) so rendering never blanks or crashes.
    """
    bg_list = manifest.setdefault("backgrounds", [])
    by_norm: Dict[str, Dict[str, Any]] = {}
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

    needed_ids: List[str] = []
    for ch in bible.get("chapters") or []:
        for sh in ch.get("shots") or []:
            raw_bg = str(sh.get("bg") or "").strip()
            norm_bg = normalize_bg_id(raw_bg)
            if not norm_bg:
                continue
            if norm_bg != raw_bg:
                sh["bg"] = norm_bg
            if norm_bg not in by_norm and norm_bg not in needed_ids:
                needed_ids.append(norm_bg)

    if not needed_ids:
        return []

    repo_root = Path(__file__).resolve().parents[2]
    local_dirs = [asset_root / "backgrounds", repo_root / "assets" / "backgrounds"]
    exts = (".png", ".jpg", ".jpeg", ".webp")
    resolved: List[str] = []
    still_missing: List[str] = []

    for bg_id in needed_ids:
        found_local: Optional[Path] = None
        for d in local_dirs:
            if not d.is_dir():
                continue
            for stem in (bg_id, f"bg_{bg_id}"):
                for ext in exts:
                    cand = d / f"{stem}{ext}"
                    if cand.is_file() and cand.stat().st_size > 1000:
                        found_local = cand
                        break
                if found_local:
                    break
            if found_local:
                break
        if found_local:
            rel_str = os.path.relpath(found_local.resolve(), asset_root.resolve()).replace("\\", "/")
            entry = {"id": bg_id, "path": rel_str, "source": "local_disk"}
            bg_list.append(entry)
            by_norm[bg_id] = entry
            local_valid_ids.append(bg_id)
            resolved.append(bg_id)
        else:
            still_missing.append(bg_id)

    # Hydrate remaining backgrounds from Drive `AFS_Visual_Bank/02_backgrounds`
    if still_missing:
        gas_url = _effective_mode12_gas_url()
        drive_items: List[Dict[str, Any]] = []
        if gas_url:
            prev_dharma = os.environ.get("DHARMA_GAS_URL")
            try:
                _sc_dir = str(repo_root / "scripts")
                if _sc_dir not in sys.path:
                    sys.path.insert(0, _sc_dir)
                if not (prev_dharma or "").strip():
                    os.environ["DHARMA_GAS_URL"] = gas_url
                import dharma_drive_sync as dds

                drive_items = dds.list_visual_bank_images("02_backgrounds")
            except Exception as ex:
                print(f"⚠️ [Mode 12 BG Hydrate] Drive list 02_backgrounds skipped: {str(ex)[:90]}", flush=True)
            finally:
                if not (prev_dharma or "").strip():
                    if prev_dharma is None:
                        os.environ.pop("DHARMA_GAS_URL", None)
                    else:
                        os.environ["DHARMA_GAS_URL"] = prev_dharma

        drive_by_norm: Dict[str, Dict[str, Any]] = {}
        for item in drive_items:
            nm = str(item.get("name") or "").strip()
            if not nm or not item.get("id"):
                continue
            stem_norm = normalize_bg_id(Path(nm).stem)
            if stem_norm and stem_norm not in drive_by_norm:
                drive_by_norm[stem_norm] = item

        unresolved: List[str] = []
        for bg_id in still_missing:
            hit = drive_by_norm.get(bg_id)
            if hit and gas_url:
                ext = Path(str(hit["name"])).suffix.lower()
                if ext not in exts:
                    ext = ".jpg"
                dest = asset_root / "backgrounds" / f"{bg_id}{ext}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                prev_dharma = os.environ.get("DHARMA_GAS_URL")
                try:
                    if not (prev_dharma or "").strip():
                        os.environ["DHARMA_GAS_URL"] = gas_url
                    import dharma_drive_sync as dds

                    if dds.download_visual_bank_image(str(hit["id"]), dest) and dest.is_file() and dest.stat().st_size > 1000:
                        rel_str = os.path.relpath(dest.resolve(), asset_root.resolve()).replace("\\", "/")
                        entry = {"id": bg_id, "path": rel_str, "source": "drive_02_backgrounds"}
                        bg_list.append(entry)
                        by_norm[bg_id] = entry
                        local_valid_ids.append(bg_id)
                        resolved.append(bg_id)
                        print(f"🖼️ [Mode 12 BG Hydrate] Downloaded '{hit['name']}' from Drive 02_backgrounds -> {rel_str}", flush=True)
                        continue
                except Exception as ex:
                    print(f"⚠️ [Mode 12 BG Hydrate] Download '{bg_id}' failed: {str(ex)[:90]}", flush=True)
                finally:
                    if not (prev_dharma or "").strip():
                        if prev_dharma is None:
                            os.environ.pop("DHARMA_GAS_URL", None)
                        else:
                            os.environ["DHARMA_GAS_URL"] = prev_dharma
            unresolved.append(bg_id)

        # Deterministic semantic local fallback for any BG not present in Drive or offline
        for bg_id in unresolved:
            fb_id = resolve_local_fallback_bg(bg_id, local_valid_ids)
            fb_entry = by_norm.get(normalize_bg_id(fb_id))
            if fb_entry and fb_entry.get("path"):
                alias_entry = {"id": bg_id, "path": fb_entry["path"], "source": f"fallback:{fb_id}"}
                bg_list.append(alias_entry)
                by_norm[bg_id] = alias_entry
                resolved.append(f"{bg_id}->{fb_id}")
                print(f"⚠️ [Mode 12 BG Hydrate] '{bg_id}' unavailable in Drive 02_backgrounds -> local fallback '{fb_id}'", flush=True)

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

    for c_spec in bible.get("cast") or []:
        if isinstance(c_spec, dict) and c_spec.get("id"):
            cid = str(c_spec["id"]).strip().lower()
            spec_copy = dict(c_spec)
            spec_copy.setdefault("emotions", ["neutral"])
            needed_specs[cid] = spec_copy
            all_referenced_specs[cid] = spec_copy

    def _register_char_usage(cid: str, emo: str) -> None:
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
        emo_info = (c_entry.get("emotions") or {}).get(emo) if c_entry else None
        rel_p = _emotion_rel_path(emo_info)
        disk_ok = bool(rel_p and (asset_root / rel_p).is_file() and (asset_root / rel_p).stat().st_size > 1000)
        if not disk_ok:
            alt_p = asset_root.parent / "sprites" / "m12" / cid / f"{emo}.png"
            if not (alt_p.is_file() and alt_p.stat().st_size > 1000):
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
                _register_char_usage(cid, emo)
            for ln_ref in sh.get("lines") or []:
                if not isinstance(ln_ref, dict):
                    continue
                spk = str(ln_ref.get("speaker") or "").strip().lower()
                if spk and spk != "narrator":
                    emo = str(ln_ref.get("emotion") or "neutral").strip().lower() or "neutral"
                    _register_char_usage(spk, emo)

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
    use_queue: bool = True,
    episode_id: str = "",
    custom_episode_id: str = "",
    series_slot: str = "AUTO_NEXT",
    ep_no: str = "AUTO_NEXT",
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
        if not candidate.exists():
            alt = out / "story_bible.json"
            if alt.exists():
                candidate = alt
            else:
                raise FileNotFoundError(f"Script or story bible not found: {candidate}")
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
            bible = load_script_or_bible(Path(eff_script_path), manifest_path=m_path)
            if str(target_minutes or "").strip().upper() in ("", "AUTO_FROM_SHEET") and bible.get("target_minutes"):
                resolved_minutes = max(1, int(bible["target_minutes"]))
            bible["target_minutes"] = resolved_minutes
        else:
            if use_queue:
                queue_entry = _fetch_selected_story()
            if queue_entry and queue_entry.get("script_md"):
                intake_source = "drive_queue"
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
            bible = load_script_or_bible(Path(eff_script_path), manifest_path=m_path)
            if str(target_minutes or "").strip().upper() in ("", "AUTO_FROM_SHEET") and bible.get("target_minutes"):
                resolved_minutes = max(1, int(bible["target_minutes"]))
            bible["target_minutes"] = resolved_minutes
            bible_path, md_path = write_story_artifacts(bible, out)
        else:
            if eff_mode == "auto_full" and use_queue and not eff_script_path:
                queue_entry = _fetch_selected_story()
            if queue_entry and queue_entry.get("script_md"):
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

    # Hydrate Drive `02_backgrounds` (e.g. `cafe_day` / `bg_cafe_day.jpg`) & semantic local fallbacks
    resolved_bgs = _ensure_missing_backgrounds(bible, manifest, asset_root)
    if resolved_bgs:
        summary["hydrated_backgrounds"] = resolved_bgs
        print(f"🖼️ [Mode 12 BG Hydrate] Resolved {len(resolved_bgs)} background(s): {', '.join(resolved_bgs)}", flush=True)

    # Auto-resolve / auto-cutout any custom `> CAST:` or recurring/extra characters and register gender-locked voices
    resolved_cast = _ensure_missing_cast_sprites(bible, manifest, asset_root, upload_to_bank=deliver)
    if resolved_cast:
        summary["custom_cast"] = resolved_cast
        print(f"🎭 [Mode 12 AutoCast] Resolved {len(resolved_cast)} character(s): {', '.join(resolved_cast)}", flush=True)

    # Audio synthesis + chapter mixing (hard QC block when delivering live)
    audio_work = out / "_audio_work"
    chapter_timelines: List[Dict[str, Any]] = []
    for ch in bible["chapters"]:
        print(f"🎙️ [Mode 12] Mixing Chapter {ch['chapter_id']}/{len(bible['chapters'])}: {ch['title']}", flush=True)
        ch_tl = mix_chapter_audio(ch, work_dir=audio_work, allow_offline_fallback=(not deliver))
        chapter_timelines.append(ch_tl)

    timelines_path = out / "chapter_timelines.json"
    timelines_path.write_text(json.dumps(chapter_timelines, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary["chapter_timelines_json"] = str(timelines_path)
    all_tts_engines = sorted({e for ch in chapter_timelines for e in (ch.get("tts_engines") or [])})
    summary["tts_engines"] = all_tts_engines
    voice_report = assert_episode_voice_consistency(chapter_timelines)
    summary["voice_consistency"] = voice_report
    all_sfx = [ev["sfx"] for ch in chapter_timelines for ev in (ch.get("sfx_events") or []) if isinstance(ev, dict) and ev.get("sfx")]
    summary["sfx_fired"] = all_sfx
    print(f"🔊 [Mode 12] TTS engines verified (single-engine OK): {', '.join(all_tts_engines) or 'none'} | SFX fired: {len(all_sfx)}", flush=True)

    # Playwright 24fps 1920x1080 render + lossless chapter concat + 16:9 thumbnail + YouTube meta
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
    p.add_argument("--fps", type=int, default=FPS, help="Render FPS (default 24)")
    p.add_argument("--no_queue", action="store_true", help="Skip Mode12_Story_Queue lookup in auto_full mode")
    p.add_argument("--series_slot", default="AUTO_NEXT", help="Series slot dropdown ('AUTO_NEXT' | 'S01'..'S05' | 'ONESHOT')")
    p.add_argument("--ep_no", default="AUTO_NEXT", help="Episode number dropdown ('AUTO_NEXT' or '1'..'30')")
    p.add_argument("--episode_id", default="AUTO_NEXT", help="Legacy Episode ID ('AUTO_NEXT' or e.g. 'S01_DAY02')")
    p.add_argument("--custom_episode_id", default="", help="Optional override Episode ID or .md/.json script path")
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
        use_queue=(not args.no_queue),
        episode_id=args.episode_id,
        custom_episode_id=args.custom_episode_id,
        series_slot=args.series_slot,
        ep_no=args.ep_no,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
