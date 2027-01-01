#!/usr/bin/env python3
"""
Mode 12 Google Drive / Sheet Story Queue Integration (`Mode12_Story_Queue` -> `Story_Queue`).

Supports reading the first `Status = SCRIPT_READY` row (e.g. `S01_DAY01`), downloading its
linked `*_script.md` from Google Drive, and updating `Status -> RENDERED` upon successful render:
1) Primary: Native GAS bridge (`DHARMA_GAS_URL` actions `mode12_story_queue_pop` & `mode12_story_queue_update`).
2) Secondary: GAS Visual Bank Drive bridge (`AFS_Visual_Bank/01_mode12_scripts/story_queue.json` + `<EP_ID>_script.md`),
   compatible with existing deployed `DHARMA_GAS_URL` V7.6 (`list_visual_bank_images` / `download_visual_bank_image` /
   `upload_visual_bank_image`).
3) Tertiary: Local `gdrive` CLI / OAuth token / public export fallback.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None  # type: ignore[assignment]

DEFAULT_MODE12_QUEUE_SHEET_ID = "1Qhis04qXxiP3vG4GVQXxHEFmc36DS9slXpYRWyOiNrc"
DEFAULT_MODE12_QUEUE_TAB = "Story_Queue"
VISUAL_BANK_SCRIPTS_MODE = "01_mode12_scripts"
VISUAL_BANK_QUEUE_FILENAME = "story_queue.json"

_GDOC_ID_RE = re.compile(r"/d/([a-zA-Z0-9_-]{15,})")


def extract_google_doc_id(link_or_id: str) -> str:
    """Extract a Google Drive/Docs file ID from a full URL or return a bare ID cleanly."""
    raw = str(link_or_id or "").strip()
    if not raw:
        return ""
    m = _GDOC_ID_RE.search(raw)
    if m:
        return m.group(1)
    m_q = re.search(r"[?&]id=([a-zA-Z0-9_-]{15,})", raw)
    if m_q:
        return m_q.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{15,}", raw):
        return raw
    return ""


def parse_tsv_queue_rows(tsv_text: str) -> List[Dict[str, Any]]:
    """Parse a `Story_Queue` TSV export into normalized row dicts with 1-based sheet `row_index`."""
    clean = str(tsv_text or "").lstrip("\ufeff")
    if not clean.strip():
        return []
    reader = csv.DictReader(io.StringIO(clean), delimiter="\t")
    rows: List[Dict[str, Any]] = []
    for idx, row in enumerate(reader, start=2):
        if not isinstance(row, dict):
            continue
        cleaned = {str(k or "").strip(): str(v or "").strip() for k, v in row.items() if k is not None}
        if not any(cleaned.values()):
            continue
        cleaned["row_index"] = idx
        rows.append(cleaned)
    return rows


def find_first_script_ready(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return the first row whose `Status` is `SCRIPT_READY` (case-insensitive)."""
    for idx, row in enumerate(rows or [], start=2):
        if not isinstance(row, dict):
            continue
        status = str(row.get("Status") or row.get("status") or "").strip().upper()
        if status == "SCRIPT_READY":
            out = dict(row)
            out.setdefault("row_index", idx)
            return out
    return None


def _normalize_queue_entry(raw_row: Dict[str, Any], script_md: str, *, source: str, spreadsheet_id: str, sheet_name: str) -> Dict[str, Any]:
    ep_id = str(raw_row.get("EP_ID") or raw_row.get("ep_id") or "").strip()
    topic = str(raw_row.get("Topic") or raw_row.get("topic") or "").strip()
    script_link = str(raw_row.get("Script_Link") or raw_row.get("script_link") or "").strip()
    raw_mins = raw_row.get("Target_Minutes") or raw_row.get("target_minutes") or 8
    try:
        target_minutes = max(1, int(float(str(raw_mins).strip())))
    except (TypeError, ValueError):
        target_minutes = 8
    return {
        "source": source,
        "spreadsheet_id": spreadsheet_id,
        "sheet_name": sheet_name,
        "row_index": int(raw_row.get("row_index") or 2),
        "ep_id": ep_id,
        "series_group": str(raw_row.get("Series_Group") or raw_row.get("series_group") or "").strip(),
        "story_mode": str(raw_row.get("Story_Mode") or raw_row.get("story_mode") or "SERIAL").strip(),
        "day_no": str(raw_row.get("Day_No") or raw_row.get("day_no") or "").strip(),
        "target_minutes": target_minutes,
        "topic": topic,
        "status": str(raw_row.get("Status") or raw_row.get("status") or "SCRIPT_READY").strip(),
        "script_link": script_link,
        "script_doc_id": extract_google_doc_id(script_link),
        "script_md": str(script_md or "").lstrip("\ufeff"),
    }


