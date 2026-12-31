# -*- coding: utf-8 -*-
"""
Missing Asset Queue (`config/missing_assets_queue.json`) + Telegram `# General` Alert.

Records missing character sprites, backgrounds, or BGM mood tracks encountered during
Modes 05, 06, 07, 12, and shared BGM selection — deduplicated by `target_path` — and
sends a concise Telegram alert to `# General` with the 1-line Antigravity fulfillment
command so the user can batch-generate all pending assets in one shot.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

QUEUE_PATH = REPO_ROOT / "config" / "missing_assets_queue.json"
VALID_ASSET_TYPES = ("sprite", "bg", "bgm")
ANTIGRAVITY_FULFILL_CMD = (
    "อ่าน config/missing_assets_queue.json แล้วเจนของที่ค้างทั้งหมด ล้างคิว แล้ว push ขึ้น main"
)
_BKK_TZ = _dt.timezone(_dt.timedelta(hours=7))


def _now_iso() -> str:
    return _dt.datetime.now(_BKK_TZ).replace(microsecond=0).isoformat()


def _norm_rel_path(target_path: str) -> str:
    raw = str(target_path or "").strip().replace("\\", "/")
    raw = re.sub(r"/+", "/", raw).lstrip("./")
    return raw


def _make_item_id(mode: str, asset_type: str, target_path: str, name: str) -> str:
    mode_s = re.sub(r"[^a-zA-Z0-9]+", "", str(mode or "00")) or "00"
    base = re.sub(r"[^a-zA-Z0-9]+", "_", f"{name}_{Path(target_path).stem}".lower()).strip("_")[:48]
    return f"{asset_type}_m{mode_s}_{base or 'item'}"


def load_queue(queue_path: Optional[Path] = None) -> Dict[str, Any]:
    qp = Path(queue_path) if queue_path is not None else QUEUE_PATH
    if qp.is_file():
        try:
            data = json.loads(qp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                return {
                    "updated_at": str(data.get("updated_at") or _now_iso()),
                    "items": [it for it in data["items"] if isinstance(it, dict)],
                }
        except Exception:
            pass
    return {"updated_at": _now_iso(), "items": []}


def save_queue(data: Dict[str, Any], queue_path: Optional[Path] = None) -> Path:
    qp = Path(queue_path) if queue_path is not None else QUEUE_PATH
    qp.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": str(data.get("updated_at") or _now_iso()),
        "items": list(data.get("items") or []),
    }
    qp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return qp


def _target_exists_on_disk(norm_path: str, repo_root: Optional[Path] = None) -> bool:
    """Return True if `norm_path` already exists on disk in the repo (non-empty file, or non-empty dir)."""
    if not norm_path:
        return False
    base = Path(repo_root) if repo_root is not None else REPO_ROOT
    p = Path(norm_path)
    full = p if p.is_absolute() else (base / p)
    try:
        if full.is_file():
            return full.stat().st_size > 0
        if full.is_dir():
            return any(
                child.is_file() and not child.name.startswith(".") and child.stat().st_size > 0
                for child in full.iterdir()
            )
    except OSError:
        return False
    return False


def enqueue_missing_asset(
    *,
    mode: str,
    asset_type: str,
    name: str,
    target_path: str,
    style_prompt: str = "",
    queue_path: Optional[Path] = None,
    status: str = "pending",
    repo_root: Optional[Path] = None,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Add a missing asset into `config/missing_assets_queue.json`, deduplicated by `target_path`.
    Skips enqueueing (returns `(None, False)`) if `target_path` already exists on disk in the repo.
    Returns `(item, is_new)`.
    """
    atype = str(asset_type or "").strip().lower()
    if atype not in VALID_ASSET_TYPES:
        raise ValueError(f"Unsupported asset_type={asset_type!r}; expected one of {VALID_ASSET_TYPES}")

    norm_path = _norm_rel_path(target_path)
    if not norm_path:
        raise ValueError("target_path must not be empty")

    if _target_exists_on_disk(norm_path, repo_root=repo_root):
        return None, False

    mode_str = str(mode or "00").strip()
    clean_name = str(name or Path(norm_path).stem or "unnamed").strip()
    clean_prompt = str(style_prompt or "").strip()
    clean_status = str(status or "pending").strip().lower() or "pending"
    now = _now_iso()

    q = load_queue(queue_path=queue_path)
    items: List[Dict[str, Any]] = q["items"]

    for existing in items:
        if _norm_rel_path(str(existing.get("target_path") or "")) == norm_path:
            existing["mode"] = mode_str or str(existing.get("mode") or "00")
            existing["asset_type"] = atype
            existing["name"] = clean_name or str(existing.get("name") or "")
            if clean_prompt and len(clean_prompt) >= len(str(existing.get("style_prompt") or "")):
                existing["style_prompt"] = clean_prompt
            existing["detected_at"] = now
            existing["status"] = clean_status
            q["updated_at"] = now
            save_queue(q, queue_path=queue_path)
            return existing, False

    item: Dict[str, Any] = {
        "id": _make_item_id(mode_str, atype, norm_path, clean_name),
        "mode": mode_str,
        "asset_type": atype,
        "name": clean_name,
        "target_path": norm_path,
        "style_prompt": clean_prompt,
        "detected_at": now,
        "status": clean_status,
    }
    items.append(item)
    q["updated_at"] = now
    save_queue(q, queue_path=queue_path)
    return item, True


