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


def build_episode_id_candidates(
    series_slot: str = "AUTO_NEXT",
    ep_no: str = "AUTO_NEXT",
) -> List[str]:
    """
    Build ordered candidate Episode IDs for `(series_slot, ep_no)` against the live GAS/Drive queue:
    - `AUTO_NEXT` + `AUTO_NEXT` -> `[]` (pop next `SCRIPT_READY` row)
    - Specific `series_slot` + `AUTO_NEXT` -> `[]` (pop next `SCRIPT_READY` row matching `series_slot`)
    - `AUTO_NEXT` + specific `ep_no` -> defaults slot to `S01` -> `['S01_DAY{n:02d}', 'S01_EP{n:02d}']`
    - Specific `series_slot` + `ep_no`:
      - `ONESHOT` -> `['OS{n:02d}_EP01', 'ONESHOT_{n:02d}', 'ONESHOT_DAY{n:02d}', 'ONESHOT_EP{n:02d}']`
      - Other slot (e.g. `S01`..`S05`) -> `[f'{slot}_DAY{n:02d}', f'{slot}_EP{n:02d}']`
    """
    slot = str(series_slot or "").strip().upper()
    ep_raw = str(ep_no or "").strip().upper()
    if not ep_raw or ep_raw == "AUTO_NEXT":
        return []
    m = re.search(r"(\d+)", ep_raw)
    if not m:
        return []
    n = int(m.group(1))
    if n <= 0:
        return []
    if not slot or slot == "AUTO_NEXT":
        slot = "S01"
    if slot == "ONESHOT":
        return [
            f"OS{n:02d}_EP01",
            f"ONESHOT_{n:02d}",
            f"ONESHOT_DAY{n:02d}",
            f"ONESHOT_EP{n:02d}",
        ]
    return [f"{slot}_DAY{n:02d}", f"{slot}_EP{n:02d}"]


def row_matches_series_slot(row: Dict[str, Any], series_slot: str) -> bool:
    """Return True if a `Story_Queue` row belongs to `series_slot` (or if `series_slot` is empty/AUTO_NEXT)."""
    slot = str(series_slot or "").strip().upper()
    if not slot or slot == "AUTO_NEXT":
        return True
    if not isinstance(row, dict):
        return False
    ep = str(row.get("EP_ID") or row.get("ep_id") or "").strip().upper()
    sg = str(row.get("Series_Group") or row.get("series_group") or "").strip().upper()
    sm = str(row.get("Story_Mode") or row.get("story_mode") or "").strip().upper()
    if slot == "ONESHOT":
        return (
            ep.startswith(("OS", "ONESHOT"))
            or sg in ("ONESHOT", "ONE_SHOT")
            or sg.startswith(("ONESHOT", "OS"))
            or sm in ("ONESHOT", "ONE_SHOT")
        )
    prefix_re = re.compile(rf"^{re.escape(slot)}(?:[_\-\s]|$)")
    return bool(prefix_re.match(ep) or prefix_re.match(sg))


def find_first_script_ready(rows: List[Dict[str, Any]], series_slot: str = "") -> Optional[Dict[str, Any]]:
    """Return the first row whose `Status` is `SCRIPT_READY` (optionally filtered by `series_slot`)."""
    for idx, row in enumerate(rows or [], start=2):
        if not isinstance(row, dict):
            continue
        status = str(row.get("Status") or row.get("status") or "").strip().upper()
        if status == "SCRIPT_READY" and row_matches_series_slot(row, series_slot):
            out = dict(row)
            out.setdefault("row_index", idx)
            return out
    return None


DEFAULT_DIRECTOR_STYLE = "lhoplay_hybrid"
DEFAULT_VOICE_MODE = "PER_CHAR_BLOCK"
DEFAULT_FLUX_INSERT_BUDGET = 4
DEFAULT_CAMERA_PACE_SEC = 4.0


def parse_repair_shots(raw: Any) -> List[str]:
    """Parse comma/semicolon/whitespace-separated shot IDs (e.g. 'ch02_s03, ch03_s01') into a clean deduplicated list."""
    if isinstance(raw, (list, tuple, set)):
        tokens = [str(x or "").strip() for x in raw]
    else:
        tokens = re.split(r"[\s,;]+", str(raw or "").strip())
    out: List[str] = []
    seen = set()
    for tok in tokens:
        t = tok.strip()
        if not t or t.upper() in ("NONE", "NULL", "N/A", "-"):
            continue
        key = t.lower()
        if key not in seen:
            seen.add(key)
            out.append(t)
    return out


