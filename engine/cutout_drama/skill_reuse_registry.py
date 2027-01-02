"""Lightweight Creation-vs-Skill-Reuse Registry & QC Weight Ledger for AFS Mode 12.

Inspired by deterministic Tool-Synthesis + Verified Cache loops:
  1) 3D Room Recipe Registry (`tools/room_studio/room_registry.json`):
     - Round 1 (Creation): renders missing 3D room angles via Playwright, verifies
       1920x1080 BG + transparent RGBA `_fg_mask.png`, and stores verified metadata
       with initial weight `0.5`.
     - Round 2+ (Skill Reuse): hits the registry in <0.01s with 0 Playwright/API calls
       when both files exist & pass integrity checks, bumping weight by `+1.0`.
     - Self-healing: if a cached file is missing or corrupted on disk, automatically
       falls back to Creation for only the missing angles.
  2) QC Weight Ledger (`config/qc_weight_ledger.json` or custom path):
     - Tracks lightweight pass (`+1.0`) / fail (`-0.5`) weights per category
       (`room`, `background`, `character`, `voice`) so Mode 12 prefers verified
       assets/voices and quarantines repeatedly failing items.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOM_REGISTRY_PATH = REPO_ROOT / "tools" / "room_studio" / "room_registry.json"
DEFAULT_QC_LEDGER_PATH = REPO_ROOT / "config" / "qc_weight_ledger.json"

SCHEMA_VERSION = 1
INITIAL_CREATION_WEIGHT = 0.5
DEFAULT_PASS_DELTA = 1.0
DEFAULT_FAIL_DELTA = -0.5
DEFAULT_QUARANTINE_THRESHOLD = -1.0


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json_or_default(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.is_file():
        return json.loads(json.dumps(default))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return json.loads(json.dumps(default))


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(path)


# ---------------------------------------------------------------------------
# Pillar A: 3D Room Recipe Registry (Creation vs. Skill Reuse)
# ---------------------------------------------------------------------------


VALID_3D_ANGLES: Tuple[str, ...] = ("wide", "ots_left", "ots_right", "45deg")
VALID_3D_LIGHTING: Tuple[str, ...] = ("day", "warm_evening", "night")


def parse_3d_room_bg_spec(
    bg_id: str,
    available_rooms: Optional[Sequence[str]] = None,
) -> Optional[Tuple[str, str, str]]:
    """Parse a Mode 12 `bg_id` into `(room_id, angle, lighting)` if it matches a 3D Room Studio recipe.

    Examples:
      - `uni_foodshop` -> `("uni_foodshop", "wide", "day")`
      - `uni_foodshop_warm_evening` -> `("uni_foodshop", "wide", "warm_evening")`
      - `uni_foodshop_ots_left` -> `("uni_foodshop", "ots_left", "day")`
      - `uni_foodshop_45deg_night` -> `("uni_foodshop", "45deg", "night")`
      - `classroom_day` -> `None`
    """
    raw = str(bg_id or "").strip().lower()
    if not raw:
        return None
    if raw.startswith("bg_"):
        raw = raw[3:]
    if available_rooms is None:
        try:
            from scripts.render_3d_room import list_available_rooms

            rooms = list_available_rooms()
        except Exception:
            return None
    else:
        rooms = [str(r).strip().lower() for r in available_rooms if str(r).strip()]

    for room_id in sorted(rooms, key=len, reverse=True):
        if raw == room_id:
            return (room_id, "wide", "day")
        prefix = f"{room_id}_"
        if not raw.startswith(prefix):
            continue
        rest = raw[len(prefix):]
        lighting = "day"
        for mood in sorted(VALID_3D_LIGHTING, key=len, reverse=True):
            if rest == mood:
                return (room_id, "wide", mood)
            if rest.endswith(f"_{mood}"):
                lighting = mood
                rest = rest[: -(len(mood) + 1)]
                break
        if rest in VALID_3D_ANGLES:
            return (room_id, rest, lighting)
    return None


def make_room_skill_key(room_id: str, angle: str, lighting: str = "day") -> str:
    return f"{room_id}::{lighting}::{angle}"


def load_room_registry(registry_path: Path = DEFAULT_ROOM_REGISTRY_PATH) -> Dict[str, Any]:
    default = {
        "schema_version": SCHEMA_VERSION,
        "updated_at": None,
        "entries": {},
    }
    data = _read_json_or_default(Path(registry_path), default)
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("entries", {})
    return data


def save_room_registry(data: Dict[str, Any], registry_path: Path = DEFAULT_ROOM_REGISTRY_PATH) -> None:
    data["schema_version"] = SCHEMA_VERSION
    data["updated_at"] = _utc_now_iso()
    _write_json_atomic(Path(registry_path), data)


def _resolve_stored_path(raw_path: str, base_dir: Optional[Path] = None) -> Path:
    p = Path(raw_path)
    if p.is_absolute():
        return p
    return (base_dir or REPO_ROOT) / p


def _is_entry_intact_on_disk(
    entry: Dict[str, Any],
    *,
    expected_size: Tuple[int, int],
    base_dir: Optional[Path] = None,
    verify_hash: bool = True,
) -> Tuple[bool, Optional[Path], Optional[Path]]:
    bg_raw = str(entry.get("bg_path") or "")
    fg_raw = str(entry.get("fg_mask_path") or "")
    if not bg_raw or not fg_raw:
        return False, None, None
    bg_path = _resolve_stored_path(bg_raw, base_dir=base_dir)
    fg_path = _resolve_stored_path(fg_raw, base_dir=base_dir)
    if not bg_path.is_file() or not fg_path.is_file():
        return False, bg_path, fg_path
    stored_size = entry.get("size")
    if stored_size and tuple(stored_size) != tuple(expected_size):
        return False, bg_path, fg_path
    if float(entry.get("weight", 0.0)) <= 0.0:
        return False, bg_path, fg_path
    if verify_hash:
        if entry.get("bg_sha256") and _file_sha256(bg_path) != entry["bg_sha256"]:
            return False, bg_path, fg_path
        if entry.get("fg_mask_sha256") and _file_sha256(fg_path) != entry["fg_mask_sha256"]:
            return False, bg_path, fg_path
    return True, bg_path, fg_path


def lookup_verified_room_pair(
    room_id: str,
    angle: str,
    lighting: str = "day",
    *,
    expected_size: Tuple[int, int] = (1920, 1080),
    registry_path: Path = DEFAULT_ROOM_REGISTRY_PATH,
    verify_hash: bool = True,
) -> Optional[Dict[str, Any]]:
    """Return a verified registry entry if intact on disk with positive weight, else None."""
    reg = load_room_registry(registry_path)
    key = make_room_skill_key(room_id, angle, lighting)
    entry = reg.get("entries", {}).get(key)
    if not isinstance(entry, dict):
        return None
    ok, bg_path, fg_path = _is_entry_intact_on_disk(
        entry,
        expected_size=expected_size,
        verify_hash=verify_hash,
    )
    if not ok or bg_path is None or fg_path is None:
        return None
    result = dict(entry)
    result["skill_key"] = key
    result["bg"] = str(bg_path)
    result["fg_mask"] = str(fg_path)
    return result


def resolve_or_render_room(
    room_id: str,
    out_dir: Path,
    *,
    angles: Sequence[str] = ("wide", "ots_left", "ots_right", "45deg"),
    lighting: str = "day",
    width: int = 1920,
    height: int = 1080,
    registry_path: Path = DEFAULT_ROOM_REGISTRY_PATH,
    ledger_path: Optional[Path] = None,
    force_rerender: bool = False,
    renderer_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    **renderer_kwargs: Any,
) -> Dict[str, Any]:
    """Orchestrate Creation-vs-Skill-Reuse for 3D Room BG + `_fg_mask.png` pairs.

    - Angles already verified in `registry_path` and intact on disk are reused immediately
      (`status="skipped_skill_reused"`, `weight += 1.0`, `playwright_called=False`).
    - Missing, stale, or `--force` angles are rendered via `renderer_fn` (defaults to
      `scripts.render_3d_room.render_room_headless`), verified, and saved with initial
      `weight=0.5`.
    """
    reg_path = Path(registry_path)
    reg = load_room_registry(reg_path)
    entries = reg.setdefault("entries", {})
    expected_size = (int(width), int(height))

    reused_records: Dict[str, Dict[str, Any]] = {}
    missing_angles: List[str] = []

    for ang in angles:
        key = make_room_skill_key(room_id, ang, lighting)
        existing = entries.get(key)
        if not force_rerender and isinstance(existing, dict):
            ok, bg_path, fg_path = _is_entry_intact_on_disk(
                existing,
                expected_size=expected_size,
                verify_hash=True,
            )
            if ok and bg_path is not None and fg_path is not None:
                prev_w = float(existing.get("weight", INITIAL_CREATION_WEIGHT))
                new_w = round(prev_w + DEFAULT_PASS_DELTA, 4)
                existing["weight"] = new_w
                existing["reuse_count"] = int(existing.get("reuse_count", 0)) + 1
                existing["last_used_at"] = _utc_now_iso()
                reused_records[ang] = {
                    "skill_key": key,
                    "room_id": room_id,
                    "angle": ang,
                    "lighting": lighting,
                    "status": "skipped_skill_reused",
                    "bg": str(bg_path),
                    "fg_mask": str(fg_path),
                    "weight_before": prev_w,
                    "weight_after": new_w,
                    "reuse_count": existing["reuse_count"],
                    "fg_alpha_min": existing.get("fg_alpha_min"),
                    "fg_alpha_max": existing.get("fg_alpha_max"),
                }
                if ledger_path is not None:
                    record_qc_outcome(
                        ledger_path,
                        category="room",
                        item_id=key,
                        passed=True,
                        reason="skill_reused",
                    )
                continue
        missing_angles.append(ang)

    created_records: Dict[str, Dict[str, Any]] = {}
    playwright_called = False
    if missing_angles:
        if renderer_fn is None:
            from scripts.render_3d_room import render_room_headless

            renderer_fn = render_room_headless
        playwright_called = True
        rendered = renderer_fn(
            room_id,
            Path(out_dir),
            angles=missing_angles,
            lighting=lighting,
            width=int(width),
            height=int(height),
            **renderer_kwargs,
        )
        for ang, rec in zip(missing_angles, rendered):
            bg_p = Path(rec["bg"])
            fg_p = Path(rec["fg_mask"])
            key = make_room_skill_key(room_id, ang, lighting)
            prev_w = float(entries.get(key, {}).get("weight", 0.0)) if isinstance(entries.get(key), dict) else 0.0
            new_w = round(max(INITIAL_CREATION_WEIGHT, prev_w + INITIAL_CREATION_WEIGHT), 4)
            now = _utc_now_iso()
            entries[key] = {
                "skill_key": key,
                "room_id": room_id,
                "angle": ang,
                "lighting": lighting,
                "bg_path": str(bg_p),
                "fg_mask_path": str(fg_p),
                "bg_sha256": _file_sha256(bg_p),
                "fg_mask_sha256": _file_sha256(fg_p),
                "size": [int(width), int(height)],
                "fg_alpha_min": rec.get("fg_alpha_min"),
                "fg_alpha_max": rec.get("fg_alpha_max"),
                "weight": new_w,
                "reuse_count": 0,
                "verified_at": now,
                "last_used_at": now,
            }
            created_records[ang] = {
                "skill_key": key,
                "room_id": room_id,
                "angle": ang,
                "lighting": lighting,
                "status": "created_and_verified",
                "bg": str(bg_p),
                "fg_mask": str(fg_p),
                "weight_before": prev_w,
                "weight_after": new_w,
                "reuse_count": 0,
                "fg_alpha_min": rec.get("fg_alpha_min"),
                "fg_alpha_max": rec.get("fg_alpha_max"),
            }
            if ledger_path is not None:
                record_qc_outcome(
                    ledger_path,
                    category="room",
                    item_id=key,
                    passed=True,
                    reason="created_and_verified",
                    delta_pass=INITIAL_CREATION_WEIGHT,
                )

    save_room_registry(reg, reg_path)

    ordered: List[Dict[str, Any]] = []
    for ang in angles:
        if ang in reused_records:
            ordered.append(reused_records[ang])
        elif ang in created_records:
            ordered.append(created_records[ang])

    return {
        "room": room_id,
        "lighting": lighting,
        "playwright_called": playwright_called,
        "reused_count": len(reused_records),
        "created_count": len(created_records),
        "registry_path": str(reg_path),
        "exported": ordered,
    }


# ---------------------------------------------------------------------------
# Pillar B: Lightweight QC Weight Ledger (Assets, Rooms, Voices)
# ---------------------------------------------------------------------------


def load_qc_ledger(ledger_path: Path = DEFAULT_QC_LEDGER_PATH) -> Dict[str, Any]:
    default = {
        "schema_version": SCHEMA_VERSION,
        "updated_at": None,
        "categories": {},
    }
    data = _read_json_or_default(Path(ledger_path), default)
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("categories", {})
    return data


def record_qc_outcome(
    ledger_path: Path = DEFAULT_QC_LEDGER_PATH,
    *,
    category: str,
    item_id: str,
    passed: bool,
    reason: str = "",
    delta_pass: float = DEFAULT_PASS_DELTA,
    delta_fail: float = DEFAULT_FAIL_DELTA,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Record a single QC pass (`+1.0`) or fail (`-0.5`) and persist atomically."""
    path = Path(ledger_path)
    ledger = load_qc_ledger(path)
    cat_bucket = ledger.setdefault("categories", {}).setdefault(str(category), {})
    entry = cat_bucket.get(str(item_id))
    if not isinstance(entry, dict):
        entry = {
            "item_id": str(item_id),
            "weight": 0.0,
            "pass_count": 0,
            "fail_count": 0,
            "last_status": "unknown",
            "last_reason": "",
            "updated_at": None,
        }

    weight_before = float(entry.get("weight", 0.0))
    delta = float(delta_pass) if passed else float(delta_fail)
    weight_after = round(max(-10.0, min(100.0, weight_before + delta)), 4)

    entry["weight"] = weight_after
    if passed:
        entry["pass_count"] = int(entry.get("pass_count", 0)) + 1
        entry["last_status"] = "pass"
    else:
        entry["fail_count"] = int(entry.get("fail_count", 0)) + 1
        entry["last_status"] = "fail"
    entry["last_reason"] = str(reason or "")
    entry["updated_at"] = _utc_now_iso()
    if metadata:
        entry["metadata"] = dict(metadata)

    cat_bucket[str(item_id)] = entry
    ledger["schema_version"] = SCHEMA_VERSION
    ledger["updated_at"] = entry["updated_at"]
    _write_json_atomic(path, ledger)

    out = dict(entry)
    out["weight_before"] = weight_before
    out["weight_delta"] = round(weight_after - weight_before, 4)
    return out


