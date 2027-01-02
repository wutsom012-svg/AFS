# -*- coding: utf-8 -*-
# Anime-Studio-Factory V12.2 — Shared Media Core (Single Source of Truth)
# รวมโค้ดกลางที่เคยเขียนซ้ำ 4 เอนจิน: Gemini Keys, TTS 429 Cooldown, CF FLUX Fail-Fast, FFprobe & Telegram Delivery
from __future__ import annotations

import base64
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import requests

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from gemini_client import (  # noqa: E402
    API_BASE_GEMINI,
    BLOCKED_PAID_SUFFIXES,
    DEFAULT_TEXT_MODELS,
    PRIMARY_TEXT_MODELS,
    TIER_STORY_SCRIPT,
    extract_gemini_text,
    generate_content_with_rotation,
    get_free_gemini_keys,
    get_paid_fallback_gemini_keys,
    redact_key_error,
)

_TTS_COOLDOWN_LOCK = threading.Lock()
_TTS_COOLDOWN_UNTIL: Dict[str, float] = {}

_CF_POOL_LOCK = threading.Lock()
_CF_DEAD_INDICES: set = set()
_CF_CURSOR = 0


def load_cf_accounts() -> List[Tuple[str, str]]:
    accounts: List[Tuple[str, str]] = []
    seen = set()
    raw_pool = os.environ.get("CF_ACCOUNTS", "").strip()
    if raw_pool:
        for item in re.split(r"[\n,;]+", raw_pool):
            item = item.strip()
            if ":" in item:
                aid, tok = item.split(":", 1)
                aid, tok = aid.strip(), tok.strip()
                if aid and tok and aid not in seen:
                    accounts.append((aid, tok))
                    seen.add(aid)
    s_id = os.environ.get("CF_ACCOUNT_ID", "").strip()
    s_tk = os.environ.get("CF_API_TOKEN", "").strip()
    if s_id and s_tk and s_id not in seen:
        accounts.append((s_id, s_tk))
    return accounts


def write_raw_audio_to_wav(raw_bytes: bytes, mime: str, out_wav: Path) -> None:
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    low = str(mime or "").lower()
    if "wav" in low or raw_bytes[:4] == b"RIFF":
        out_wav.write_bytes(raw_bytes)
        return
    rate_m = re.search(r"rate=(\d+)", low)
    sr = int(rate_m.group(1)) if rate_m else 24000
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(raw_bytes)


def probe_media_duration(media_path: Path, default: float = 0.0, min_dur: float = 0.0) -> float:
    """Probe audio/video duration in seconds via ffprobe, returning `default` on failure."""
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            text=True,
            timeout=12,
        ).strip()
        if out:
            return max(min_dur, float(out))
    except Exception:
        pass
    return default


def build_thai_tts_audio_filter(
    *,
    trim_silence: bool = True,
    speed: float = 1.0,
    pad_tail: float = 0.45,
    highpass_hz: int = 80,
    fade_in_sec: float = 0.015,
    loudnorm: bool = True,
    threshold_db: int = -46,
    lead_silence_sec: float = 0.04,
    tail_silence_sec: float = 0.14,
) -> str:
    """Build tail-safe Thai TTS FFmpeg audio filter chain (-46dB threshold + 100-140ms tail guard)."""
    parts: List[str] = []
    if trim_silence:
        parts.append(
            f"silenceremove=start_periods=1:start_duration=0.02:start_threshold={int(threshold_db)}dB:start_silence={lead_silence_sec:.2f}"
        )
        parts.append("areverse")
        parts.append(
            f"silenceremove=start_periods=1:start_duration=0.04:start_threshold={int(threshold_db)}dB:start_silence={tail_silence_sec:.2f}"
        )
        parts.append("areverse")
    if speed and abs(float(speed) - 1.0) > 1e-4:
        parts.append(f"atempo={float(speed):.2f}")
    if highpass_hz and int(highpass_hz) > 0:
        parts.append(f"highpass=f={int(highpass_hz)}")
    if fade_in_sec and float(fade_in_sec) > 0:
        d_txt = f"{float(fade_in_sec):.3f}".rstrip("0").rstrip(".")
        parts.append(f"afade=t=in:st=0:d={d_txt}")
    if pad_tail and float(pad_tail) > 0:
        parts.append(f"apad=pad_dur={float(pad_tail):.2f}")
    if loudnorm:
        parts.append("loudnorm=I=-15:TP=-1.5:LRA=11")
    return ",".join(parts)


def postprocess_tts_to_wav(
    src_audio: Path,
    out_wav: Path,
    *,
    af_filter: str,
    sample_rate: int = 44100,
    channels: int = 1,
) -> None:
    """Render processed mono/stereo PCM WAV from raw TTS output with `af_filter`."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(src_audio),
            "-af", af_filter,
            "-ar", str(int(sample_rate)),
            "-ac", str(int(channels)),
            "-c:a", "pcm_s16le",
            str(out_wav),
        ],
        check=True,
    )


def concat_wav_files(
    wav_paths: Sequence[Path],
    out_wav: Path,
    *,
    list_file: Optional[Path] = None,
    sample_rate: int = 44100,
    channels: int = 1,
) -> Path:
    """Concatenate PCM WAV segments cleanly via FFmpeg concat demuxer."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    lst = list_file or out_wav.with_name(f"_concat_{out_wav.stem}.txt")
    lst.write_text("\n".join(f"file '{Path(p).resolve()}'" for p in wav_paths), encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(lst),
            "-ar", str(int(sample_rate)),
            "-ac", str(int(channels)),
            "-c:a", "pcm_s16le",
            str(out_wav),
        ],
        check=True,
    )
    return out_wav


def gemini_tts_with_cooldown(
    text_th: str,
    voice_name: str,
    out_wav: Path,
    keys: Optional[List[str]] = None,
    models: Tuple[str, ...] = ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"),
    temperature: float = 0.2,
    timeout: int = 32,
    min_bytes: int = 4000,
    max_keys: int = 8,
    allow_paid_fallback: bool = True,
) -> bool:
    pool = list(keys) if keys else get_free_gemini_keys(shuffle=True)
    if not pool:
        if keys is None and allow_paid_fallback:
            paid_pool = get_paid_fallback_gemini_keys()
            if paid_pool:
                print(
                    f"  💳 [Core TTS Paid Fallback] No free keys -> trying {len(paid_pool)} paid fallback key(s) (voice only)",
                    flush=True,
                )
                return gemini_tts_with_cooldown(
                    text_th=text_th,
                    voice_name=voice_name,
                    out_wav=out_wav,
                    keys=paid_pool,
                    models=models,
                    temperature=temperature,
                    timeout=timeout,
                    min_bytes=min_bytes,
                    max_keys=len(paid_pool),
                    allow_paid_fallback=False,
                )
        return False
    now_t = time.time()
    with _TTS_COOLDOWN_LOCK:
        ready = [k for k in pool if _TTS_COOLDOWN_UNTIL.get(k, 0.0) <= now_t]
        cooling = [k for k in pool if _TTS_COOLDOWN_UNTIL.get(k, 0.0) > now_t]
    ordered = (ready + cooling)[: max(1, int(max_keys))]

    for mdl in models:
        for k_i, key in enumerate(ordered, start=1):
            k_tag = f"...{key[-4:]}" if len(key) >= 4 else f"#{k_i}"
            try:
                r = requests.post(
                    f"{API_BASE_GEMINI}/{mdl}:generateContent?key={key}",
                    json={
                        "contents": [{"parts": [{"text": text_th}]}],
                        "generationConfig": {
                            "temperature": temperature,
                            "responseModalities": ["AUDIO"],
                            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice_name}}},
                        },
                    },
                    timeout=timeout,
                )
                if r.status_code == 404:
                    break
                if r.status_code == 429:
                    with _TTS_COOLDOWN_LOCK:
                        _TTS_COOLDOWN_UNTIL[key] = time.time() + 45.0
                    print(f"  ⏳ [Core TTS {mdl} {k_tag}] HTTP 429 -> พักคีย์นี้ 45 วิ", flush=True)
                    continue
                if r.status_code != 200:
                    continue
                parts = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                for pt in parts:
                    inl = pt.get("inlineData") or pt.get("inline_data") or {}
                    if inl.get("data"):
                        b = base64.b64decode(inl["data"])
                        if len(b) > min_bytes:
                            mime = str(inl.get("mimeType") or inl.get("mime_type") or "audio/L16;rate=24000")
                            write_raw_audio_to_wav(b, mime, out_wav)
                            print(f"  ✅ [Core TTS] {mdl} ({voice_name} | Key {k_tag}) สำเร็จ!", flush=True)
                            return True
            except Exception as ex:
                if k_i <= 2:
                    print(f"  ⚠️ [Core TTS {mdl} {k_tag}] {redact_key_error(ex, 65)}", flush=True)
                continue
    if keys is None and allow_paid_fallback:
        paid_pool = [k for k in get_paid_fallback_gemini_keys() if k not in pool]
        if paid_pool:
            print(
                f"  💳 [Core TTS Paid Fallback] All {len(pool)} free keys exhausted -> trying {len(paid_pool)} paid fallback key(s) (voice only)",
                flush=True,
            )
            return gemini_tts_with_cooldown(
                text_th=text_th,
                voice_name=voice_name,
                out_wav=out_wav,
                keys=paid_pool,
                models=models,
                temperature=temperature,
                timeout=timeout,
                min_bytes=min_bytes,
                max_keys=len(paid_pool),
                allow_paid_fallback=False,
            )
    return False