def _gas_download_text(gas_url: str, file_id: str, timeout: int = 45) -> Optional[str]:
    if not gas_url or not file_id or requests is None:
        return None
    try:
        r = requests.post(
            gas_url,
            json={"action": "download_visual_bank_image", "file_id": file_id},
            timeout=(15, timeout),
        )
        if r.status_code != 200:
            return None
        j = r.json()
        if not isinstance(j, dict) or not j.get("ok") or not j.get("base64"):
            return None
        mime = str(j.get("mime_type") or "").lower()
        raw = base64.b64decode(str(j["base64"]))
        if raw.startswith(b"%PDF") or "pdf" in mime:
            return None
        return raw.decode("utf-8", errors="replace").lstrip("\ufeff")
    except Exception:
        return None


def _gas_list_mode12_scripts(gas_url: str, timeout: int = 25) -> List[Dict[str, Any]]:
    if not gas_url or requests is None:
        return []
    try:
        r = requests.post(
            gas_url,
            json={"action": "list_visual_bank_images", "mode": VISUAL_BANK_SCRIPTS_MODE},
            timeout=(15, timeout),
        )
        if r.status_code != 200:
            return []
        j = r.json()
        if isinstance(j, dict) and j.get("ok") and isinstance(j.get("files"), list):
            return [it for it in j["files"] if isinstance(it, dict)]
    except Exception:
        pass
    return []


def _try_fetch_via_gas_native(gas_url: str, spreadsheet_id: str, sheet_name: str, timeout: int = 35) -> Optional[Dict[str, Any]]:
    if not gas_url or requests is None:
        return None
    try:
        r = requests.post(
            gas_url,
            json={
                "action": "mode12_story_queue_pop",
                "spreadsheet_id": spreadsheet_id,
                "sheet_name": sheet_name,
            },
            timeout=(15, timeout),
        )
        if r.status_code != 200:
            return None
        j = r.json()
        if not isinstance(j, dict) or not j.get("ok"):
            return None
        row = j.get("row") or j
        script_md = str(j.get("script_md") or "").lstrip("\ufeff").strip()
        if not script_md or "### SHOT" not in script_md:
            return None
        return _normalize_queue_entry(
            row,
            script_md,
            source="gas_native",
            spreadsheet_id=spreadsheet_id,
            sheet_name=sheet_name,
        )
    except Exception:
        return None


def find_story_row(rows: List[Dict[str, Any]], episode_id: str = "") -> Optional[Dict[str, Any]]:
    """Find a specific `EP_ID` row when `episode_id` is provided, else the first `SCRIPT_READY` row."""
    target = str(episode_id or "").strip().upper()
    if target:
        for idx, row in enumerate(rows or [], start=2):
            if not isinstance(row, dict):
                continue
            ep = str(row.get("EP_ID") or row.get("ep_id") or "").strip().upper()
            if ep == target:
                out = dict(row)
                out.setdefault("row_index", idx)
                return out
        return None
    return find_first_script_ready(rows)