def _get_row_ci(raw_row: Dict[str, Any], *names: str) -> Any:
    """Case-insensitive / underscore-tolerant row lookup for optional Sheet columns."""
    if not isinstance(raw_row, dict):
        return ""
    for nm in names:
        if nm in raw_row and str(raw_row[nm] or "").strip() != "":
            return raw_row[nm]
    lower_map = {str(k).strip().lower().replace(" ", "_"): v for k, v in raw_row.items() if k is not None}
    for nm in names:
        key = nm.strip().lower().replace(" ", "_")
        if key in lower_map and str(lower_map[key] or "").strip() != "":
            return lower_map[key]
    return ""


def _normalize_queue_entry(raw_row: Dict[str, Any], script_md: str, *, source: str, spreadsheet_id: str, sheet_name: str) -> Dict[str, Any]:
    ep_id = str(raw_row.get("EP_ID") or raw_row.get("ep_id") or "").strip()
    topic = str(raw_row.get("Topic") or raw_row.get("topic") or "").strip()
    script_link = str(raw_row.get("Script_Link") or raw_row.get("script_link") or "").strip()
    raw_mins = raw_row.get("Target_Minutes") or raw_row.get("target_minutes") or 8
    try:
        target_minutes = max(1, int(float(str(raw_mins).strip())))
    except (TypeError, ValueError):
        target_minutes = 8

    # Optional columns L:Q (100% backward-compatible defaults when absent or blank)
    director_style = str(_get_row_ci(raw_row, "Director_Style", "director_style") or DEFAULT_DIRECTOR_STYLE).strip() or DEFAULT_DIRECTOR_STYLE
    voice_mode = str(_get_row_ci(raw_row, "Voice_Mode", "voice_mode") or DEFAULT_VOICE_MODE).strip().upper() or DEFAULT_VOICE_MODE
    raw_flux_budget = _get_row_ci(raw_row, "FLUX_Insert_Budget", "flux_insert_budget")
    try:
        flux_insert_budget = max(0, min(20, int(float(str(raw_flux_budget).strip())))) if str(raw_flux_budget).strip() != "" else DEFAULT_FLUX_INSERT_BUDGET
    except (TypeError, ValueError):
        flux_insert_budget = DEFAULT_FLUX_INSERT_BUDGET
    raw_pace = _get_row_ci(raw_row, "Camera_Pace_Sec", "camera_pace_sec")
    try:
        camera_pace_sec = max(2.0, min(12.0, float(str(raw_pace).strip()))) if str(raw_pace).strip() != "" else DEFAULT_CAMERA_PACE_SEC
    except (TypeError, ValueError):
        camera_pace_sec = DEFAULT_CAMERA_PACE_SEC
    director_notes = str(_get_row_ci(raw_row, "Director_Notes", "director_notes") or "").strip()
    raw_repair = _get_row_ci(raw_row, "Repair_Shots", "repair_shots")
    repair_shots = parse_repair_shots(raw_repair)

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
        # Columns L:Q Hybrid LHOPLAY Director Metadata
        "director_style": director_style,
        "voice_mode": voice_mode,
        "flux_insert_budget": flux_insert_budget,
        "camera_pace_sec": camera_pace_sec,
        "director_notes": director_notes,
        "repair_shots": repair_shots,
        "repair_shots_raw": ",".join(repair_shots),
    }


_SHOT_HEADER_RE = re.compile(r"(?im)^###\s+SHOT\b")


def _has_shot_headers(script_md: str) -> bool:
    return bool(_SHOT_HEADER_RE.search(str(script_md or "")))


def _download_public_gdoc_txt(doc_id: str, timeout: int = 30) -> Optional[str]:
    """Fallback plain-text export for link-shared Google Docs when GAS getBlob returns PDF."""
    if not doc_id or requests is None:
        return None
    try:
        url = f"https://docs.google.com/document/d/{doc_id}/export?format=txt"
        r = requests.get(url, timeout=(10, timeout))
        if r.status_code != 200:
            return None
        ctype = str(r.headers.get("content-type") or "").lower()
        txt = r.text.lstrip("\ufeff")
        if "text/html" in ctype or txt.lstrip().startswith("<!DOCTYPE") or "<html" in txt[:300].lower():
            return None
        return txt
    except Exception:
        return None


