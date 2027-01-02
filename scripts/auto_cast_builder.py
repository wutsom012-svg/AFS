#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-Character & Auto-Cutout Builder for `> CAST:` Directives (Modes 06, 07, 12).

Parses optional `> CAST: {"id": "...", "name": "...", "gender": "male|female", "visual_prompt": "...", "emotions": [...]}`
lines in `script.md` (or `cast` lists in JSON scripts).

Whenever a script references a character ID not yet available locally or in `AFS_Visual_Bank`:
1. Generates the character sprite via Cloudflare FLUX (`use_paid_image=false`, $0) matching the mode's 2D style.
2. Auto-removes the background to a clean transparent PNG cutout with a crisp 3px white sticker outline.
3. Saves locally and uploads to `AFS_Visual_Bank` using clean per-mode naming (`m12_<char>_<expr>.png`, `m06_*`, `m07_*`).
4. Automatically binds a gender-appropriate male/female TTS voice so invented characters never get the wrong gender voice.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from PIL import Image

_SCRIPTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPTS_DIR.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import drive_asset_bank as dab  # noqa: E402

MALE_GEMINI_VOICES: Tuple[str, ...] = ("Fenrir", "Orus", "Charon", "Puck")
FEMALE_GEMINI_VOICES: Tuple[str, ...] = ("Aoede", "Leda", "Kore")

_SLOP_WORDS_RE = re.compile(
    r"\b(?:8k|4k|masterpiece|ultra\s+detailed|best\s+quality|photorealistic|hyperrealistic|trending\s+on\s+artstation)\b",
    re.IGNORECASE,
)

_EMOTION_PROMPTS: Dict[str, str] = {
    "neutral": "calm natural expression, looking slightly toward viewer, relaxed posture",
    "talk": "lively speaking expression with open mouth and friendly gesturing hand",
    "happy": "bright cheerful smile, joyful sparkling eyes, upbeat hand gesture",
    "shock": "wide shocked eyes, surprised open mouth, dramatic startled expression",
    "angry": "furrowed eyebrows, intense annoyed expression, clenched fist",
    "sad": "downcast gentle eyes, worried melancholic expression",
    "smirk": "confident playful smirk, raised eyebrow, arms crossed",
    "determined": "focused determined eyes, confident resolute expression",
    "thinking": "hand near chin, curious thoughtful expression",
}

_MODE_STYLE_PREFIX: Dict[str, str] = {
    "m06": (
        "Warm Thai 2D storybook cartoon character illustration, waist-up portrait, "
        "clean dark ink outlines, soft warm cel shading, crisp studio silhouette"
    ),
    "m07": (
        "Expressive Thai Shadian 2D comedy cartoon character illustration, waist-up portrait, "
        "bold clean ink outlines, vibrant flat cel shading, lively comic energy"
    ),
    "m12": (
        "Thai 2D webtoon manhwa paper-cutout anime character illustration, waist-up portrait, "
        "crisp dark ink outlines, clean cel shading, expressive anime face"
    ),
}


def normalize_char_id(raw_id: str) -> str:
    s = re.sub(r"[^a-z0-9_]+", "_", str(raw_id or "").strip().lower()).strip("_")
    s = re.sub(r"^m(?:06|07|12)_", "", s)
    return s


def normalize_gender(raw_gender: str) -> str:
    g = str(raw_gender or "").strip().lower()
    if g in ("female", "f", "woman", "girl", "หญิง", "ผู้หญิง"):
        return "female"
    return "male"