def synthesize_edge_tts_safe(
    text: str,
    out_media: Path,
    *,
    voice: str = "th-TH-NiwatNeural",
    rate: str = "+0%",
    pitch: str = "",
    timeout: int = 60,
    max_attempts: int = 3,
    fallback_gtts: bool = True,
    fallback_silence: bool = True,
    min_bytes: int = 500,
    run_fn: Any = None,
) -> bool:
    """Synthesize speech via Edge-TTS CLI with retries, alternate voice, gTTS, and silent fallback."""
    out_p = Path(out_media)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    safe_text = str(text or "").strip() or " "
    v_str = str(voice or "th-TH-NiwatNeural").strip()
    is_en = v_str.lower().startswith("en-")
    if is_en:
        alt_voice = "en-US-GuyNeural" if "jenny" in v_str.lower() or "aria" in v_str.lower() else "en-US-JennyNeural"
        gtts_lang = "en"
    else:
        alt_voice = "th-TH-NiwatNeural" if ("premwadee" in v_str.lower() or "achara" in v_str.lower()) else "th-TH-PremwadeeNeural"
        gtts_lang = "th"
    runner = run_fn if run_fn is not None else subprocess.run
    attempts = max(1, int(max_attempts))

    for attempt in range(1, attempts + 1):
        try_voice = alt_voice if (attempt == attempts and attempts >= 2) else v_str
        try_pitch = "" if (attempt == attempts and attempts >= 2) else str(pitch or "").strip()
        cmd = [sys.executable, "-m", "edge_tts", "--voice", try_voice, f"--rate={rate}"]
        if try_pitch:
            cmd.append(f"--pitch={try_pitch}")
        cmd.extend(["--text", safe_text, "--write-media", str(out_p)])
        try:
            proc = runner(
                cmd,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
            rc = getattr(proc, "returncode", 0)
            if rc == 0 and out_p.is_file() and out_p.stat().st_size > min_bytes:
                return True
            print(f"  ⚠️ [Edge-TTS Safe] attempt {attempt}/{attempts} ({try_voice}) rc={rc}", flush=True)
        except Exception as ex:
            print(f"  ⚠️ [Edge-TTS Safe] attempt {attempt}/{attempts} ({try_voice}) err={str(ex)[:80]}", flush=True)
        if attempt < attempts:
            time.sleep(1.0 * attempt)

    if fallback_gtts:
        try:
            from gtts import gTTS

            gTTS(text=safe_text, lang=gtts_lang, slow=False).save(str(out_p))
            if out_p.is_file() and out_p.stat().st_size > min_bytes:
                print(f"  ↪️ [Edge-TTS Safe] fallback gTTS ({gtts_lang}) succeeded -> {out_p.name}", flush=True)
                return True
        except Exception as ex:
            print(f"  ⚠️ [Edge-TTS Safe] gTTS fallback failed: {str(ex)[:80]}", flush=True)

    if fallback_silence:
        est_dur = max(1.2, min(12.0, len(safe_text) / 14.0))
        sil_cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", f"{est_dur:.2f}",
        ]
        if out_p.suffix.lower() == ".mp3":
            sil_cmd.extend(["-c:a", "libmp3lame", "-b:a", "128k"])
        else:
            sil_cmd.extend(["-c:a", "pcm_s16le"])
        sil_cmd.append(str(out_p))
        try:
            proc = runner(
                sil_cmd,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            if getattr(proc, "returncode", 1) == 0 and out_p.is_file() and out_p.stat().st_size > 200:
                print(f"  🛟 [Edge-TTS Safe] generated {est_dur:.1f}s silent fallback -> {out_p.name}", flush=True)
                return True
        except Exception as ex:
            print(f"  ⚠️ [Edge-TTS Safe] silent fallback failed: {str(ex)[:80]}", flush=True)
    return False


def sanitize_positive_flux_prompt(prompt: str, strip_photo_terms: bool = False) -> str:
    """Strip Thai characters, AI-slop tokens, and pink-elephant 'NO <visual>' clauses (keeping no text/watermark/letters)."""
    s = re.sub(r"[\u0E00-\u0E7F]+", " ", str(prompt or ""))
    # Remove negative visual instructions that cause FLUX.1-schnell pink-elephant leakage,
    # while preserving 'no text', 'no watermark', 'no letters', 'no logo(s)'.
    s = re.sub(
        r"\b(?:with\s+)?(?:no|never|without|avoid)\s+(?!(?:text|watermark|watermarks|letters|logos?)\b)[a-z0-9][a-z0-9\s\-/]{1,42}(?=,|;|\.|$)",
        " ",
        s,
        flags=re.IGNORECASE,
    )
    # Remove AI slop boosts per AGENTS.md
    s = re.sub(
        r"\b(?:8k|4k|ultra[- ]?detailed|masterpiece|best quality|award[- ]?winning)\b",
        " ",
        s,
        flags=re.IGNORECASE,
    )
    if strip_photo_terms:
        s = re.sub(
            r"\b(?:photorealistic|hyper[- ]?realistic|real photograph|photograph|photography|dslr|35mm|bokeh|cinematic camera|3d cgi|3d render|octane render|unreal engine)\b",
            " ",
            s,
            flags=re.IGNORECASE,
        )
    s = re.sub(r"\s*,\s*(?:,\s*)+", ", ", s)
    s = re.sub(r"\s+", " ", s).strip(" ,.;")
    return s


def compose_flux_prompt(
    base_prompt: str,
    style_prefix: str = "",
    tail_parts: Optional[List[str]] = None,
    max_len: int = 910,
    strip_photo_terms: bool = False,
) -> str:
    """Compose a length-safe FLUX prompt so front style anchor and trailing style/no-text guard are never truncated."""
    clean_base = sanitize_positive_flux_prompt(base_prompt, strip_photo_terms=strip_photo_terms)
    clean_pre = re.sub(r"\s+", " ", str(style_prefix or "")).strip(" ,.")
    if clean_pre and clean_base.lower().startswith(clean_pre[:24].lower()):
        clean_pre = ""

    clean_tails = [re.sub(r"\s+", " ", str(p or "")).strip(" ,.") for p in (tail_parts or []) if str(p or "").strip()]
    tail_joined_low = " ".join(clean_tails).lower()
    if "no text" not in tail_joined_low:
        clean_tails.append("no text, no watermark, no letters")
    elif "no letters" not in tail_joined_low:
        clean_tails.append("no letters")
    tail = ", ".join(clean_tails)

    prefix_part = f"{clean_pre}, " if clean_pre else ""
    reserve = len(prefix_part) + (len(tail) + 2 if tail else 0)
    if reserve >= max_len - 40:
        avail_tail = max(40, max_len - len(prefix_part) - 42)
        tail = tail[:avail_tail].rsplit(" ", 1)[0].strip(" ,.")
        reserve = len(prefix_part) + len(tail) + 2

    budget = max(40, max_len - reserve)
    if len(clean_base) > budget:
        clean_base = clean_base[:budget].rsplit(" ", 1)[0].strip(" ,.")

    body = f"{prefix_part}{clean_base}".strip(" ,.")
    full = f"{body}, {tail}" if (body and tail) else (body or tail)
    return full[:max_len].strip(" ,.")


def fit_cover_image(
    im: Any,
    target_w: int,
    target_h: int,
    *,
    head_safe_landscape: bool = True,
    crop_bottom_ratio: float = 0.0,
    mode: str = "RGB",
) -> Any:
    """Resize and cover-crop a PIL Image to `(target_w, target_h)`, using 28% upper-weighted head-safe crop for landscape."""
    from PIL import Image

    work = im.convert(mode) if mode else im
    if crop_bottom_ratio > 0:
        work = work.crop((0, 0, work.width, max(1, int(work.height * (1.0 - crop_bottom_ratio)))))
    tw, th = int(target_w), int(target_h)
    sc = max(tw / float(work.width), th / float(work.height))
    nw, nh = max(tw, int(round(work.width * sc))), max(th, int(round(work.height * sc)))
    rs = work.resize((nw, nh), Image.LANCZOS)
    x0 = (nw - tw) // 2
    if head_safe_landscape and nh > th and tw > th:
        # Head-safe upper-weighted crop (28%) when converting 1:1 FLUX output to 16:9 landscape
        y0 = int(round((nh - th) * 0.28))
    else:
        y0 = (nh - th) // 2
    return rs.crop((x0, y0, x0 + tw, y0 + th))


def _save_image_bytes(raw_bytes: bytes, out_path: Path, target_size: Optional[Tuple[int, int]] = None) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not target_size:
        out_path.write_bytes(raw_bytes)
        return out_path.exists() and out_path.stat().st_size > 4000
    from PIL import Image

    im = Image.open(io.BytesIO(raw_bytes))
    tw, th = int(target_size[0]), int(target_size[1])
    cropped = fit_cover_image(im, tw, th, head_safe_landscape=True, mode="RGB")
    cropped.save(out_path, format="JPEG", quality=89, optimize=True)
    return out_path.exists() and out_path.stat().st_size > 4000


def generate_cf_flux_only(
    prompt: str,
    out_path: Path,
    target_size: Optional[Tuple[int, int]] = None,
    shot_idx: int = 1,
    cf_timeout: int = 35,
    fallback_safe_prompt: str = "",
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> bool:
    """Try every alive Cloudflare Workers AI FLUX account (Zero HF, Zero Paid)."""
    if target_size is None and width and height:
        target_size = (int(width), int(height))
    global _CF_CURSOR
    cf_pool = load_cf_accounts()
    cur_p = str(prompt or "").strip()[:920]
    if not cf_pool:
        return False

    n_acc = len(cf_pool)
    with _CF_POOL_LOCK:
        start_idx = (_CF_CURSOR + max(0, shot_idx - 1)) % n_acc
        _CF_CURSOR = (_CF_CURSOR + 1) % n_acc
        alive_indices = [
            (start_idx + step) % n_acc
            for step in range(n_acc)
            if ((start_idx + step) % n_acc) not in _CF_DEAD_INDICES
        ]
    for acc_idx in alive_indices:
        aid, tok = cf_pool[acc_idx]
        try:
            # Note: Cloudflare @cf/black-forest-labs/flux-1-schnell only accepts prompt & steps
            # and always outputs 1024x1024; landscape framing is preserved by head-safe crop in _save_image_bytes.
            r = requests.post(
                f"https://api.cloudflare.com/client/v4/accounts/{aid}/ai/run/@cf/black-forest-labs/flux-1-schnell",
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json={"prompt": cur_p, "steps": 4},
                timeout=cf_timeout,
            )
            if r.status_code == 200:
                ct = r.headers.get("content-type", "").lower()
                raw_b = base64.b64decode((r.json().get("result") or {}).get("image") or "") if "application/json" in ct else r.content
                if raw_b and len(raw_b) > 6000 and _save_image_bytes(raw_b, out_path, target_size):
                    print(f"🎨 [Core CF#{acc_idx+1}] ช็อต #{shot_idx:02d} สำเร็จ ({out_path.stat().st_size // 1024} KB)", flush=True)
                    return True
            elif r.status_code in (401, 403, 429):
                with _CF_POOL_LOCK:
                    _CF_DEAD_INDICES.add(acc_idx)
            elif r.status_code == 400 and fallback_safe_prompt:
                cur_p = fallback_safe_prompt[:900]
        except Exception as ex:
            print(f"⚠️ [Core CF#{acc_idx+1}] #{shot_idx:02d}: {str(ex)[:65]}", flush=True)
    return False


def generate_flux_image_failfast(
    prompt: str,
    out_path: Path,
    target_size: Optional[Tuple[int, int]] = None,
    shot_idx: int = 1,
    cf_timeout: int = 35,
    fallback_safe_prompt: str = "",
    seed: Optional[int] = None,
    mode: str = "",
    aspect_ratio: str = "",
    current_ep: int = 1,
    used_file_ids: Optional[set] = None,
) -> bool:
    """Zero-HF / Zero-Paid / Zero-Placeholder image chain: CF pool -> optional NVIDIA NIM -> Visual Bank."""
    if generate_cf_flux_only(
        prompt,
        out_path,
        target_size=target_size,
        shot_idx=shot_idx,
        cf_timeout=cf_timeout,
        fallback_safe_prompt=fallback_safe_prompt,
    ):
        return True

    try:
        import visual_bank as _vb

        if _vb.try_nvidia_nim_flux(prompt, out_path, target_size=target_size, seed=seed):
            return True

        if mode:
            eff_ar = aspect_ratio
            if not eff_ar and target_size:
                eff_ar = "16:9" if int(target_size[0]) >= int(target_size[1]) else "9:16"
            used_set = used_file_ids if used_file_ids is not None else set()
            idx_data = _vb.load_index()
            picked = _vb.select_bank_asset(
                mode=mode,
                aspect_ratio=eff_ar or "9:16",
                scene_tags=_vb.extract_scene_tags(prompt),
                current_ep=current_ep,
                used_file_ids=used_set,
                index_data=idx_data,
                shot_idx=shot_idx,
            )
            if picked is not None:
                item, kb_dir = picked
                if _vb.fetch_bank_image_to_path(item, out_path, target_size=target_size):
                    _vb.mark_bank_asset_used(str(item["file_id"]), current_ep, kb_dir)
                    print(f"🏦 [Core Visual Bank] #{shot_idx:02d} -> {item['file_id']} (kb={kb_dir})", flush=True)
                    return True
    except Exception as ex:
        print(f"⚠️ [Core Fallback Chain] #{shot_idx:02d}: {str(ex)[:75]}", flush=True)
    return False


def _extract_video_rotation(stream: Dict[str, Any]) -> int:
    """Return display rotation degrees from ffprobe stream tags or side_data_list."""
    if not isinstance(stream, dict):
        return 0
    tags = stream.get("tags") or {}
    if isinstance(tags, dict) and tags.get("rotate") is not None:
        try:
            return int(round(float(tags["rotate"])))
        except (ValueError, TypeError):
            pass
    for sd in stream.get("side_data_list") or []:
        if isinstance(sd, dict) and sd.get("rotation") is not None:
            try:
                return int(round(float(sd["rotation"])))
            except (ValueError, TypeError):
                pass
    return 0


def ffprobe_video_meta(mp4_path: Path, meta: Optional[dict] = None) -> Tuple[int, int, int]:
    meta = meta or {}
    w = int(meta.get("width") or 0)
    h = int(meta.get("height") or 0)
    dur = int(round(float(meta.get("total_duration") or 0)))
    try:
        r = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,duration:stream_tags=rotate:stream_side_data=rotation:format=duration",
                "-of", "json", str(mp4_path),
            ],
            capture_output=True, text=True, timeout=20,
        )
        if r.returncode == 0 and r.stdout.strip():
            info = json.loads(r.stdout)
            streams = info.get("streams") or []
            sdur = None
            if streams:
                st0 = streams[0]
                pw = int(st0.get("width") or 0)
                ph = int(st0.get("height") or 0)
                if pw > 0 and ph > 0:
                    rot = _extract_video_rotation(st0)
                    if abs(rot) % 180 == 90:
                        pw, ph = ph, pw
                    w, h = pw, ph
                sdur = st0.get("duration")
            fdur = (info.get("format") or {}).get("duration")
            raw_dur = fdur if fdur is not None else sdur
            if raw_dur is not None:
                dur = max(1, int(round(float(raw_dur))))
    except Exception:
        pass
    return w, h, max(1, dur)