def _gas_download_text(gas_url: str, file_id: str, timeout: int = 45) -> Optional[str]:
    if not gas_url or not file_id or requests is None:
        return None
    last_err = ""
    for attempt in range(2):
        try:
            r = requests.post(
                gas_url,
                json={"action": "download_visual_bank_image", "file_id": file_id},
                timeout=(15, timeout),
            )
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}"
                continue
            j = r.json()
            if not isinstance(j, dict) or not j.get("ok") or not j.get("base64"):
                last_err = f"gas_err={j.get('error') if isinstance(j, dict) else 'non_dict'}"
                break
            mime = str(j.get("mime_type") or "").lower()
            raw = base64.b64decode(str(j["base64"]))
            if raw.startswith(b"%PDF") or "pdf" in mime:
                last_err = f"returned_pdf(mime={mime})"
                break
            return raw.decode("utf-8", errors="replace").lstrip("\ufeff")
        except Exception as ex:
            last_err = str(ex)[:90]
    if last_err:
        print(f"  ⚠️ [Mode 12 Story Queue] GAS download file_id={file_id[:16]}... failed: {last_err}", flush=True)
    return None


def _gas_list_mode12_scripts(gas_url: str, timeout: int = 30, mode: str = VISUAL_BANK_SCRIPTS_MODE) -> List[Dict[str, Any]]:
    if not gas_url or requests is None:
        return []
    last_err = ""
    for attempt in range(2):
        try:
            r = requests.post(
                gas_url,
                json={"action": "list_visual_bank_images", "mode": mode},
                timeout=(15, timeout),
            )
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}"
                continue
            j = r.json()
            if isinstance(j, dict) and j.get("ok") and isinstance(j.get("files"), list):
                return [it for it in j["files"] if isinstance(it, dict)]
            last_err = f"gas_err={j.get('error') if isinstance(j, dict) else 'non_dict'}"
            break
        except Exception as ex:
            last_err = str(ex)[:90]
    if last_err:
        print(f"  ⚠️ [Mode 12 Story Queue] GAS list Visual Bank mode='{mode}' failed: {last_err}", flush=True)
    return []


def _try_fetch_via_gas_native(
    gas_url: str,
    spreadsheet_id: str,
    sheet_name: str,
    timeout: int = 35,
    *,
    episode_id: str = "",
    series_slot: str = "",
) -> Optional[Dict[str, Any]]:
    if not gas_url or requests is None:
        return None
    target_ep = str(episode_id or "").strip().upper()
    target_slot = str(series_slot or "").strip().upper()
    if target_slot == "AUTO_NEXT":
        target_slot = ""
    try:
        payload: Dict[str, Any] = {
            "action": "mode12_story_queue_pop",
            "spreadsheet_id": spreadsheet_id,
            "sheet_name": sheet_name,
        }
        if target_ep:
            payload["episode_id"] = target_ep
        if target_slot:
            payload["series_slot"] = target_slot
        r = requests.post(gas_url, json=payload, timeout=(15, timeout))
        if r.status_code != 200:
            print(f"  ℹ️ [Mode 12 Story Queue] GAS native pop HTTP {r.status_code}", flush=True)
            return None
        j = r.json()
        if not isinstance(j, dict) or not j.get("ok"):
            err = j.get("error") if isinstance(j, dict) else "non_dict"
            if target_ep:
                print(f"  ℹ️ [Mode 12 Story Queue] GAS native pop ({target_ep}) returned ok=false: {err}", flush=True)
            return None
        row = j.get("row") or j
        got_ep = str(row.get("EP_ID") or row.get("ep_id") or "").strip().upper()
        if target_ep and got_ep and got_ep != target_ep:
            print(
                f"  ℹ️ [Mode 12 Story Queue] GAS native pop returned '{got_ep}' (requested '{target_ep}') -> falling through to Drive bridge",
                flush=True,
            )
            return None
        if not target_ep and target_slot and not row_matches_series_slot(row, target_slot):
            print(
                f"  ℹ️ [Mode 12 Story Queue] GAS native pop returned '{got_ep}' (requested slot '{target_slot}') -> falling through to Drive bridge",
                flush=True,
            )
            return None
        script_md = str(j.get("script_md") or "").lstrip("\ufeff").strip()
        if not script_md or not _has_shot_headers(script_md):
            if target_ep:
                print(
                    f"  ⚠️ [Mode 12 Story Queue] GAS native pop ({target_ep}) script missing '### SHOT' headers (len={len(script_md)})",
                    flush=True,
                )
            return None
        return _normalize_queue_entry(
            row,
            script_md,
            source="gas_native",
            spreadsheet_id=spreadsheet_id,
            sheet_name=sheet_name,
        )
    except Exception as ex:
        if target_ep:
            print(f"  ℹ️ [Mode 12 Story Queue] GAS native pop ({target_ep}) error: {str(ex)[:90]}", flush=True)
        return None