def _try_fetch_via_gas_visual_bank(
    gas_url: str,
    spreadsheet_id: str,
    sheet_name: str,
    *,
    episode_id: str = "",
) -> Optional[Dict[str, Any]]:
    """Read `AFS_Visual_Bank/01_mode12_scripts/story_queue.json` & `<EP_ID>_script.md` via deployed GAS V7.6."""
    files = _gas_list_mode12_scripts(gas_url)
    if not files:
        return None
    by_name = {str(f.get("name") or "").strip().lower(): f for f in files if f.get("id")}
    q_file = by_name.get(VISUAL_BANK_QUEUE_FILENAME) or by_name.get("mode12_story_queue.json")
    ready_row: Optional[Dict[str, Any]] = None
    if q_file:
        q_txt = _gas_download_text(gas_url, str(q_file["id"]))
        if q_txt:
            try:
                q_data = json.loads(q_txt)
                rows = q_data.get("rows") if isinstance(q_data, dict) else (q_data if isinstance(q_data, list) else [])
                ready_row = find_story_row(rows, episode_id=episode_id)
            except Exception:
                ready_row = None
    if not ready_row:
        if episode_id:
            ready_row = {"EP_ID": str(episode_id).strip(), "Status": "SCRIPT_READY", "Target_Minutes": 8, "row_index": 2}
        else:
            return None
    ep_id = str(ready_row.get("EP_ID") or ready_row.get("ep_id") or episode_id or "").strip()
    cand_names = [
        f"{ep_id}_script.md".lower(),
        f"{ep_id}.md".lower(),
        str(ready_row.get("script_filename") or "").strip().lower(),
    ]
    script_file = next((by_name[nm] for nm in cand_names if nm and nm in by_name), None)
    if not script_file:
        return None
    script_md = _gas_download_text(gas_url, str(script_file["id"]))
    if not script_md or "### SHOT" not in script_md:
        return None
    entry = _normalize_queue_entry(
        ready_row,
        script_md,
        source="gas_visual_bank",
        spreadsheet_id=spreadsheet_id,
        sheet_name=sheet_name,
    )
    if q_file:
        entry["queue_file_id"] = str(q_file["id"])
    entry["script_file_id"] = str(script_file["id"])
    return entry