def make_tg_thumbnail(mp4_path: Path, w: int, h: int) -> Optional[Path]:
    thumb_path = mp4_path.with_name(mp4_path.stem + "_tgthumb.jpg")
    scale_expr = "scale=-2:320,setsar=1" if h >= w else "scale=320:-2,setsar=1"
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", "1.0", "-i", str(mp4_path), "-vframes", "1", "-vf", scale_expr, "-q:v", "4", str(thumb_path)],
            capture_output=True, text=True, timeout=25,
        )
        if r.returncode == 0 and thumb_path.exists() and 1000 < thumb_path.stat().st_size <= 195_000:
            return thumb_path
    except Exception:
        pass
    return None


def ensure_deliverable_mp4_size(
    mp4_path: Union[str, Path],
    max_mb: float = 46.0,
    *,
    allow_720p_fallback: bool = True,
    duration_sec: Optional[float] = None,
    out_path: Optional[Union[str, Path]] = None,
) -> Path:
    """
    Guarantee an MP4 fits cleanly under ``max_mb`` (e.g. ``35.0`` MB for GAS Drive upload,
    ``46.0`` MB for Telegram Bot ``sendVideo``) using duration-aware H.264 bitrate capping
    (``-pix_fmt yuv420p -movflags +faststart``) and automatic legible 720p scaling for long
    videos (>10 min or low bitrate budgets). Returns the original path untouched if already
    under ``max_mb``.
    """
    src = Path(mp4_path)
    if not src.is_file():
        return src
    limit_mb = max(4.0, float(max_mb))
    size_mb = src.stat().st_size / (1024.0 * 1024.0)
    if size_mb <= limit_mb:
        return src

    vw, vh, probed_dur = ffprobe_video_meta(src)
    dur = max(1.0, float(duration_sec if (duration_sec and duration_sec > 0) else probed_dur))
    is_landscape = (vw >= vh) if (vw > 0 and vh > 0) else True
    dest = Path(out_path) if out_path is not None else src.with_name(f"{src.stem}_deliv_{int(round(limit_mb))}mb.mp4")

    # Up to 2 passes: Pass 1 targets 92% of limit (native or 720p if long/tight);
    # Pass 2 (only if Pass 1 still exceeds limit) tightens to 80% at 720p/480p.
    pass_specs = [
        (limit_mb * 0.92, False),
        (limit_mb * 0.80, True),
    ]
    best_out: Optional[Path] = None
    for pass_idx, (target_mb, force_downscale) in enumerate(pass_specs, start=1):
        total_kbps = int((target_mb * 8192.0) / dur)
        if total_kbps >= 950:
            aud_kbps = 128
        elif total_kbps >= 450:
            aud_kbps = 96
        elif total_kbps >= 240:
            aud_kbps = 64
        else:
            aud_kbps = 48
        vid_kbps = max(100, min(2400, total_kbps - aud_kbps))
        use_720p = bool(allow_720p_fallback and (force_downscale or dur >= 600.0 or vid_kbps < 720))
        if use_720p:
            if force_downscale and vid_kbps < 300:
                vf = (
                    "scale=854:480:force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
                    if is_landscape
                    else "scale=480:854:force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
                )
            else:
                vf = (
                    "scale=1280:720:force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
                    if is_landscape
                    else "scale=720:1280:force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
                )
        else:
            vf = "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"

        res_tag = "720p" if use_720p else "native"
        print(
            f"📦 [Deliverable MP4] {src.name} ({size_mb:.1f} MB > {limit_mb:.0f} MB, {dur:.0f}s) -> "
            f"pass {pass_idx} ({res_tag}, v={vid_kbps}k a={aud_kbps}k)...",
            flush=True,
        )
        cmd = [
            "ffmpeg", "-y", "-v", "error", "-i", str(src),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p",
            "-b:v", f"{vid_kbps}k",
            "-maxrate", f"{max(vid_kbps + 24, int(vid_kbps * 1.12))}k",
            "-bufsize", f"{max(vid_kbps * 2, 300)}k",
            "-c:a", "aac", "-b:a", f"{aud_kbps}k",
            "-movflags", "+faststart",
            str(dest),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode == 0 and dest.is_file() and dest.stat().st_size > 40_000:
            new_mb = dest.stat().st_size / (1024.0 * 1024.0)
            best_out = dest
            print(f"✅ [Deliverable MP4] {size_mb:.1f} MB -> {new_mb:.1f} MB (target <= {limit_mb:.0f} MB)", flush=True)
            if new_mb <= limit_mb:
                return dest
    return best_out if (best_out is not None and best_out.is_file()) else src


def compress_for_telegram(mp4_path: Path, dur: int, max_mb: float = 46.0) -> Path:
    return ensure_deliverable_mp4_size(
        mp4_path,
        max_mb=max_mb,
        allow_720p_fallback=True,
        duration_sec=float(dur) if dur and dur > 0 else None,
        out_path=mp4_path.with_name(mp4_path.stem + "_tgcomp.mp4"),
    )


def _normalize_telegram_mode_key(mode_code: Any) -> str:
    raw = str(mode_code or "").strip()
    if raw.isdigit() and len(raw) == 1:
        return raw.zfill(2)
    return raw


def _parse_thread_id(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        tid = int(s)
        return tid if tid > 0 else None
    except (ValueError, TypeError):
        return None


def resolve_telegram_route(
    mode_code: Any,
    *,
    bot_token: str = "",
    chat_id: str = "",
    routes_json: Optional[str] = None,
    channel_label: str = "",
) -> Tuple[str, str, Optional[int], str, bool]:
    """Resolve ``(bot_token, chat_id, message_thread_id, label, matched_route)`` from ``TELEGRAM_ROUTES_JSON``.

    Supports:
      - ``{"08": "-100123456"}`` (per-mode chat/group/channel ID)
      - ``{"08": {"chat_id": "-100123456", "thread_id": 12}}`` (Forum Topics via ``message_thread_id``)
      - Optional ``"default"`` key inside ``TELEGRAM_ROUTES_JSON``.
    Falls back cleanly to ``(bot_token or TELEGRAM_BOT_TOKEN, chat_id or TELEGRAM_CHAT_ID, None, channel_label, False)``.
    """
    eff_tok = str(bot_token or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    eff_chat = str(chat_id or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    eff_label = str(channel_label or "Telegram").strip()

    raw_json = os.environ.get("TELEGRAM_ROUTES_JSON", "") if routes_json is None else str(routes_json)
    raw_json = str(raw_json or "").strip()
    if not raw_json:
        return eff_tok, eff_chat, None, eff_label, False

    try:
        parsed = json.loads(raw_json)
    except Exception as ex:
        print(f"⚠️ [TG Route] TELEGRAM_ROUTES_JSON ไม่ถูกต้อง (fallback ค่าเดิม): {str(ex)[:80]}", flush=True)
        return eff_tok, eff_chat, None, eff_label, False

    if not isinstance(parsed, dict):
        return eff_tok, eff_chat, None, eff_label, False

    norm_map: Dict[str, Any] = {}
    for k, v in parsed.items():
        nk = _normalize_telegram_mode_key(k)
        if nk:
            norm_map[nk] = v
            norm_map[str(k).strip()] = v

    mc = _normalize_telegram_mode_key(mode_code)
    entry = None
    matched_key = ""
    for cand in (mc, str(mode_code or "").strip(), "default", "DEFAULT"):
        if cand and cand in norm_map:
            entry = norm_map[cand]
            matched_key = cand
            break

    if entry is None:
        return eff_tok, eff_chat, None, eff_label, False

    route_tok = eff_tok
    route_chat = ""
    thread_id: Optional[int] = None
    route_label = eff_label

    if isinstance(entry, (str, int)) and not isinstance(entry, bool):
        route_chat = str(entry).strip()
    elif isinstance(entry, dict):
        route_chat = str(entry.get("chat_id") or entry.get("chat") or "").strip()
        thread_id = _parse_thread_id(
            entry.get("thread_id") if entry.get("thread_id") is not None else entry.get("message_thread_id")
        )
        custom_tok = str(entry.get("bot_token") or "").strip()
        if custom_tok:
            route_tok = custom_tok
        custom_lbl = str(entry.get("label") or entry.get("name") or "").strip()
        if custom_lbl:
            route_label = custom_lbl

    if not route_chat:
        return eff_tok, eff_chat, None, eff_label, False

    if route_label == eff_label:
        topic_tag = f"#topic:{thread_id}" if thread_id is not None else ""
        route_label = f"{eff_label} [route:{matched_key}{topic_tag}]"

    return route_tok, route_chat, thread_id, route_label, True


def send_telegram_message(
    text: str,
    bot_token: str,
    chat_id: str,
    *,
    message_thread_id: Optional[int] = None,
    channel_label: str = "Telegram",
    timeout: Union[int, Tuple[int, int]] = (15, 30),
) -> bool:
    """Send a text message to Telegram (with optional ``message_thread_id``); never raises."""
    if not (bot_token and chat_id):
        print(f"⚠️ [Core TG Msg] ข้อมูล bot_token หรือ chat_id ไม่ครบ", flush=True)
        return False
    payload: Dict[str, str] = {"chat_id": str(chat_id), "text": str(text or "")[:4000]}
    tid = _parse_thread_id(message_thread_id)
    if tid is not None:
        payload["message_thread_id"] = str(tid)
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            data=payload,
            timeout=timeout,
        )
        if r.status_code != 200:
            safe_txt = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(r.text or "")[:160])
            print(f"⚠️ [{channel_label}] sendMessage HTTP {r.status_code}: {safe_txt}", flush=True)
        return r.status_code == 200
    except Exception as ex:
        safe_ex = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(ex)[:120])
        print(f"⚠️ [{channel_label}] sendMessage error: {safe_ex}", flush=True)
        return False


def send_telegram_video(
    mp4_path: Path,
    caption: str,
    bot_token: str,
    chat_id: str,
    filename: Optional[str] = None,
    meta: Optional[dict] = None,
    channel_label: str = "Telegram",
    message_thread_id: Optional[int] = None,
) -> bool:
    if not (bot_token and chat_id and mp4_path.exists()):
        print(f"⚠️ [Core TG] ข้อมูลไม่ครบหรือไม่พบไฟล์ {mp4_path}", flush=True)
        return False
    vw, vh, vdur = ffprobe_video_meta(mp4_path, meta)
    send_mp4 = compress_for_telegram(mp4_path, vdur)
    if send_mp4 != mp4_path:
        vw, vh, vdur = ffprobe_video_meta(send_mp4, {"width": vw, "height": vh, "total_duration": vdur})
    thumb_path = make_tg_thumbnail(send_mp4, vw, vh) if (vw > 0 and vh > 0) else None
    fname = filename or mp4_path.name
    print(f"📐 [Core TG Meta] {vw}x{vh} | {vdur}s | supports_streaming=true | thumb={'OK' if thumb_path else 'none'} -> {channel_label}", flush=True)
    payload_data = {
        "chat_id": chat_id,
        "caption": str(caption or "")[:1000],
        "supports_streaming": "true",
        "duration": str(int(vdur)),
    }
    if vw > 0 and vh > 0:
        payload_data["width"] = str(int(vw))
        payload_data["height"] = str(int(vh))
    tid = _parse_thread_id(message_thread_id)
    if tid is not None:
        payload_data["message_thread_id"] = str(tid)
    retry_backoffs = (5, 15)
    max_attempts = 1 + len(retry_backoffs)
    try:
        for attempt in range(1, max_attempts + 1):
            try:
                with open(send_mp4, "rb") as vf:
                    files_dict = {"video": (fname, vf, "video/mp4")}
                    tf_handle = None
                    try:
                        if thumb_path and thumb_path.exists():
                            tf_handle = open(thumb_path, "rb")
                            files_dict["thumbnail"] = (thumb_path.name, tf_handle, "image/jpeg")
                        r = requests.post(
                            f"https://api.telegram.org/bot{bot_token}/sendVideo",
                            data=payload_data,
                            files=files_dict,
                            timeout=(30, 300),
                        )
                    finally:
                        if tf_handle:
                            tf_handle.close()
                if r.status_code == 413 and attempt < max_attempts:
                    print(f"⚠️ [{channel_label}] sendVideo HTTP 413 (file too large) -> re-encoding to <=40 MB 720p...", flush=True)
                    send_mp4 = ensure_deliverable_mp4_size(
                        mp4_path,
                        max_mb=40.0,
                        allow_720p_fallback=True,
                        duration_sec=float(vdur) if vdur else None,
                        out_path=mp4_path.with_name(mp4_path.stem + "_tg413.mp4"),
                    )
                    vw, vh, vdur = ffprobe_video_meta(send_mp4, {"width": vw, "height": vh, "total_duration": vdur})
                    if vw > 0 and vh > 0:
                        payload_data["width"] = str(int(vw))
                        payload_data["height"] = str(int(vh))
                    continue
                if r.status_code in (429, 500, 502, 503, 504) and attempt <= len(retry_backoffs):
                    wait_s = retry_backoffs[attempt - 1]
                    print(f"⚠️ [{channel_label}] sendVideo HTTP {r.status_code} (รอบ {attempt}/{max_attempts}) -> รอ {wait_s} วิ...", flush=True)
                    time.sleep(wait_s)
                    continue
                if r.status_code == 200:
                    try:
                        tg_body = r.json()
                    except Exception:
                        tg_body = {}
                    if not isinstance(tg_body, dict) or tg_body.get("ok", True) is not False:
                        tg_video = ((tg_body.get("result") or {}).get("video") or {}) if isinstance(tg_body, dict) else {}
                        tw = tg_video.get("width")
                        th = tg_video.get("height")
                        td = tg_video.get("duration")
                        confirm_str = f" (TG confirmed: {tw}x{th}, {td}s)" if (tw and th) else ""
                        print(f"📨 [{channel_label}] sendVideo HTTP 200{confirm_str}", flush=True)
                        return True
                safe_txt = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(r.text or "")[:160])
                print(f"⚠️ [{channel_label}] sendVideo HTTP {r.status_code}: {safe_txt}", flush=True)
                return False
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, TimeoutError, OSError) as ex:
                safe_ex = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(ex)[:120])
                print(f"⚠️ [{channel_label}] sendVideo timeout/connection (รอบ {attempt}/{max_attempts}): {safe_ex}", flush=True)
                if attempt <= len(retry_backoffs):
                    wait_s = retry_backoffs[attempt - 1]
                    print(f"⏳ [{channel_label}] รอ {wait_s} วิ แล้วลองส่ง Telegram ใหม่...", flush=True)
                    time.sleep(wait_s)
                    continue
                return False
            except Exception as ex:
                safe_ex = re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", str(ex)[:120])
                print(f"⚠️ [{channel_label}] sendVideo error: {safe_ex}", flush=True)
                return False
        return False
    finally:
        if thumb_path and thumb_path.exists():
            thumb_path.unlink(missing_ok=True)
        if send_mp4 != mp4_path and send_mp4.exists():
            send_mp4.unlink(missing_ok=True)