def find_story_row(
    rows: List[Dict[str, Any]],
    episode_id: str = "",
    series_slot: str = "",
) -> Optional[Dict[str, Any]]:
    """Find a specific `EP_ID` row when `episode_id` is provided, else the first `SCRIPT_READY` row (optionally matching `series_slot`)."""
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
    return find_first_script_ready(rows, series_slot=series_slot)


def _match_episode_script_file(
    files: List[Dict[str, Any]],
    ep_id: str,
    ready_row: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Match `<EP_ID>_script.md` in a Drive file list (exact first, then normalized prefix/token match)."""
    if not files or not ep_id:
        return None
    by_name = {str(f.get("name") or "").strip().lower(): f for f in files if f.get("id")}
    ep_low = str(ep_id).strip().lower()
    row = ready_row or {}
    cand_names = [
        f"{ep_low}_script.md",
        f"{ep_low}.md",
        f"{ep_low}_script.txt",
        f"{ep_low}.txt",
        f"{ep_low}_script",
        str(row.get("script_filename") or "").strip().lower(),
        str(row.get("filename") or "").strip().lower(),
    ]
    for nm in cand_names:
        if nm and nm in by_name:
            return by_name[nm]

    # Secondary flexible match: e.g. `S01_DAY02_Day2_script.md`, `S01_DAY02 - Title.md`, `S01_DAY02_script.md.txt`
    ep_token_re = re.compile(rf"^{re.escape(ep_low)}(?:[\s._-]|$)", re.IGNORECASE)
    scored: List[tuple[int, Dict[str, Any]]] = []
    for f in files:
        if not f.get("id"):
            continue
        nm = str(f.get("name") or "").strip().lower()
        if not nm or nm.endswith(".json") or nm.endswith((".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mp3", ".wav")):
            continue
        if ep_token_re.match(nm):
            score = 0
            if "script" in nm:
                score += 4
            if nm.endswith(".md"):
                score += 3
            elif nm.endswith(".txt"):
                score += 2
            scored.append((score, f))
    if scored:
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[0][1]
    return None


def _try_fetch_via_gas_visual_bank(
    gas_url: str,
    spreadsheet_id: str,
    sheet_name: str,
    *,
    episode_id: str = "",
    series_slot: str = "",
    _list_cache: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Optional[Dict[str, Any]]:
    """Read `AFS_Visual_Bank/01_mode12_scripts/story_queue.json` & `<EP_ID>_script.md` via deployed GAS V7.6."""
    if _list_cache is not None and VISUAL_BANK_SCRIPTS_MODE in _list_cache:
        files = _list_cache[VISUAL_BANK_SCRIPTS_MODE]
    else:
        files = _gas_list_mode12_scripts(gas_url, mode=VISUAL_BANK_SCRIPTS_MODE)
        if _list_cache is not None:
            _list_cache[VISUAL_BANK_SCRIPTS_MODE] = files
    if not files:
        print(
            f"  ⚠️ [Mode 12 Story Queue] Visual Bank '{VISUAL_BANK_SCRIPTS_MODE}' returned 0 files",
            flush=True,
        )
        if not episode_id:
            return None

    by_name = {str(f.get("name") or "").strip().lower(): f for f in files if f.get("id")}
    q_file = by_name.get(VISUAL_BANK_QUEUE_FILENAME) or by_name.get("mode12_story_queue.json")
    ready_row: Optional[Dict[str, Any]] = None
    seen_queue_eps: List[str] = []
    if q_file:
        q_txt = _gas_download_text(gas_url, str(q_file["id"]))
        if q_txt:
            try:
                q_data = json.loads(q_txt)
                rows = q_data.get("rows") if isinstance(q_data, dict) else (q_data if isinstance(q_data, list) else [])
                seen_queue_eps = [
                    f"{str(r.get('EP_ID') or r.get('ep_id') or '?').strip()}:{str(r.get('Status') or r.get('status') or '?').strip()}"
                    for r in rows
                    if isinstance(r, dict)
                ]
                ready_row = find_story_row(rows, episode_id=episode_id, series_slot=series_slot)
            except Exception as ex:
                print(f"  ⚠️ [Mode 12 Story Queue] Failed to parse {VISUAL_BANK_QUEUE_FILENAME}: {str(ex)[:90]}", flush=True)
                ready_row = None

    if not ready_row:
        if episode_id:
            ready_row = {"EP_ID": str(episode_id).strip(), "Status": "SCRIPT_READY", "Target_Minutes": 8, "row_index": 2}
        else:
            if seen_queue_eps:
                slot_note = f" matching slot '{series_slot}'" if series_slot and series_slot.upper() != "AUTO_NEXT" else ""
                print(
                    f"  ℹ️ [Mode 12 Story Queue] No SCRIPT_READY row{slot_note} in {VISUAL_BANK_QUEUE_FILENAME} (rows: {', '.join(seen_queue_eps[:10])})",
                    flush=True,
                )
            return None

    ep_id = str(ready_row.get("EP_ID") or ready_row.get("ep_id") or episode_id or "").strip()
    script_file = _match_episode_script_file(files, ep_id, ready_row=ready_row)

    # Secondary scan across root AFS_Visual_Bank in case script was uploaded into a sibling folder
    if not script_file and ep_id:
        if _list_cache is not None and "" in _list_cache:
            all_bank_files = _list_cache[""]
        else:
            all_bank_files = _gas_list_mode12_scripts(gas_url, mode="")
            if _list_cache is not None:
                _list_cache[""] = all_bank_files
        if all_bank_files:
            script_file = _match_episode_script_file(all_bank_files, ep_id, ready_row=ready_row)
            if script_file:
                print(
                    f"  📋 [Mode 12 Story Queue] Found '{script_file.get('rel_path') or script_file.get('name')}' outside '{VISUAL_BANK_SCRIPTS_MODE}'",
                    flush=True,
                )

    script_md: Optional[str] = None
    script_file_id = ""
    if script_file:
        script_file_id = str(script_file["id"])
        script_md = _gas_download_text(gas_url, script_file_id)
        if not script_md:
            script_md = _download_public_gdoc_txt(script_file_id)

    # Fallback: if row has a Google Docs / Drive `Script_Link`, try downloading that ID directly
    if not script_md:
        link_doc_id = extract_google_doc_id(str(ready_row.get("Script_Link") or ready_row.get("script_link") or ""))
        if link_doc_id and link_doc_id != script_file_id:
            script_md = _gas_download_text(gas_url, link_doc_id) or _download_public_gdoc_txt(link_doc_id)
            if script_md:
                script_file_id = link_doc_id

    if not script_md:
        sample_names = [str(f.get("name") or "") for f in files[:20]]
        print(
            f"  ⚠️ [Mode 12 Story Queue] Script for '{ep_id}' NOT found/readable in Drive Visual Bank "
            f"('{VISUAL_BANK_SCRIPTS_MODE}' has {len(files)} files: {sample_names}; "
            f"queue rows: {seen_queue_eps[:10]})",
            flush=True,
        )
        return None

    if not _has_shot_headers(script_md):
        preview = script_md[:120].replace("\n", " ")
        print(
            f"  ⚠️ [Mode 12 Story Queue] Downloaded script for '{ep_id}' (len={len(script_md)}) has NO '### SHOT' headers! Preview: {preview!r}",
            flush=True,
        )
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
    if script_file_id:
        entry["script_file_id"] = script_file_id
    return entry


def _try_fetch_via_gdrive_cli(
    spreadsheet_id: str,
    sheet_name: str,
    *,
    episode_id: str = "",
    series_slot: str = "",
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
            ready = find_story_row(rows, episode_id=episode_id, series_slot=series_slot)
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
            if not _has_shot_headers(script_md):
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
    series_slot: str = "",
    ep_no: str = "",
    candidate_episode_ids: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Fetch the requested episode from `Mode12_Story_Queue` -> `Story_Queue` directly against the
    already-deployed live `MODE12_GAS_URL` (zero GAS redeploy needed):
    - Explicit `episode_id` or `candidate_episode_ids` (or derived from `series_slot` + `ep_no`):
      probes candidate IDs in exact order until found.
    - Specific `series_slot` + `AUTO_NEXT`: pops next `SCRIPT_READY` row matching that `series_slot`.
    - `AUTO_NEXT` + `AUTO_NEXT`: pops next `SCRIPT_READY` row from `Story_Queue`.
    Returns `None` gracefully if no queue credentials/items are available.
    """
    eff_sheet_id = (
        str(spreadsheet_id or "").strip()
        or os.getenv("MODE12_QUEUE_SHEET_ID", "").strip()
        or DEFAULT_MODE12_QUEUE_SHEET_ID
    )
    eff_tab = str(sheet_name or DEFAULT_MODE12_QUEUE_TAB).strip() or DEFAULT_MODE12_QUEUE_TAB
    eff_gas = (
        str(gas_url or "").strip()
        or os.getenv("MODE12_GAS_URL", "").strip()
        or os.getenv("DHARMA_GAS_URL", "").strip()
    )
    eff_slot = str(series_slot or "").strip().upper()
    if eff_slot == "AUTO_NEXT":
        eff_slot = ""
    eff_ep_no = str(ep_no or "").strip().upper()
    if eff_ep_no == "AUTO_NEXT":
        eff_ep_no = ""

    raw_ep = str(episode_id or os.getenv("MODE12_EPISODE_ID", "")).strip()
    if raw_ep.upper() == "AUTO_NEXT":
        raw_ep = ""

    probe_ids: List[str] = []
    if candidate_episode_ids:
        for cid in candidate_episode_ids:
            c = str(cid or "").strip()
            if c and c.upper() != "AUTO_NEXT" and c not in probe_ids:
                probe_ids.append(c)
    elif raw_ep:
        probe_ids = [raw_ep]
    elif eff_ep_no:
        probe_ids = build_episode_id_candidates(eff_slot or "AUTO_NEXT", eff_ep_no)

    vb_cache: Dict[str, List[Dict[str, Any]]] = {}

    def _fetch_one(target_ep: str, target_slot: str) -> Optional[Dict[str, Any]]:
        if eff_gas:
            hit = _try_fetch_via_gas_native(
                eff_gas,
                eff_sheet_id,
                eff_tab,
                episode_id=target_ep,
                series_slot=target_slot,
            )
            if hit:
                print(f"📋 [Mode 12 Story Queue] Loaded {hit['ep_id']} via GAS native bridge: {hit['topic']}", flush=True)
                return hit
            hit = _try_fetch_via_gas_visual_bank(
                eff_gas,
                eff_sheet_id,
                eff_tab,
                episode_id=target_ep,
                series_slot=target_slot,
                _list_cache=vb_cache,
            )
            if hit:
                print(f"📋 [Mode 12 Story Queue] Loaded {hit['ep_id']} via GAS Drive bridge: {hit['topic']}", flush=True)
                return hit
        elif target_ep or target_slot:
            label = target_ep or f"slot={target_slot}"
            print(
                f"  ⚠️ [Mode 12 Story Queue] DHARMA_GAS_URL is NOT set; cannot query GAS Drive bridge for '{label}'",
                flush=True,
            )

        if allow_gdrive_cli:
            hit = _try_fetch_via_gdrive_cli(
                eff_sheet_id,
                eff_tab,
                episode_id=target_ep,
                series_slot=target_slot,
            )
            if hit:
                print(f"📋 [Mode 12 Story Queue] Loaded {hit['ep_id']} via gdrive CLI: {hit['topic']}", flush=True)
                return hit
        return None

    if probe_ids:
        print(
            f"🔎 [Mode 12 Story Queue] Probing candidate episode ID(s) {probe_ids} "
            f"(gas_url={'SET' if eff_gas else 'EMPTY'}, sheet={eff_sheet_id[:12]}...)",
            flush=True,
        )
        for cand_ep in probe_ids:
            hit = _fetch_one(cand_ep, "")
            if hit:
                return hit
        print(
            f"❌ [Mode 12 Story Queue] Could not fetch any candidate in {probe_ids} from GAS native, "
            f"Drive Visual Bank ('{VISUAL_BANK_SCRIPTS_MODE}'), or gdrive CLI.",
            flush=True,
        )
        return None

    if eff_slot:
        print(
            f"🔎 [Mode 12 Story Queue] Popping next SCRIPT_READY row for series_slot='{eff_slot}' "
            f"(gas_url={'SET' if eff_gas else 'EMPTY'}, sheet={eff_sheet_id[:12]}...)",
            flush=True,
        )
    hit = _fetch_one("", eff_slot)
    if not hit and eff_slot:
        print(
            f"❌ [Mode 12 Story Queue] No SCRIPT_READY episode found for series_slot='{eff_slot}'.",
            flush=True,
        )
    return hit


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