def get_qc_weight(
    ledger_path: Path = DEFAULT_QC_LEDGER_PATH,
    *,
    category: str,
    item_id: str,
) -> float:
    ledger = load_qc_ledger(ledger_path)
    entry = ledger.get("categories", {}).get(str(category), {}).get(str(item_id))
    if not isinstance(entry, dict):
        return 0.0
    return float(entry.get("weight", 0.0))


def is_quarantined(
    ledger_path: Path = DEFAULT_QC_LEDGER_PATH,
    *,
    category: str,
    item_id: str,
    threshold: float = DEFAULT_QUARANTINE_THRESHOLD,
) -> bool:
    """Return True when an item's QC weight dropped strictly below `threshold`."""
    return get_qc_weight(ledger_path, category=category, item_id=item_id) < float(threshold)


def rank_candidates_by_qc_weight(
    ledger_path: Path = DEFAULT_QC_LEDGER_PATH,
    *,
    category: str,
    candidate_ids: Sequence[str],
    min_weight: float = DEFAULT_QUARANTINE_THRESHOLD,
    keep_fallback_if_all_quarantined: bool = True,
) -> List[str]:
    """Order `candidate_ids` by highest verified QC weight, filtering quarantined items."""
    ledger = load_qc_ledger(ledger_path)
    cat_bucket = ledger.get("categories", {}).get(str(category), {})

    scored: List[Tuple[float, int, str]] = []
    for idx, cid in enumerate(candidate_ids):
        entry = cat_bucket.get(str(cid))
        w = float(entry.get("weight", 0.0)) if isinstance(entry, dict) else 0.0
        scored.append((w, idx, str(cid)))

    healthy = [item for item in scored if item[0] >= float(min_weight)]
    pool = healthy if (healthy or not keep_fallback_if_all_quarantined) else scored
    # Sort descending by weight, preserving original order on ties
    pool.sort(key=lambda t: (-t[0], t[1]))
    return [cid for _, _, cid in pool]