def send_telegram_photo(
    photo_path: Path,
    caption: str,
    bot_token: str,
    chat_id: str,
    channel_label: str = "Telegram",
    message_thread_id: Optional[int] = None,
) -> bool:
    """Send an image (e.g. ``<ep>_thumb.jpg``) to Telegram with retries; never raises."""
    p = Path(photo_path)
    if not (bot_token and chat_id and p.is_file()):
        print(f"⚠️ [Core TG Photo] ข้อมูลไม่ครบหรือไม่พบไฟล์ {p}", flush=True)
        return False
    retry_backoffs = (5, 15)
    max_attempts = 1 + len(retry_backoffs)
    mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
    payload_data: Dict[str, str] = {"chat_id": chat_id, "caption": str(caption or "")[:1000]}
    tid = _parse_thread_id(message_thread_id)
    if tid is not None:
        payload_data["message_thread_id"] = str(tid)
    for attempt in range(1, max_attempts + 1):
        try:
            with open(p, "rb") as pf:
                r = requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendPhoto",
                    data=payload_data,
                    files={"photo": (p.name, pf, mime)},
                    timeout=(20, 90),
                )
            print(f"🖼️ [{channel_label}] sendPhoto HTTP {r.status_code}: {r.text[:160]}", flush=True)
            return r.status_code == 200
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, TimeoutError) as ex:
            print(f"⚠️ [{channel_label}] sendPhoto timeout/connection (รอบ {attempt}/{max_attempts}): {str(ex)[:120]}", flush=True)
            if attempt <= len(retry_backoffs):
                time.sleep(retry_backoffs[attempt - 1])
                continue
            return False
        except Exception as ex:
            print(f"⚠️ [{channel_label}] sendPhoto error: {str(ex)[:120]}", flush=True)
            return False
    return False