def _try_fetch_via_gdrive_cli(
    spreadsheet_id: str,
    sheet_name: str,
    *,
    episode_id: str = "",
) -> Optional[Dict[str, Any]]:
    """Fallback using local `gdrive` CLI when authenticated in environment."""
    if not spreadsheet_id or not shutil.which("gdrive"):
        return None
    try:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            tsv_p = td_p / "queue.tsv"
            r1 = subprocess.run(
                ["gdrive", "readonly", "export", spreadsheet_id, str(tsv_p), "--format", "tsv"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if r1.returncode != 0 or not tsv_p.is_file():
                return None
            rows = parse_tsv_queue_rows(tsv_p.read_text(encoding="utf-8", errors="replace"))
            ready = find_story_row(rows, episode_id=episode_id)
            if not ready:
                return None
            doc_id = extract_google_doc_id(str(ready.get("Script_Link") or ""))
            if not doc_id:
                return None
            md_p = td_p / "script.txt"
            r2 = subprocess.run(
                ["gdrive", "readonly", "export", doc_id, str(md_p), "--format", "txt"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if r2.returncode != 0 or not md_p.is_file():
                return None
            script_md = md_p.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
            if "### SHOT" not in script_md:
                return None
            return _normalize_queue_entry(
                ready,
                script_md,
                source="gdrive_cli",
                spreadsheet_id=spreadsheet_id,
                sheet_name=sheet_name,
            )
    except Exception:
        return None


def fetch_next_ready_story(
    *,
    spreadsheet_id: str = "",
    sheet_name: str = DEFAULT_MODE12_QUEUE_TAB,
    gas_url: str = "",
    allow_gdrive_cli: bool = True,
    episode_id: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Fetch the requested `episode_id` (if given) or the first `Status = SCRIPT_READY` row
    from `Mode12_Story_Queue` -> `Story_Queue` and download its `*_script.md` from Google Drive.
    Returns `None` gracefully if no queue credentials/items are available.
    """
    eff_sheet_id = (
        str(spreadsheet_id or "").strip()
        or os.getenv("MODE12_QUEUE_SHEET_ID", "").strip()
        or DEFAULT_MODE12_QUEUE_SHEET_ID
    )
    eff_tab = str(sheet_name or DEFAULT_MODE12_QUEUE_TAB).strip() or DEFAULT_MODE12_QUEUE_TAB
    eff_gas = str(gas_url or "").strip() or os.getenv("DHARMA_GAS_URL", "").strip()
    eff_ep = str(episode_id or os.getenv("MODE12_EPISODE_ID", "")).strip()

    if eff_gas:
        if not eff_ep:
            hit = _try_fetch_via_gas_native(eff_gas, eff_sheet_id, eff_tab)
            if hit:
                print(f"📋 [Mode 12 Story Queue] Loaded {hit['ep_id']} via GAS native bridge: {hit['topic']}", flush=True)
                return hit
        hit = _try_fetch_via_gas_visual_bank(eff_gas, eff_sheet_id, eff_tab, episode_id=eff_ep)
        if hit:
            print(f"📋 [Mode 12 Story Queue] Loaded {hit['ep_id']} via GAS Drive bridge: {hit['topic']}", flush=True)
            return hit

    if allow_gdrive_cli:
        hit = _try_fetch_via_gdrive_cli(eff_sheet_id, eff_tab, episode_id=eff_ep)
        if hit:
            print(f"📋 [Mode 12 Story Queue] Loaded {hit['ep_id']} via gdrive CLI: {hit['topic']}", flush=True)
            return hit

    return None


def mark_story_rendered(
    entry: Dict[str, Any],
    *,
    drive_url: str = "",
    status: str = "RENDERED",
    gas_url: str = "",
) -> bool:
    """Update the processed `Story_Queue` row `Status` -> `RENDERED` via GAS bridge."""
    if not isinstance(entry, dict) or not entry.get("ep_id"):
        return False
    eff_gas = str(gas_url or "").strip() or os.getenv("DHARMA_GAS_URL", "").strip()
    if not eff_gas or requests is None:
        return False

    ep_id = str(entry["ep_id"]).strip()
    sheet_id = str(entry.get("spreadsheet_id") or DEFAULT_MODE12_QUEUE_SHEET_ID).strip()
    sheet_tab = str(entry.get("sheet_name") or DEFAULT_MODE12_QUEUE_TAB).strip()
    row_index = int(entry.get("row_index") or 2)

    # 1) Native GAS Sheet status update
    updated_native = False
    try:
        r = requests.post(
            eff_gas,
            json={
                "action": "mode12_story_queue_update",
                "spreadsheet_id": sheet_id,
                "sheet_name": sheet_tab,
                "ep_id": ep_id,
                "row_index": row_index,
                "status": status,
                "drive_url": drive_url,
            },
            timeout=(15, 30),
        )
        if r.status_code == 200:
            j = r.json()
            if isinstance(j, dict) and j.get("ok"):
                updated_native = True
                print(f"✅ [Mode 12 Story Queue] Updated Sheet {ep_id} Status -> {status}", flush=True)
    except Exception:
        pass

    # 2) Mirror update into AFS_Visual_Bank/01_mode12_scripts/story_queue.json so GAS Drive bridge stays in sync
    updated_mirror = False
    try:
        files = _gas_list_mode12_scripts(eff_gas)
        by_name = {str(f.get("name") or "").strip().lower(): f for f in files if f.get("id")}
        q_file = by_name.get(VISUAL_BANK_QUEUE_FILENAME)
        if q_file:
            q_txt = _gas_download_text(eff_gas, str(q_file["id"]))
            if q_txt:
                q_obj = json.loads(q_txt)
                rows = q_obj.get("rows") if isinstance(q_obj, dict) else (q_obj if isinstance(q_obj, list) else [])
                changed = False
                for row in rows:
                    if isinstance(row, dict) and str(row.get("EP_ID") or row.get("ep_id") or "").strip() == ep_id:
                        row["Status"] = status
                        row["Rendered_At"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        if drive_url:
                            row["Drive_Link"] = drive_url
                        changed = True
                if changed:
                    new_payload = (
                        q_obj
                        if isinstance(q_obj, dict)
                        else {"spreadsheet_id": sheet_id, "sheet_name": sheet_tab, "rows": rows}
                    )
                    b64 = base64.b64encode(
                        (json.dumps(new_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                    ).decode("ascii")
                    ru = requests.post(
                        eff_gas,
                        json={
                            "action": "upload_visual_bank_image",
                            "mode": VISUAL_BANK_SCRIPTS_MODE,
                            "filename": VISUAL_BANK_QUEUE_FILENAME,
                            "mime_type": "application/json",
                            "base64": b64,
                            "replace_existing": True,
                            "dedupe_policy": "archive_or_replace",
                        },
                        timeout=(15, 45),
                    )
                    if ru.status_code == 200 and isinstance(ru.json(), dict) and ru.json().get("ok"):
                        updated_mirror = True
                        print(f"✅ [Mode 12 Story Queue] Updated Drive queue mirror {ep_id} Status -> {status}", flush=True)
    except Exception as ex:
        print(f"⚠️ [Mode 12 Story Queue] Mirror status update warning: {str(ex)[:90]}", flush=True)

    return updated_native or updated_mirror