def clear_queue_items(
    target_paths: Optional[Sequence[str]] = None,
    *,
    remove_all: bool = False,
    queue_path: Optional[Path] = None,
) -> int:
    """Remove fulfilled entries by `target_path` (or all entries if `remove_all=True`). Returns count removed."""
    q = load_queue(queue_path=queue_path)
    before = len(q["items"])
    if remove_all:
        q["items"] = []
    elif target_paths:
        drop_set = {_norm_rel_path(p) for p in target_paths if str(p or "").strip()}
        q["items"] = [
            it for it in q["items"] if _norm_rel_path(str(it.get("target_path") or "")) not in drop_set
        ]
    removed = before - len(q["items"])
    if removed > 0 or remove_all:
        q["updated_at"] = _now_iso()
        save_queue(q, queue_path=queue_path)
    return removed


def format_telegram_missing_alert(items: Sequence[Dict[str, Any]], *, mode: str = "") -> str:
    """Format a concise Telegram `# General` alert listing missing assets + 1-line Antigravity command."""
    icon_map = {"sprite": "🎭", "bg": "🖼️", "bgm": "🎵"}
    mode_tag = f" (Mode {mode})" if str(mode or "").strip() else ""
    lines = [
        f"📦 [Missing Asset Queue]{mode_tag} พบสินทรัพย์ที่ขาด {len(items)} รายการ:",
    ]
    for it in list(items)[:15]:
        atype = str(it.get("asset_type") or "asset").lower()
        ic = icon_map.get(atype, "📎")
        nm = str(it.get("name") or "").strip()
        tp = str(it.get("target_path") or "").strip()
        m_lbl = str(it.get("mode") or mode or "").strip()
        m_prefix = f"[M{m_lbl}] " if m_lbl else ""
        lines.append(f"• {ic} {m_prefix}{atype}: {nm} -> `{tp}`")
    if len(items) > 15:
        lines.append(f"• ... และอีก {len(items) - 15} รายการใน config/missing_assets_queue.json")
    lines.append("")
    lines.append("🤖 สั่ง Antigravity เจนครบในบรรทัดเดียว:")
    lines.append(ANTIGRAVITY_FULFILL_CMD)
    return "\n".join(lines)


def notify_telegram_general(
    items: Sequence[Dict[str, Any]],
    *,
    mode: str = "",
    bot_token: str = "",
    chat_id: str = "",
    routes_json: Optional[str] = None,
) -> bool:
    """Send concise missing-asset alert to Telegram `# General` (never raises)."""
    if not items:
        return False
    try:
        import shared_media_core as _smc

        # Route explicitly to `# General` (default group chat with message_thread_id=None unless "general" is mapped)
        tok, cid, tid, lbl, matched = _smc.resolve_telegram_route(
            "general",
            bot_token=bot_token,
            chat_id=chat_id,
            routes_json=routes_json,
            channel_label="MissingAssets #General",
        )
        # If no explicit "general" route matched, keep thread_id=None so it lands in # General
        if not matched:
            tid = None
        if not (tok and cid):
            return False
        msg = format_telegram_missing_alert(items, mode=mode)
        return _smc.send_telegram_message(
            msg,
            tok,
            cid,
            message_thread_id=tid,
            channel_label=lbl,
        )
    except Exception:
        return False


def record_and_notify_missing_assets(
    entries: Sequence[Dict[str, Any]],
    *,
    mode: str = "",
    queue_path: Optional[Path] = None,
    notify: bool = True,
    repo_root: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    Batch-enqueue missing assets (deduped by `target_path`) and send ONE concise `# General` Telegram alert.
    Skips any `target_path` that already exists on disk in the repo.
    Respects `MISSING_ASSETS_SILENT=true` to disable Telegram calls during offline unit tests.
    """
    recorded: List[Dict[str, Any]] = []
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        tp = str(raw.get("target_path") or "").strip()
        atype = str(raw.get("asset_type") or "").strip().lower()
        if not tp or atype not in VALID_ASSET_TYPES:
            continue
        item, _ = enqueue_missing_asset(
            mode=str(raw.get("mode") or mode or "00"),
            asset_type=atype,
            name=str(raw.get("name") or Path(tp).stem),
            target_path=tp,
            style_prompt=str(raw.get("style_prompt") or ""),
            queue_path=queue_path,
            status=str(raw.get("status") or "pending"),
            repo_root=repo_root,
        )
        if item is not None:
            recorded.append(item)

    silent = os.environ.get("MISSING_ASSETS_SILENT", "").strip().lower() in ("1", "true", "yes")
    if recorded and notify and not silent:
        notify_telegram_general(recorded, mode=mode)
    return recorded