def send_telegram_document(
    doc_path: Path,
    caption: str,
    bot_token: str,
    chat_id: str,
    filename: Optional[str] = None,
    channel_label: str = "Telegram",
    message_thread_id: Optional[int] = None,
) -> bool:
    """Send a document (e.g. ``<ep>_caption.txt``) to Telegram with retries; never raises."""
    p = Path(doc_path)
    if not (bot_token and chat_id and p.is_file()):
        print(f"⚠️ [Core TG Doc] ข้อมูลไม่ครบหรือไม่พบไฟล์ {p}", flush=True)
        return False
    fname = filename or p.name
    ext = p.suffix.lower()
    mime = "application/json" if ext == ".json" else ("text/plain; charset=utf-8" if ext in (".txt", ".srt", ".md") else "application/octet-stream")
    retry_backoffs = (5, 15)
    max_attempts = 1 + len(retry_backoffs)
    payload_data: Dict[str, str] = {"chat_id": chat_id, "caption": str(caption or "")[:1000]}
    tid = _parse_thread_id(message_thread_id)
    if tid is not None:
        payload_data["message_thread_id"] = str(tid)
    for attempt in range(1, max_attempts + 1):
        try:
            with open(p, "rb") as df:
                r = requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendDocument",
                    data=payload_data,
                    files={"document": (fname, df, mime)},
                    timeout=(20, 90),
                )
            print(f"📄 [{channel_label}] sendDocument HTTP {r.status_code}: {r.text[:160]}", flush=True)
            return r.status_code == 200
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, TimeoutError) as ex:
            print(f"⚠️ [{channel_label}] sendDocument timeout/connection (รอบ {attempt}/{max_attempts}): {str(ex)[:120]}", flush=True)
            if attempt <= len(retry_backoffs):
                time.sleep(retry_backoffs[attempt - 1])
                continue
            return False
        except Exception as ex:
            print(f"⚠️ [{channel_label}] sendDocument error: {str(ex)[:120]}", flush=True)
            return False
    return False