def normalize_cast_spec(raw: Dict[str, Any], *, mode: str = "12") -> Optional[Dict[str, Any]]:
    """Validate and normalize a single `> CAST:` dictionary."""
    if not isinstance(raw, dict):
        return None
    cid = normalize_char_id(str(raw.get("id") or raw.get("char_id") or ""))
    if not cid:
        return None
    gender = normalize_gender(str(raw.get("gender") or "male"))
    name = str(raw.get("name") or cid).strip() or cid
    visual_prompt = str(raw.get("visual_prompt") or raw.get("prompt") or "").strip()
    visual_prompt = _SLOP_WORDS_RE.sub("", visual_prompt)
    visual_prompt = re.sub(r"\s{2,}", " ", visual_prompt).strip(" ,")
    if not visual_prompt:
        if gender == "female":
            visual_prompt = f"young Thai woman named {cid}, modern casual outfit, expressive face"
        else:
            visual_prompt = f"young Thai man named {cid}, modern casual outfit, expressive face"

    raw_emos = raw.get("emotions")
    emotions: List[str] = []
    if isinstance(raw_emos, (list, tuple)):
        for e in raw_emos:
            ec = re.sub(r"[^a-z0-9_]+", "_", str(e or "").strip().lower()).strip("_")
            if ec and ec not in emotions:
                emotions.append(ec)
    if "neutral" not in emotions:
        emotions.insert(0, "neutral")
    mode_pfx = dab.normalize_mode_cutout_prefix(mode) or "m12"
    if mode_pfx in ("m06", "m07") and "talk" not in emotions:
        emotions.append("talk")

    return {
        "id": cid,
        "name": name,
        "gender": gender,
        "visual_prompt": visual_prompt,
        "emotions": emotions,
    }


def parse_cast_directives_from_markdown(md_text: str, *, mode: str = "12") -> List[Dict[str, Any]]:
    """Parse all `> CAST: {...}` directives from a `script.md` string (deduped by character id)."""
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for raw_line in str(md_text or "").splitlines():
        line = raw_line.strip()
        if not line.upper().startswith("> CAST:"):
            continue
        payload_str = line[len("> CAST:") :].strip()
        if not payload_str:
            continue
        try:
            obj = json.loads(payload_str)
        except Exception:
            continue
        items = obj if isinstance(obj, list) else [obj]
        for item in items:
            norm = normalize_cast_spec(item, mode=mode)
            if norm and norm["id"] not in seen:
                seen.add(norm["id"])
                out.append(norm)
    return out


def assign_gender_locked_voice(char_id: str, gender: str) -> Dict[str, str]:
    """Deterministically map a character ID + gender to a gender-locked Gemini & Edge Thai TTS voice."""
    cid = normalize_char_id(char_id) or "character"
    g = normalize_gender(gender)
    digest = int(hashlib.sha256(cid.encode("utf-8")).hexdigest()[:8], 16)
    if g == "female":
        voice = FEMALE_GEMINI_VOICES[digest % len(FEMALE_GEMINI_VOICES)]
        return {
            "voice": voice,
            "edge_voice": "th-TH-PremwadeeNeural",
            "gender": "female",
            "tone": "expressive female character dialogue",
        }
    voice = MALE_GEMINI_VOICES[digest % len(MALE_GEMINI_VOICES)]
    return {
        "voice": voice,
        "edge_voice": "th-TH-NiwatNeural",
        "gender": "male",
        "tone": "expressive male character dialogue",
    }


def build_character_flux_prompt(cast_spec: Dict[str, Any], emotion: str = "neutral", *, mode: str = "12") -> str:
    """Build a 100% English, de-slopped CF FLUX character sprite prompt on pure white background."""
    mode_pfx = dab.normalize_mode_cutout_prefix(mode) or "m12"
    style = _MODE_STYLE_PREFIX.get(mode_pfx, _MODE_STYLE_PREFIX["m12"])
    emo_key = re.sub(r"[^a-z0-9_]+", "_", str(emotion or "neutral").strip().lower()).strip("_") or "neutral"
    emo_desc = _EMOTION_PROMPTS.get(emo_key, f"{emo_key} facial expression")
    visual = str(cast_spec.get("visual_prompt") or "").strip()
    # Strip any accidental Thai characters so FLUX prompt remains 100% English per AGENTS.md
    visual = re.sub(r"[\u0E00-\u0E7F]+", " ", visual)
    visual = _SLOP_WORDS_RE.sub("", visual)
    visual = re.sub(r"\s{2,}", " ", visual).strip(" ,")
    if not visual:
        visual = "young Thai character in modern casual clothes"
    return (
        f"{style}, {visual}, {emo_desc}, single character centered with head-to-waist visible, "
        f"isolated on solid pure white #FFFFFF background, clean flat lighting, "
        f"no background props, no scenery, no text, no watermark, no letters"
    )