# =====================================================================
# Central Channel Watermark System (assets/watermarks/)
# =====================================================================
WATERMARKS_DIR = _SCRIPTS_DIR.parent / "assets" / "watermarks"
ENGINE_NATIVE_WATERMARK_MODES = frozenset({"08", "11", "12"})

_DEFAULT_WATERMARK_ENTRY: Dict[str, Any] = {
    "handle": "",
    "logo": "",
    "style": "top_left",
    "aspect": "9:16",
    "opacity": 0.72,
    "scale_width": 240,
    "shadow": True,
}

_WATERMARK_FONT_CANDIDATES: Tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/tlwg/Loma-Bold.ttf",
    "/usr/share/fonts/opentype/tlwg/Loma-Bold.otf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
)


def _normalize_watermark_mode_id(mode_id: Any) -> str:
    raw = str(mode_id or "").strip()
    if raw.isdigit() and len(raw) == 1:
        return raw.zfill(2)
    return raw


def _find_watermark_font() -> str:
    for cand in _WATERMARK_FONT_CANDIDATES:
        if Path(cand).is_file():
            return cand
    return ""


def _escape_drawtext_value(text: str) -> str:
    s = str(text or "")
    s = s.replace("\\", "\\\\")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    s = s.replace("%", "\\%")
    return s


def load_watermark_config(
    mode_id: Any,
    *,
    watermarks_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Load watermark configuration for ``mode_id`` from ``assets/watermarks/config.json``."""
    mc = _normalize_watermark_mode_id(mode_id)
    wm_dir = Path(watermarks_dir) if watermarks_dir is not None else WATERMARKS_DIR
    cfg_path = wm_dir / "config.json"

    all_cfg: Dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                all_cfg = loaded
        except Exception as ex:
            print(f"⚠️ [Watermark] failed reading {cfg_path}: {ex}", flush=True)

    raw_entry = all_cfg.get(mc) if isinstance(all_cfg.get(mc), dict) else {}
    entry = dict(_DEFAULT_WATERMARK_ENTRY)
    entry.update(raw_entry)

    logo_name = str(entry.get("logo") or (f"{mc}.png" if mc else "")).strip()
    logo_path: Optional[Path] = None
    if logo_name:
        cand = wm_dir / logo_name
        if cand.is_file() and cand.stat().st_size > 0:
            logo_path = cand

    opacity = max(0.04, min(1.0, float(entry.get("opacity", 0.22))))
    scale_width = max(32, int(entry.get("scale_width", 120)))
    style = str(entry.get("style") or "top_left").strip().lower()
    aspect = str(entry.get("aspect") or "9:16").strip()
    handle = str(entry.get("handle") or "").strip()
    shadow = bool(entry.get("shadow", True))

    res: Dict[str, Any] = {
        "mode": mc,
        "handle": handle,
        "logo": logo_name,
        "logo_path": str(logo_path) if logo_path is not None else "",
        "has_logo": logo_path is not None,
        "style": style,
        "aspect": aspect,
        "opacity": opacity,
        "pill_bg": str(entry.get("pill_bg") or "").strip(),
        "scale_width": scale_width,
        "shadow": shadow,
        "watermarks_dir": str(wm_dir),
    }
    if "speed_px_s" in entry:
        res["speed_px_s"] = max(20.0, float(entry["speed_px_s"]))
    return res


def _parse_rgba_color(spec: str, default: Tuple[int, int, int, int] = (0, 0, 0, 97)) -> Tuple[int, int, int, int]:
    """Parse ``rgba(r,g,b,a)`` into 8-bit ``(r, g, b, alpha)`` tuple."""
    m = re.match(
        r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9]*\.?[0-9]+))?\s*\)",
        str(spec or "").strip(),
        flags=re.IGNORECASE,
    )
    if not m:
        return default
    r = max(0, min(255, int(m.group(1))))
    g = max(0, min(255, int(m.group(2))))
    b = max(0, min(255, int(m.group(3))))
    if m.group(4) is None:
        a = 255
    else:
        af = float(m.group(4))
        a = max(0, min(255, int(round(af * 255.0)) if af <= 1.0 else int(round(af))))
    return (r, g, b, a)


def prepare_trimmed_watermark_png(
    png_path: Union[str, Path],
    target_width: int = 130,
    opacity: float = 0.22,
    shadow: bool = True,
    out_path: Optional[Union[str, Path]] = None,
    pill_bg: str = "",
) -> Path:
    """Auto-trim transparent edges of a logo PNG, scale to ``target_width``, add soft drop shadow, optional dark pill, and apply ``opacity``."""
    from PIL import Image, ImageDraw, ImageFilter

    src = Path(png_path)
    if not src.is_file():
        raise FileNotFoundError(f"Watermark PNG not found: {src}")

    tw = max(24, int(target_width))
    alpha_scale = max(0.04, min(1.0, float(opacity)))

    with Image.open(src) as raw_im:
        im = raw_im.convert("RGBA")
        bbox = im.getbbox()
        if bbox is not None:
            im = im.crop(bbox)
        w0, h0 = im.size
        if w0 <= 0 or h0 <= 0:
            raise ValueError(f"Empty watermark image after trim: {src}")
        th = max(1, int(round(h0 * (tw / float(w0)))))
        im = im.resize((tw, th), Image.Resampling.LANCZOS)

    if shadow:
        blur_r = max(2.0, round(tw * 0.025, 2))
        off_x = max(1, int(round(tw * 0.015)))
        off_y = max(2, int(round(tw * 0.02)))
        pad = int(math.ceil(blur_r * 2.5)) + max(off_x, off_y)
        canvas = Image.new("RGBA", (tw + pad * 2, th + pad * 2), (0, 0, 0, 0))
        alpha_mask = im.getchannel("A")
        sh_alpha = alpha_mask.point(lambda p: int(round(p * 0.58)))
        shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        black_patch = Image.new("RGBA", im.size, (0, 0, 0, 255))
        black_patch.putalpha(sh_alpha)
        shadow_layer.paste(black_patch, (pad + off_x, pad + off_y))
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=blur_r))
        canvas = Image.alpha_composite(canvas, shadow_layer)
        fg_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        fg_layer.paste(im, (pad, pad))
        final_im = Image.alpha_composite(canvas, fg_layer)
    else:
        final_im = im

    if alpha_scale < 0.999:
        r_ch, g_ch, b_ch, a_ch = final_im.split()
        a_ch = a_ch.point(lambda p: int(round(p * alpha_scale)))
        final_im = Image.merge("RGBA", (r_ch, g_ch, b_ch, a_ch))

    if str(pill_bg or "").strip():
        pill_rgba = _parse_rgba_color(str(pill_bg), default=(0, 0, 0, 97))
        pad_x = max(10, int(round(tw * 0.10)))
        pad_y = max(5, int(round(th * 0.16)))
        pw = final_im.width + pad_x * 2
        ph = final_im.height + pad_y * 2
        pill_canvas = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        dr = ImageDraw.Draw(pill_canvas)
        radius = max(8, min(18, ph // 2))
        dr.rounded_rectangle((0, 0, pw - 1, ph - 1), radius=radius, fill=pill_rgba)
        fg_centered = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        fg_centered.paste(final_im, (pad_x, pad_y))
        final_im = Image.alpha_composite(pill_canvas, fg_centered)

    if out_path is not None:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
    else:
        fd, tmp_name = tempfile.mkstemp(prefix="wm_trimmed_", suffix=".png")
        os.close(fd)
        dest = Path(tmp_name)

    final_im.save(dest, format="PNG")
    return dest


def build_engine_watermark_payload(
    mode_id: Any,
    *,
    watermarks_dir: Optional[Union[str, Path]] = None,
    include_opacity_in_png: bool = False,
) -> Dict[str, Any]:
    """Build a JSON-serializable watermark payload (with auto-trimmed PNG data URI if present) for Canvas/SVG engines."""
    cfg = load_watermark_config(mode_id, watermarks_dir=watermarks_dir)
    payload: Dict[str, Any] = {
        "mode": cfg["mode"],
        "handle": cfg["handle"],
        "style": cfg["style"],
        "aspect": cfg["aspect"],
        "opacity": cfg["opacity"],
        "scale_width": cfg["scale_width"],
        "shadow": cfg["shadow"],
        "speed_px_s": cfg.get("speed_px_s", 96.0),
        "has_logo": False,
        "kind": "text_fallback" if cfg["handle"] else "none",
        "logo_data_uri": "",
        "logo_width": 0,
        "logo_height": 0,
    }
    logo_path_str = str(cfg.get("logo_path") or "").strip()
    if logo_path_str and Path(logo_path_str).is_file():
        tmp_png: Optional[Path] = None
        try:
            from PIL import Image

            tmp_png = prepare_trimmed_watermark_png(
                logo_path_str,
                target_width=int(cfg["scale_width"]),
                opacity=float(cfg["opacity"]) if include_opacity_in_png else 1.0,
                shadow=bool(cfg["shadow"]),
            )
            with Image.open(tmp_png) as im_out:
                pw, ph = im_out.size
            b64 = base64.b64encode(tmp_png.read_bytes()).decode("ascii")
            payload["has_logo"] = True
            payload["kind"] = "png"
            payload["logo_data_uri"] = f"data:image/png;base64,{b64}"
            payload["logo_width"] = int(pw)
            payload["logo_height"] = int(ph)
        except Exception as ex:
            print(f"⚠️ [Watermark] unable to prepare logo for mode {cfg['mode']}: {ex}", flush=True)
        finally:
            if tmp_png is not None and tmp_png.exists():
                tmp_png.unlink(missing_ok=True)
    return payload


def resolve_watermark_safe_coords(
    style: str,
    aspect: str,
    *,
    is_text: bool = False,
) -> Tuple[str, str]:
    """Return FFmpeg safe-zone `(x, y)` expressions for 9:16 and 16:9 watermarks."""
    st = str(style or "top_left").strip().lower()
    is_landscape = str(aspect or "").strip() == "16:9"
    w_var = "tw" if is_text else "w"
    h_var = "th" if is_text else "h"
    W_var = "w" if is_text else "W"
    H_var = "h" if is_text else "H"

    if is_landscape:
        if st == "top_left":
            return ("48", "40")
        if st == "bottom_left":
            return ("48", f"{H_var}-{h_var}-40")
        if st == "bottom_right":
            return (f"{W_var}-{w_var}-48", f"{H_var}-{h_var}-40")
        # Default 16:9 safe zone: top_right -> x=W-w-48, y=40
        return (f"{W_var}-{w_var}-48", "40")

    # Universal 9:16 TikTok/Reels/Shorts top safe zone: y=215, x=W-w-44 (top_right) / x=44 (top_left)
    if st == "top_right":
        return (f"{W_var}-{w_var}-44", "215")
    if st == "bottom_left":
        return ("44", f"{H_var}-{h_var}-380")
    if st == "bottom_right":
        return (f"{W_var}-{w_var}-44", f"{H_var}-{h_var}-380")
    return ("44", "215")


def build_smooth_ken_burns_filter(
    motion: str,
    *,
    num_frames: int,
    width: int,
    height: int,
    fps: int = 24,
    supersample_width: int = 3840,
    zoom_span: float = 0.08,
) -> str:
    """Build jitter-free FFmpeg Ken Burns filter with 3840px bicubic supersampling and pure linear zoom/pan (zero sin/cos)."""
    n_fr = max(2, int(num_frames))
    denom = max(1, n_fr - 1)
    mo = str(motion or "zoom_in").strip().lower()
    span = max(0.02, min(0.14, float(zoom_span)))
    pre = f"scale={int(supersample_width)}:-1:flags=bicubic"
    if mo == "zoom_out":
        zp = (
            f"zoompan=z='{1.0 + span:.2f}-{span:.2f}*on/{denom}':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n_fr}:s={int(width)}x{int(height)}:fps={int(fps)}"
        )
    elif mo == "pan_left":
        zp = (
            f"zoompan=z='{1.0 + span:.2f}':"
            f"x='(iw-iw/zoom)*(1-on/{denom})':y='ih/2-(ih/zoom/2)':d={n_fr}:s={int(width)}x{int(height)}:fps={int(fps)}"
        )
    elif mo == "pan_right":
        zp = (
            f"zoompan=z='{1.0 + span:.2f}':"
            f"x='(iw-iw/zoom)*(on/{denom})':y='ih/2-(ih/zoom/2)':d={n_fr}:s={int(width)}x{int(height)}:fps={int(fps)}"
        )
    else:
        zp = (
            f"zoompan=z='1.0+{span:.2f}*on/{denom}':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n_fr}:s={int(width)}x{int(height)}:fps={int(fps)}"
        )
    return f"{pre},{zp}"


def apply_mode_watermark(
    input_mp4: Union[str, Path],
    output_mp4: Union[str, Path],
    mode_id: Any,
    *,
    watermarks_dir: Optional[Union[str, Path]] = None,
    skip_if_engine_native: bool = True,
    force: bool = False,
    aspect_override: str = "",
    video_width: Optional[int] = None,
    video_height: Optional[int] = None,
) -> Dict[str, Any]:
    """Apply channel PNG logo watermark (or `@handle` text fallback) onto an MP4 using central `assets/watermarks/`."""
    v_in = Path(input_mp4)
    v_out = Path(output_mp4)
    mc = _normalize_watermark_mode_id(mode_id)

    def _noop(reason: str) -> Dict[str, Any]:
        if v_in.is_file() and v_in.resolve() != v_out.resolve():
            v_out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(v_in, v_out)
        return {
            "applied": False,
            "kind": "none",
            "skipped_reason": reason,
            "mode": mc,
            "output_path": str(v_out),
        }

    if skip_if_engine_native and not force and mc in ENGINE_NATIVE_WATERMARK_MODES:
        return _noop("engine_native_watermark")

    if not v_in.is_file():
        return _noop("missing_input_video")

    cfg = load_watermark_config(mc, watermarks_dir=watermarks_dir)
    if cfg["style"] == "dvd_bounce" and not force:
        return _noop("engine_native_watermark")

    eff_aspect = str(aspect_override or "").strip()
    if not eff_aspect:
        if video_width and video_height:
            eff_aspect = "16:9" if int(video_width) > int(video_height) else "9:16"
        else:
            eff_aspect = str(cfg.get("aspect") or "9:16").strip()

    logo_path_str = str(cfg.get("logo_path") or "").strip()
    handle = str(cfg.get("handle") or "").strip()

    if not logo_path_str and not handle:
        return _noop("no_logo_or_handle")

    v_out.parent.mkdir(parents=True, exist_ok=True)
    in_place = v_in.resolve() == v_out.resolve()
    tmp_dir_ctx = tempfile.TemporaryDirectory(prefix="mode_wm_")
    try:
        tmp_dir = Path(tmp_dir_ctx.name)
        render_target = (tmp_dir / f"{v_out.stem}_wm_out.mp4") if in_place else v_out

        if logo_path_str and Path(logo_path_str).is_file():
            trimmed_png = prepare_trimmed_watermark_png(
                logo_path_str,
                target_width=int(cfg["scale_width"]),
                opacity=float(cfg["opacity"]),
                shadow=bool(cfg["shadow"]),
                out_path=tmp_dir / f"wm_{mc}.png",
                pill_bg="",
            )
            x_expr, y_expr = resolve_watermark_safe_coords(cfg["style"], eff_aspect, is_text=False)
            fc = f"[0:v][1:v]overlay={x_expr}:{y_expr}:format=auto[v]"
            cmd = [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(v_in),
                "-i", str(trimmed_png),
                "-filter_complex", fc,
                "-map", "[v]",
                "-map", "0:a?",
                "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                "-pix_fmt", "yuv420p",
                "-c:a", "copy",
                "-movflags", "+faststart",
                str(render_target),
            ]
            subprocess.run(cmd, check=True)
            if in_place:
                shutil.move(str(render_target), str(v_out))
            return {
                "applied": True,
                "kind": "png",
                "mode": mc,
                "style": cfg["style"],
                "aspect": eff_aspect,
                "x": x_expr,
                "y": y_expr,
                "opacity": cfg["opacity"],
                "scale_width": cfg["scale_width"],
                "shadow": cfg["shadow"],
                "logo_path": logo_path_str,
                "output_path": str(v_out),
            }

        # Fallback: crisp borderless white @handle text with soft drop shadow (NO opaque box)
        x_expr, y_expr = resolve_watermark_safe_coords(cfg["style"], eff_aspect, is_text=True)
        font_path = _find_watermark_font()
        font_size = 32 if eff_aspect == "16:9" else 34
        op = float(cfg["opacity"])
        sh_op = round(min(0.68, max(0.38, op * 0.85)), 2)
        dt_parts = [
            f"text='{_escape_drawtext_value(handle)}'",
            f"fontsize={font_size}",
            f"fontcolor=white@{op:.2f}",
            f"x={x_expr}",
            f"y={y_expr}",
        ]
        if cfg["shadow"]:
            dt_parts.extend([f"shadowcolor=black@{sh_op:.2f}", "shadowx=2", "shadowy=2"])
        if font_path:
            dt_parts.insert(0, f"fontfile='{_escape_drawtext_value(font_path)}'")
        vf = "drawtext=" + ":".join(dt_parts)
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(v_in),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(render_target),
        ]
        subprocess.run(cmd, check=True)
        if in_place:
            shutil.move(str(render_target), str(v_out))
        return {
            "applied": True,
            "kind": "text_fallback",
            "mode": mc,
            "handle": handle,
            "style": cfg["style"],
            "aspect": eff_aspect,
            "x": x_expr,
            "y": y_expr,
            "opacity": op,
            "fontsize": font_size,
            "shadow": cfg["shadow"],
            "output_path": str(v_out),
        }
    finally:
        tmp_dir_ctx.cleanup()


def select_bgm_for_mood(
    mood: str,
    *,
    mode: str = "",
    min_tracks: int = 1,
    bgm_root: Optional[Path] = None,
    notify: bool = True,
) -> Optional[Path]:
    """
    Pick a real local BGM track from `assets/bgm/<mood>/` (>10 KB).
    If the mood folder is missing or has fewer than `min_tracks` tracks, automatically record it
    into `config/missing_assets_queue.json` (deduped by target_path) and alert Telegram `# General`,
    then fall back cleanly to `assets/bgm/dharma/` or any real BGM track in `assets/bgm/`.
    """
    import random as _random

    repo_root = Path(__file__).resolve().parent.parent
    root = Path(bgm_root) if bgm_root is not None else (repo_root / "assets" / "bgm")
    mood_clean = re.sub(r"[^a-z0-9_]+", "_", str(mood or "dharma").strip().lower()).strip("_") or "dharma"
    mood_dir = root / mood_clean
    tracks: List[Path] = []
    if mood_dir.is_dir():
        for ext in ("*.mp3", "*.wav", "*.m4a", "*.ogg"):
            tracks.extend(p for p in sorted(mood_dir.glob(ext)) if p.is_file() and p.stat().st_size > 10_000)

    if len(tracks) < max(1, int(min_tracks)):
        try:
            import missing_assets_queue as _maq

            _maq.record_and_notify_missing_assets(
                [
                    {
                        "mode": str(mode or "00"),
                        "asset_type": "bgm",
                        "name": f"bgm_{mood_clean}",
                        "target_path": f"assets/bgm/{mood_clean}/",
                        "style_prompt": f"Royalty-free instrumental background music for mood '{mood_clean}' (Pixabay/Freesound CC0/CC-BY, clean loopable underscore, no vocals)",
                    }
                ],
                mode=str(mode or "00"),
                notify=notify,
            )
        except Exception:
            pass

    if tracks:
        return _random.choice(tracks)

    # Clean fallback across existing real BGM folders (never synthesize sine drones)
    for fallback_cat in ("dharma", "drama", "comedy", "anime"):
        sub = root / fallback_cat
        if sub.is_dir():
            cands = [p for p in sorted(sub.glob("*.mp3")) if p.is_file() and p.stat().st_size > 10_000]
            if cands:
                return _random.choice(cands)
    if root.is_dir():
        all_cands = [p for p in sorted(root.rglob("*.mp3")) if p.is_file() and p.stat().st_size > 10_000]
        if all_cands:
            return _random.choice(all_cands)
    return None


# ---------------------------------------------------------------------------
# Shared Core Bridge: Per-Character Block TTS, 190Hz Male Pitch Gate & Thai Word-Boundary Wrapper
# Safe, 100% backward-compatible re-exports from `engine/shared_voice_sub.py` for Modes 01-12.
# ---------------------------------------------------------------------------
try:
    _REPO_ROOT_STR = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT_STR not in sys.path:
        sys.path.insert(0, _REPO_ROOT_STR)
    from engine.shared_voice_sub import (  # noqa: E402, F401
        DEEPER_MALE_RETRY_VOICES,
        DEFAULT_VOICE_MODE,
        MALE_PITCH_GATE_MAX_HZ,
        measure_thai_visual_width,
        resolve_grounded_male_retry_voices,
        resolve_male_f0_ceiling,
        slice_block_audio_to_cues,
        split_thai_subtitle_lines,
        synthesize_speaker_block_with_fallback,
        tokenize_thai_words_safe,
        trim_thai_phrase_word_safe,
        wrap_thai_card_title,
        wrap_thai_subtitle_lines,
    )
except Exception:  # pragma: no cover
    MALE_PITCH_GATE_MAX_HZ = 190.0
    DEEPER_MALE_RETRY_VOICES = ("Charon", "Orus")
    DEFAULT_VOICE_MODE = "PER_CHAR_BLOCK"


def gemini_tts_with_pitch_fallback(
    text_th: str,
    voice_name: str,
    out_wav: Path,
    *,
    expected_gender: str = "",
    male_f0_max_hz: Optional[float] = None,
    keys: Optional[List[str]] = None,
    models: Tuple[str, ...] = ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"),
    temperature: float = 0.2,
    timeout: int = 32,
    min_bytes: int = 4000,
    max_keys: int = 8,
    allow_paid_fallback: bool = True,
) -> Tuple[bool, str]:
    """
    Shared-core wrapper around `gemini_tts_with_cooldown` adding the 190Hz Male Pitch Gate
    and automatic deeper male voice fallback (`Charon` -> `Orus`) on pitch drift.
    Returns `(ok, effective_voice_name)`.
    """
    gender = str(expected_gender or "").strip().lower()
    ceiling_hz = (
        float(male_f0_max_hz)
        if male_f0_max_hz is not None
        else resolve_male_f0_ceiling(default_hz=MALE_PITCH_GATE_MAX_HZ)
    )
    voice_candidates = [voice_name]
    if gender == "male":
        voice_candidates.extend(resolve_grounded_male_retry_voices(voice_name, max_retries=2))

    last_voice = voice_name
    for attempt_idx, cand_voice in enumerate(voice_candidates):
        last_voice = cand_voice
        ok = gemini_tts_with_cooldown(
            text_th=text_th,
            voice_name=cand_voice,
            out_wav=out_wav,
            keys=keys,
            models=models,
            temperature=temperature,
            timeout=timeout,
            min_bytes=min_bytes,
            max_keys=max_keys,
            allow_paid_fallback=allow_paid_fallback,
        )
        if not ok:
            continue
        if gender != "male" or attempt_idx >= len(voice_candidates) - 1:
            return True, cand_voice
        try:
            import audiobook_qc_agent as _aqc

            f0 = _aqc.estimate_median_f0_hz(Path(out_wav))
            if f0 <= 0.0 or f0 <= ceiling_hz:
                return True, cand_voice
            print(
                f"  ⚠️ [Core Pitch Gate] '{cand_voice}' F0={f0:.1f}Hz > {ceiling_hz:.1f}Hz -> switching to deeper voice",
                flush=True,
            )
        except Exception:
            return True, cand_voice
    return Path(out_wav).is_file() and Path(out_wav).stat().st_size > min_bytes, last_voice