def auto_cutout_white_sticker_png(
    raw_img_bytes: bytes,
    *,
    target_h: int = 840,
    border_px: float = 0.0,
    use_rembg: bool = True,
) -> Image.Image:
    """
    Auto-remove background to a clean borderless transparent RGBA PNG using foreground
    alpha-matting, interior white-hole removal, and 1–2px edge decontamination.
    Zero corner background leakage (`alpha == 0` at corners) and zero thick white sticker halos;
    relies on soft CSS drop-shadow (unless `border_px > 0` is explicitly requested).
    """
    import diecut_raw_characters as drc

    im = Image.open(io.BytesIO(raw_img_bytes)).convert("RGBA")
    eff_h = max(240, int(target_h))
    eff_border = max(0.0, float(border_px))
    cut = drc.clean_borderless_cutout_rgba(im, use_rembg=use_rembg, target_h=(None if eff_border > 0 else eff_h))
    if eff_border > 0.0:
        return drc.build_studio_sticker(cut, target_h=eff_h, border_px=eff_border)
    return cut


def _default_cf_flux_bytes(prompt: str, width: int = 768, height: int = 1024) -> Optional[bytes]:
    """Generate a sprite image via 100% free Cloudflare FLUX (`use_paid_image=false`)."""
    try:
        import shared_media_core as smc

        tmp_out = Path("/tmp") / f"auto_cast_{hashlib.sha1(prompt.encode('utf-8')).hexdigest()[:12]}.jpg"
        ok = False
        if hasattr(smc, "generate_cf_flux_only"):
            ok = bool(smc.generate_cf_flux_only(prompt, tmp_out, target_size=(width, height)))
        elif hasattr(smc, "generate_image_with_fallback"):
            ok = bool(
                smc.generate_image_with_fallback(
                    prompt,
                    tmp_out,
                    width=width,
                    height=height,
                    allow_paid=False,
                )
            )
        if ok and tmp_out.is_file() and tmp_out.stat().st_size > 2000:
            raw = tmp_out.read_bytes()
            try:
                tmp_out.unlink()
            except Exception:
                pass
            return raw
    except Exception as ex:
        print(f"⚠️ [AutoCast CF FLUX] {str(ex)[:120]}", flush=True)
    return None


def _local_sprite_path(mode_pfx: str, char_id: str, expr: str, asset_root: Optional[Path] = None) -> Path:
    if mode_pfx == "m12":
        if asset_root is not None:
            root = Path(asset_root)
            if root.name == "cutout_drama":
                return root.parent / "sprites" / "m12" / char_id / f"{expr}.png"
            return root / "sprites" / "m12" / char_id / f"{expr}.png"
        return _REPO_ROOT / "assets" / "sprites" / "m12" / char_id / f"{expr}.png"
    sub = "m06" if mode_pfx == "m06" else "m07"
    base_dir = Path(asset_root) if asset_root else (_REPO_ROOT / "assets" / "sprites" / sub)
    bank_name = dab.format_mode_cutout_filename(mode_pfx, char_id, expr)
    return base_dir / bank_name


def _effective_gas_url() -> str:
    return (os.environ.get("MODE12_GAS_URL") or os.environ.get("DHARMA_GAS_URL") or "").strip()


def _list_character_bank_files(mode_pfx: str) -> List[Dict[str, Any]]:
    """List Drive Visual Bank character sprites across `03_characters` and `01_characters` (Mode 12 prefers `03_characters`)."""
    gas_url = _effective_gas_url()
    if not gas_url:
        return []
    folders = ("03_characters", "01_characters") if mode_pfx == "m12" else ("01_characters", "03_characters")
    merged: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    prev_dharma = os.environ.get("DHARMA_GAS_URL")
    try:
        if not (prev_dharma or "").strip():
            os.environ["DHARMA_GAS_URL"] = gas_url
        import dharma_drive_sync as dds

        for folder in folders:
            try:
                items = dds.list_visual_bank_images(folder)
            except Exception:
                items = []
            for it in items or []:
                fid = str(it.get("id") or "").strip()
                if not fid or fid in seen_ids:
                    continue
                seen_ids.add(fid)
                merged.append(it)
    except Exception:
        pass
    finally:
        if not (prev_dharma or "").strip():
            if prev_dharma is None:
                os.environ.pop("DHARMA_GAS_URL", None)
            else:
                os.environ["DHARMA_GAS_URL"] = prev_dharma
    return merged


def _find_character_bank_hit(
    bank_by_name: Dict[str, Dict[str, Any]],
    mode_pfx: str,
    cid: str,
    expr: str,
) -> Optional[Dict[str, Any]]:
    """Match Mode 12/06/07 character sprites in Drive `03_characters` / `01_characters` across naming variants."""
    if not bank_by_name:
        return None
    exts = (".png", ".webp", ".jpg", ".jpeg")
    stems = [
        f"{mode_pfx}_{cid}_{expr}",
        f"{cid}_{expr}",
    ]
    if expr != "neutral":
        stems.extend([f"{mode_pfx}_{cid}_neutral", f"{cid}_neutral"])
    stems.extend([f"{mode_pfx}_{cid}", cid])
    for stem in stems:
        for ext in exts:
            hit = bank_by_name.get(f"{stem}{ext}".lower())
            if hit and hit.get("id"):
                return hit
    return None


def _needs_borderless_diecut(img: Image.Image) -> bool:
    """Return True if an image lacks transparent corners (e.g. opaque JPEG/PNG background)."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    if w < 4 or h < 4:
        return False
    corners = (
        rgba.getpixel((0, 0))[3],
        rgba.getpixel((w - 1, 0))[3],
        rgba.getpixel((0, h - 1))[3],
        rgba.getpixel((w - 1, h - 1))[3],
    )
    return all(a > 240 for a in corners)


def auto_generate_and_cutout_character(
    cast_spec: Dict[str, Any],
    *,
    mode: str = "12",
    asset_root: Optional[Path] = None,
    bank_files: Optional[List[Dict[str, Any]]] = None,
    upload_to_bank: bool = True,
    flux_generator: Optional[Callable[[str, int, int], Optional[bytes]]] = None,
    target_h: int = 840,
    border_px: float = 0.0,
) -> Dict[str, Any]:
    """
    Resolve or auto-generate transparent PNG cutouts for one `> CAST:` or recurring/extra character.
    Checks local disk -> AFS_Visual_Bank (`03_characters` + `01_characters`) -> CF FLUX ($0) + borderless diecut -> upload.
    """
    norm = normalize_cast_spec(cast_spec, mode=mode)
    if not norm:
        raise ValueError(f"Invalid cast spec: {cast_spec!r}")

    mode_pfx = dab.normalize_mode_cutout_prefix(mode) or "m12"
    cid = norm["id"]
    voice_info = assign_gender_locked_voice(cid, norm["gender"])
    gen_fn = flux_generator or _default_cf_flux_bytes

    # Map existing AFS_Visual_Bank files by lowercased filename
    bank_by_name: Dict[str, Dict[str, Any]] = {}
    if bank_files is None:
        bank_files = _list_character_bank_files(mode_pfx)
    for item in bank_files or []:
        nm = str(item.get("name") or "").strip().lower()
        if nm and nm not in bank_by_name:
            bank_by_name[nm] = item

    resolved_emotions: Dict[str, str] = {}
    bank_filenames: Dict[str, str] = {}
    generated_count = 0
    reused_count = 0
    upload_folder = "03_characters" if mode_pfx == "m12" else "01_characters"

    for expr in norm["emotions"]:
        bank_name = dab.format_mode_cutout_filename(mode_pfx, cid, expr)
        bank_filenames[expr] = bank_name
        local_p = _local_sprite_path(mode_pfx, cid, expr, asset_root=asset_root)
        local_p.parent.mkdir(parents=True, exist_ok=True)

        # 1) Already exists locally (`sprites/m12/<cid>/<expr>.png` or `03_characters/m12_<cid>_<expr>.png`)
        if local_p.is_file() and local_p.stat().st_size > 1500:
            resolved_emotions[expr] = str(local_p)
            reused_count += 1
            continue
        if asset_root is not None:
            for cand_name in (f"{mode_pfx}_{cid}_{expr}.png", bank_name):
                local_03 = Path(asset_root) / "03_characters" / cand_name
                if local_03.is_file() and local_03.stat().st_size > 1000:
                    resolved_emotions[expr] = str(local_03)
                    reused_count += 1
                    break
            if expr in resolved_emotions:
                continue

        # 2) Exists in AFS_Visual_Bank (`03_characters` / `01_characters`) -> download (+ borderless diecut if opaque)
        bank_hit = _find_character_bank_hit(bank_by_name, mode_pfx, cid, expr)
        if bank_hit and bank_hit.get("id"):
            try:
                import dharma_drive_sync as dds

                gas_url = _effective_gas_url()
                prev_dharma = os.environ.get("DHARMA_GAS_URL")
                if gas_url and not (prev_dharma or "").strip():
                    os.environ["DHARMA_GAS_URL"] = gas_url
                tmp_dl = local_p.with_suffix(".drive_tmp")
                try:
                    dl_ok = dds.download_visual_bank_image(str(bank_hit["id"]), tmp_dl)
                finally:
                    if gas_url and not (prev_dharma or "").strip():
                        if prev_dharma is None:
                            os.environ.pop("DHARMA_GAS_URL", None)
                        else:
                            os.environ["DHARMA_GAS_URL"] = prev_dharma
                if dl_ok and tmp_dl.is_file() and tmp_dl.stat().st_size > 1500:
                    raw_dl = tmp_dl.read_bytes()
                    try:
                        tmp_dl.unlink()
                    except Exception:
                        pass
                    with Image.open(io.BytesIO(raw_dl)) as im_check:
                        if _needs_borderless_diecut(im_check):
                            cut_im = auto_cutout_white_sticker_png(raw_dl, target_h=target_h, border_px=border_px)
                            cut_im.save(local_p, format="PNG", optimize=True)
                        else:
                            im_check.convert("RGBA").save(local_p, format="PNG", optimize=True)
                    resolved_emotions[expr] = str(local_p)
                    reused_count += 1
                    print(
                        f"🎭 [AutoCast Drive] Hydrated '{bank_hit['name']}' -> {local_p.parent.name}/{local_p.name}",
                        flush=True,
                    )
                    continue
            except Exception:
                pass

        # 3) Missing -> generate via CF FLUX ($0, use_paid_image=false), borderless diecut, upload to AFS_Visual_Bank
        prompt = build_character_flux_prompt(norm, expr, mode=mode_pfx)
        raw_bytes = gen_fn(prompt, 768, 1024)
        if not raw_bytes:
            # Fallback to already-resolved neutral sprite for the same character if available
            neutral_p = Path(resolved_emotions.get("neutral", "")) if resolved_emotions.get("neutral") else None
            if neutral_p and neutral_p.is_file() and neutral_p.stat().st_size > 1500:
                resolved_emotions[expr] = str(neutral_p)
            continue
        sticker = auto_cutout_white_sticker_png(raw_bytes, target_h=target_h, border_px=border_px)
        sticker.save(local_p, format="PNG", optimize=True)
        resolved_emotions[expr] = str(local_p)
        generated_count += 1

        if upload_to_bank:
            try:
                import dharma_drive_sync as dds

                gas_url = _effective_gas_url()
                if gas_url:
                    prev_dharma = os.environ.get("DHARMA_GAS_URL")
                    if not (prev_dharma or "").strip():
                        os.environ["DHARMA_GAS_URL"] = gas_url
                    try:
                        dds.upload_visual_bank_image(
                            local_p,
                            mode=upload_folder,
                            filename=bank_name,
                        )
                    finally:
                        if not (prev_dharma or "").strip():
                            if prev_dharma is None:
                                os.environ.pop("DHARMA_GAS_URL", None)
                            else:
                                os.environ["DHARMA_GAS_URL"] = prev_dharma
            except Exception as ex:
                print(f"⚠️ [AutoCast Upload] {bank_name}: {str(ex)[:90]}", flush=True)

    return {
        "id": cid,
        "name": norm["name"],
        "gender": norm["gender"],
        "mode_prefix": mode_pfx,
        "voice": voice_info,
        "emotions": resolved_emotions,
        "bank_filenames": bank_filenames,
        "generated_count": generated_count,
        "reused_count": reused_count,
    }


def ensure_script_cast_assets(
    cast_specs: Iterable[Dict[str, Any]],
    *,
    mode: str = "12",
    manifest: Optional[Dict[str, Any]] = None,
    asset_root: Optional[Path] = None,
    upload_to_bank: bool = True,
    flux_generator: Optional[Callable[[str, int, int], Optional[bytes]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Ensure all `> CAST:` / recurring characters exist with cutouts, register their gender-locked voices,
    and patch `manifest["characters"]` (for Mode 12) in-place.
    """
    specs = [s for s in (cast_specs or []) if isinstance(s, dict)]
    if not specs:
        return {}

    mode_pfx = dab.normalize_mode_cutout_prefix(mode) or "m12"
    bank_files: Optional[List[Dict[str, Any]]] = _list_character_bank_files(mode_pfx)

    results: Dict[str, Dict[str, Any]] = {}
    for raw_spec in specs:
        norm = normalize_cast_spec(raw_spec, mode=mode_pfx)
        if not norm:
            continue
        res = auto_generate_and_cutout_character(
            norm,
            mode=mode_pfx,
            asset_root=asset_root,
            bank_files=bank_files,
            upload_to_bank=upload_to_bank,
            flux_generator=flux_generator,
        )
        results[res["id"]] = res

        # Register gender-locked voice in Mode 12 audio_mixer
        try:
            from engine.cutout_drama import audio_mixer as _am12

            _am12.register_dynamic_cast_voice(res["id"], res["gender"], name=res["name"])
        except Exception:
            pass

        # Update Mode 12 manifest in-place so scene_renderer finds every new emotion sprite
        if manifest is not None and isinstance(manifest.get("characters"), list):
            root_base = Path(asset_root) if asset_root else (_REPO_ROOT / "assets" / "cutout_drama")
            rel_emotions: Dict[str, Any] = {}
            for emo, abs_p in res["emotions"].items():
                try:
                    rel_str = os.path.relpath(Path(abs_p).resolve(), root_base.resolve()).replace("\\", "/")
                except Exception:
                    rel_str = str(abs_p)
                rel_emotions[emo] = {"path": rel_str}
            existing = next((c for c in manifest["characters"] if c.get("id") == res["id"]), None)
            if existing is not None:
                existing.setdefault("emotions", {}).update(rel_emotions)
            else:
                manifest["characters"].append(
                    {
                        "id": res["id"],
                        "name_th": res["name"],
                        "role": "custom_cast",
                        "gender": res["gender"],
                        "emotions": rel_emotions or {"neutral": {"path": f"../sprites/m12/{res['id']}/neutral.png"}},
                    }
                )
    return results
