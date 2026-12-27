#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Surgical line-level patcher for cached episodes (modes 01, 02, 03, 09).

Workflow:
  1. Load ``episode_manifest.json`` + cached ``seg_XXX.wav`` + scene images.
  2. Re-synthesize TTS ONLY for specified ``line_numbers`` (via ``thai_tts_normalizer.py``).
  3. Update ONLY affected durations/timestamps and regenerate ``.srt``.
  4. FFmpeg re-mux + burn updated subtitles + ``audio_mastering`` (-14 LUFS).
  5. Validate via ``qc_gate.py`` (blocks delivery on failure unless ``--ignore-qc-fail``).
  6. Deliver patched MP4 to Google Drive and Telegram.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import audio_mastering  # noqa: E402
import dharma_drive_sync  # noqa: E402
import qc_gate  # noqa: E402
import segment_cache  # noqa: E402
import shared_media_core  # noqa: E402
import thai_tts_normalizer  # noqa: E402

MODE_STORY_MAP: Dict[str, str] = {
    "01": "AUDIOBOOK",
    "02": "TRIPITAKA_SERIES",
    "03": "HISTORY_LONGFORM",
    "05": "PSYCH_COMEDY_2D",
    "07": "SHADIAN_ASSET_DIRECTOR",
    "09": "AUTO_ANIME",
    "92": "AUTO_COMPILATION",
}
SUPPORTED_PATCH_MODES = frozenset({"01", "02", "03", "05", "07", "09", "92"})


def normalizer_mode_for(mode_code: str) -> str:
    """Return ``thai_tts_normalizer`` mode name matching channel code."""
    return "ANIME" if segment_cache.normalize_mode_code(mode_code) == "09" else "DHARMA"


def _bgm_category_for(mode_code: str) -> str:
    return "anime" if segment_cache.normalize_mode_code(mode_code) == "09" else "dharma"


def _clean_thai_punctuation(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"[?？]{2,}", "?", s)
    s = re.sub(r"[!！]{2,}", "!", s)
    return s


def parse_line_patch_spec(line_numbers: str, new_texts: str) -> List[Tuple[int, str]]:
    """Parse ``line_numbers`` (e.g. ``"3,7"``) and ``new_texts`` (``"||"``-delimited)."""
    raw_nums = [tok.strip() for tok in str(line_numbers or "").split(",") if tok.strip()]
    if not raw_nums:
        raise ValueError("line_numbers must specify at least one positive integer line number")

    raw_texts = [part.strip() for part in str(new_texts or "").split("||")]
    if len(raw_nums) != len(raw_texts):
        raise ValueError(
            f"Mismatch between line_numbers count ({len(raw_nums)}) and new_texts count ({len(raw_texts)})"
        )

    patches: List[Tuple[int, str]] = []
    seen_ids = set()
    for num_tok, txt in zip(raw_nums, raw_texts):
        if not re.fullmatch(r"\d+", num_tok) or int(num_tok) < 1:
            raise ValueError(f"Invalid line number: {num_tok!r} (expected positive integer)")
        lid = int(num_tok)
        if lid in seen_ids:
            raise ValueError(f"Duplicate line number in line_numbers: {lid}")
        if not txt:
            raise ValueError(f"Replacement text for line {lid} must not be empty")
        seen_ids.add(lid)
        patches.append((lid, txt))
    return patches


def synthesize_patched_line_wav(
    text_tts: str,
    out_wav: Path,
    *,
    voice_name: str = "Charon",
    voice_gender: str = "MALE",
    voice_speed: float = 1.0,
    pad_tail: float = 0.40,
) -> float:
    """Synthesize a single patched line WAV (Gemini TTS -> Edge-TTS -> gTTS) and return duration."""
    out_p = Path(out_wav)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    spoken = str(text_tts or "").strip()
    if not spoken:
        raise ValueError("Cannot synthesize empty text_tts")

    is_female = str(voice_gender or "").upper() in ("FEMALE", "หญิง") or str(voice_name or "").lower() in (
        "aoede",
        "kore",
        "leda",
        "zephyr",
        "vindemiatrix",
    )
    eff_voice = str(voice_name or ("Aoede" if is_female else "Charon")).strip()
    edge_voice = "th-TH-PremwadeeNeural" if is_female else "th-TH-NiwatNeural"
    eff_speed = float(voice_speed or 1.0)
    pct = int(round((eff_speed - 1.0) * 100))
    edge_rate = f"{pct:+d}%"

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        raw_gem = tmp / "gem.wav"
        ok_gem = False
        try:
            ok_gem = shared_media_core.gemini_tts_with_cooldown(
                spoken,
                eff_voice,
                raw_gem,
                temperature=0.2,
                timeout=35,
            )
        except Exception as ex:
            print(f"⚠️ [LinePatch TTS] Gemini TTS error: {str(ex)[:90]}", flush=True)

        if ok_gem and raw_gem.is_file() and raw_gem.stat().st_size > 2000:
            af = shared_media_core.build_thai_tts_audio_filter(
                trim_silence=True,
                speed=eff_speed,
                pad_tail=pad_tail,
            )
            shared_media_core.postprocess_tts_to_wav(raw_gem, out_p, af_filter=af, sample_rate=44100, channels=2)
            return segment_cache.probe_wav_duration(out_p)

        edge_mp3 = tmp / "edge.mp3"
        try:
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "edge_tts",
                    "--voice",
                    edge_voice,
                    f"--rate={edge_rate}",
                    "--text",
                    spoken,
                    "--write-media",
                    str(edge_mp3),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=90,
            )
            if edge_mp3.is_file() and edge_mp3.stat().st_size > 500:
                af_e = shared_media_core.build_thai_tts_audio_filter(
                    trim_silence=False,
                    speed=1.0,
                    pad_tail=pad_tail,
                )
                shared_media_core.postprocess_tts_to_wav(edge_mp3, out_p, af_filter=af_e, sample_rate=44100, channels=2)
                return segment_cache.probe_wav_duration(out_p)
        except Exception as ex:
            print(f"⚠️ [LinePatch TTS] Edge-TTS fallback error: {str(ex)[:90]}", flush=True)

        gtts_mp3 = tmp / "gtts.mp3"
        from gtts import gTTS

        gTTS(text=spoken, lang="th", slow=False).save(str(gtts_mp3))
        af_g = shared_media_core.build_thai_tts_audio_filter(
            trim_silence=False,
            speed=eff_speed,
            pad_tail=pad_tail,
        )
        shared_media_core.postprocess_tts_to_wav(gtts_mp3, out_p, af_filter=af_g, sample_rate=44100, channels=2)
        return segment_cache.probe_wav_duration(out_p)


def apply_line_patches(
    manifest: Dict[str, Any],
    cache_dir: Union[str, Path],
    patches: Sequence[Tuple[int, str]],
    *,
    tts_fn: Optional[Callable[..., float]] = None,
    dict_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Re-synthesize ONLY requested ``line_id`` entries and shift subsequent timestamps cleanly."""
    segment_cache.validate_manifest(manifest)
    c_dir = Path(cache_dir)
    mode_code = segment_cache.normalize_mode_code(manifest["mode"])
    norm_mode = normalizer_mode_for(mode_code)

    ordered = sorted((dict(s) for s in manifest["segments"]), key=lambda s: int(s["line_id"]))
    by_id: Dict[int, Dict[str, Any]] = {int(s["line_id"]): s for s in ordered}

    # Validate every target line ID BEFORE triggering any TTS call.
    missing_ids = [lid for lid, _ in patches if lid not in by_id]
    if missing_ids:
        raise ValueError(
            f"Target line_id(s) not found in manifest: {missing_ids} "
            f"(available: {sorted(by_id.keys())})"
        )

    orig_starts = {int(s["line_id"]): float(s["start_sec"]) for s in ordered}
    orig_ends = {int(s["line_id"]): float(s["end_sec"]) for s in ordered}
    orig_durs = {
        lid: max(0.05, orig_ends[lid] - orig_starts[lid])
        for lid in orig_starts
    }
    orig_gaps: Dict[int, float] = {}
    for i in range(1, len(ordered)):
        prev_id = int(ordered[i - 1]["line_id"])
        cur_id = int(ordered[i]["line_id"])
        orig_gaps[cur_id] = max(0.0, orig_starts[cur_id] - orig_ends[prev_id])

    synth = tts_fn or synthesize_patched_line_wav
    patched_ids = set()
    patched_records: List[Dict[str, Any]] = []
    new_durs = dict(orig_durs)

    voice_name = str(manifest.get("voice_name") or "").strip()
    voice_gender = str(manifest.get("voice_gender") or "MALE").strip().upper()
    voice_speed = float(manifest.get("voice_speed") or 1.0)

    for lid, raw_new_text in patches:
        seg = by_id[lid]
        display_txt = str(raw_new_text).strip()
        tts_txt = thai_tts_normalizer.normalize_for_tts(
            display_txt,
            dict_path=dict_path,
            mode=norm_mode,
        )
        audio_rel = str(seg.get("audio_path") or f"audio/seg_{lid:03d}.wav").strip()
        out_wav = c_dir / audio_rel
        out_wav.parent.mkdir(parents=True, exist_ok=True)

        pad_tail = 0.80 if lid == int(ordered[-1]["line_id"]) else 0.40
        dur_val = synth(
            tts_txt,
            out_wav,
            voice_name=str(seg.get("voice_name") or voice_name or "Charon"),
            voice_gender=voice_gender,
            voice_speed=voice_speed,
            pad_tail=pad_tail,
        )
        if not dur_val or float(dur_val) <= 0.0:
            dur_val = segment_cache.probe_wav_duration(out_wav)
        if not dur_val or float(dur_val) <= 0.0:
            raise RuntimeError(f"Synthesized audio for line {lid} has invalid duration: {out_wav}")

        seg["text_display"] = display_txt
        seg["text_tts"] = tts_txt
        seg["audio_path"] = audio_rel
        new_durs[lid] = round(max(0.05, float(dur_val)), 3)
        patched_ids.add(lid)
        patched_records.append(
            {
                "line_id": lid,
                "text_display": display_txt,
                "text_tts": tts_txt,
                "old_duration_sec": round(orig_durs[lid], 3),
                "new_duration_sec": new_durs[lid],
                "audio_path": audio_rel,
            }
        )

    # Keep lines before the first patched segment untouched; shift subsequent segments smoothly.
    first_patched_idx = next(i for i, s in enumerate(ordered) if int(s["line_id"]) in patched_ids)
    for i in range(first_patched_idx, len(ordered)):
        seg = ordered[i]
        lid = int(seg["line_id"])
        if i == 0:
            st = orig_starts[lid]
        else:
            prev_end = float(ordered[i - 1]["end_sec"])
            st = prev_end + orig_gaps[lid]
        seg["start_sec"] = round(st, 3)
        seg["end_sec"] = round(st + new_durs[lid], 3)

    updated_manifest = dict(manifest)
    updated_manifest["segments"] = ordered
    srt_rel = str(updated_manifest.get("srt_path") or "subtitles.srt").strip() or "subtitles.srt"
    updated_manifest["srt_path"] = srt_rel
    segment_cache.save_manifest(c_dir, updated_manifest)
    srt_path = segment_cache.write_srt_from_manifest(updated_manifest, c_dir / srt_rel)

    return {
        "manifest": updated_manifest,
        "patched_lines": patched_records,
        "srt_path": srt_path,
        "updated_segments": ordered,
    }


def _escape_ffmpeg_filter_path(path_str: str) -> str:
    return (
        str(path_str)
        .replace("\\", "/")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace(",", r"\,")
    )


def _create_fallback_image(out_png: Path, width: int, height: int) -> Path:
    from PIL import Image

    out_png.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (int(width), int(height)), (18, 22, 34)).save(out_png, format="PNG")
    return out_png


def _build_slideshow_concat_file(
    segments: Sequence[Dict[str, Any]],
    cache_dir: Path,
    list_path: Path,
    *,
    width: int,
    height: int,
    fallback_dir: Path,
) -> Path:
    resolved_images: List[Optional[Path]] = [
        segment_cache.resolve_asset_path(cache_dir, str(seg.get("scene_image_path") or ""))
        for seg in segments
    ]
    first_valid = next((p for p in resolved_images if p is not None), None)
    if first_valid is None:
        first_valid = _create_fallback_image(fallback_dir / "_fallback_bg.png", width, height)

    lines: List[str] = []
    last_valid = first_valid
    for seg, img_p in zip(segments, resolved_images):
        chosen = img_p if img_p is not None else last_valid
        last_valid = chosen
        dur = max(0.05, float(seg["end_sec"]) - float(seg["start_sec"]))
        esc_file = chosen.resolve().as_posix().replace("'", r"'\''")
        lines.append(f"file '{esc_file}'")
        lines.append(f"duration {dur:.3f}")
    # Repeat final image line per FFmpeg concat demuxer specification.
    last_esc = last_valid.resolve().as_posix().replace("'", r"'\''")
    lines.append(f"file '{last_esc}'")

    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return list_path


def remux_and_master_patched_video(
    manifest: Dict[str, Any],
    cache_dir: Union[str, Path],
    srt_path: Union[str, Path],
    output_mp4: Union[str, Path],
    *,
    work_dir: Optional[Union[str, Path]] = None,
    timeout: int = 300,
) -> Dict[str, Any]:
    """Concatenate segment WAVs, rebuild slideshow with burned SRT, and master audio to -14 LUFS."""
    c_dir = Path(cache_dir)
    out_mp4 = Path(output_mp4)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    mode_code = segment_cache.normalize_mode_code(manifest["mode"])
    width = int(manifest.get("width") or 1280)
    height = int(manifest.get("height") or 720)
    fps = int(manifest.get("fps") or 24)
    segments = sorted(manifest["segments"], key=lambda s: int(s["line_id"]))

    wav_paths: List[Path] = []
    for seg in segments:
        wp = segment_cache.resolve_asset_path(c_dir, str(seg.get("audio_path") or ""))
        if wp is None:
            raise FileNotFoundError(
                f"Missing cached segment audio for line_id={seg['line_id']}: {seg.get('audio_path')}"
            )
        wav_paths.append(wp)

    tmp_ctx = None
    if work_dir is not None:
        w_dir = Path(work_dir)
        w_dir.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="line_patch_")
        w_dir = Path(tmp_ctx.name)

    try:
        voice_master = w_dir / "voice_master.wav"
        shared_media_core.concat_wav_files(
            wav_paths,
            voice_master,
            list_file=w_dir / "_concat_voice.txt",
            sample_rate=44100,
            channels=2,
        )

        img_concat = _build_slideshow_concat_file(
            segments,
            c_dir,
            w_dir / "_concat_images.txt",
            width=width,
            height=height,
            fallback_dir=w_dir,
        )

        srt_esc = _escape_ffmpeg_filter_path(Path(srt_path).resolve().as_posix())
        font_sz = 20 if width > height else 18
        sub_style = (
            f"FontName=Kanit,FontSize={font_sz},PrimaryColour=&H00FFFFFF&,"
            "OutlineColour=&H00000000&,Outline=2,Shadow=1,Alignment=2,MarginV=36"
        )
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,"
            f"subtitles='{srt_esc}':force_style='{sub_style}'"
        )

        raw_mp4 = w_dir / "raw_patched.mp4"
        remux_cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(img_concat),
            "-i",
            str(voice_master),
            "-vf",
            vf,
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(raw_mp4),
        ]
        res = subprocess.run(remux_cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "ffmpeg remux failed").strip()[:300]
            raise RuntimeError(f"FFmpeg re-mux failed (exit {res.returncode}): {err}")

        resolved_bgm = segment_cache.resolve_asset_path(c_dir, str(manifest.get("bgm_path") or ""))
        bgm_cat = _bgm_category_for(mode_code)
        bgm_vol = float(manifest.get("bgm_volume") or audio_mastering.DEFAULT_BGM_VOLUME)
        master_res = audio_mastering.normalize_and_duck_audio(
            raw_mp4,
            out_mp4,
            bgm_path=resolved_bgm,
            bgm_category=bgm_cat,
            auto_pick_bgm=(resolved_bgm is None),
            bgm_volume=bgm_vol,
        )
        return {
            "output_mp4": out_mp4,
            "voice_master_wav": voice_master,
            "master_result": master_res,
            "remux_command": remux_cmd,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _resolve_patch_telegram_target(mode_code: str) -> Tuple[str, str, str]:
    mc = segment_cache.normalize_mode_code(mode_code)
    yt_tok = os.environ.get("TG_YOUTUBE_BOT_TOKEN", "").strip()
    yt_chat = os.environ.get("TG_YOUTUBE_CHAT_ID", "").strip()
    trip_tok = os.environ.get("TG_TRIPITAKA_BOT_TOKEN", "").strip()
    trip_chat = os.environ.get("TG_TRIPITAKA_CHAT_ID", "").strip()
    main_tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    main_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if mc in ("05", "07", "09"):
        if main_tok and main_chat:
            return main_tok, main_chat, f"Telegram Main (mode {mc})"
        if yt_tok and yt_chat:
            return yt_tok, yt_chat, "Telegram YouTube"
        return "", "", "none"

    if yt_tok and yt_chat:
        return yt_tok, yt_chat, "Telegram YouTube"
    if mc == "02" and trip_tok and trip_chat:
        return trip_tok, trip_chat, "Telegram Tripitaka"
    if main_tok and main_chat:
        return main_tok, main_chat, "Telegram Main"
    return "", "", "none"


def deliver_patched_video(
    mode_code: str,
    episode_id: str,
    mp4_path: Union[str, Path],
    patched_lines: Sequence[Dict[str, Any]],
    qc_result: qc_gate.QCResult,
    *,
    title: str = "",
) -> Dict[str, Any]:
    """Upload patched video to Google Drive and send to Telegram gracefully."""
    mc = segment_cache.normalize_mode_code(mode_code)
    story_mode = MODE_STORY_MAP.get(mc, "TRIPITAKA_SERIES")
    p_mp4 = Path(mp4_path)
    drive_ep = f"{episode_id}_PATCHED"
    drive_url = ""
    try:
        drive_url = dharma_drive_sync.upload_mp4_to_drive(drive_ep, p_mp4, story_mode=story_mode)
    except Exception as ex:
        print(f"⚠️ [LinePatch Drive] อัปโหลดไม่สำเร็จ: {str(ex)[:120]}", flush=True)

    line_list = ", ".join(str(rec["line_id"]) for rec in patched_lines)
    lines = [
        f"🔧 แก้ไขเฉพาะประโยคสำเร็จ | {title or episode_id}",
        f"โหมด {mc} | บรรทัดที่แก้: {line_list}",
    ]
    if qc_result.passed:
        dur = (qc_result.metrics or {}).get("duration_sec")
        lines.append(f"✅ QC PASS ({dur:.1f}s)" if isinstance(dur, (int, float)) else "✅ QC PASS")
    else:
        lines.append(f"⚠️ QC issues: {len(qc_result.issues)}")
    if drive_url:
        lines.append(f"☁️ Drive: {drive_url}")
    caption = _clean_thai_punctuation("\n".join(lines))[:1000]

    bot_tok, chat_id, ch_lbl = _resolve_patch_telegram_target(mc)
    tg_ok = False
    if bot_tok and chat_id:
        tg_ok = shared_media_core.send_telegram_video(
            p_mp4,
            caption,
            bot_tok,
            chat_id,
            filename=f"{segment_cache.safe_episode_slug(episode_id)}_patched.mp4",
            channel_label=ch_lbl,
        )
    else:
        print(f"ℹ️ [LinePatch Telegram] ไม่พบ Token/Chat ID สำหรับโหมด {mc} -> ข้ามการส่ง", flush=True)

    return {"drive_url": drive_url, "telegram_sent": tg_ok, "channel_label": ch_lbl}


def patch_episode(
    *,
    mode: str,
    episode_id: str,
    cache_path: Union[str, Path],
    line_numbers: str,
    new_texts: str,
    output_dir: Union[str, Path] = "_patch_out",
    deliver: bool = True,
    ignore_qc_fail: bool = False,
    tts_fn: Optional[Callable[..., float]] = None,
    dict_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Run full surgical line patch pipeline from cache load to QC-gated delivery."""
    mode_code = segment_cache.normalize_mode_code(mode)
    if mode_code not in SUPPORTED_PATCH_MODES:
        raise ValueError(
            f"Unsupported mode for line patch: {mode!r} (expected {', '.join(sorted(SUPPORTED_PATCH_MODES))})"
        )
    patches = parse_line_patch_spec(line_numbers, new_texts)

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_ep = segment_cache.safe_episode_slug(episode_id)

    manifest, loaded_dir = segment_cache.load_segment_cache(
        cache_path,
        extract_dir=out_dir / "_unpacked_cache",
        episode_id=episode_id,
    )

    # Work on a refreshed copy under output_dir/segment_cache so 14d artifact re-upload stays clean.
    work_cache = out_dir / "segment_cache"
    if loaded_dir.resolve() != work_cache.resolve():
        if work_cache.exists():
            shutil.rmtree(work_cache)
        shutil.copytree(loaded_dir, work_cache)
    else:
        work_cache = loaded_dir

    patch_res = apply_line_patches(
        manifest,
        work_cache,
        patches,
        tts_fn=tts_fn,
        dict_path=dict_path,
    )
    updated_manifest = patch_res["manifest"]
    patched_srt = out_dir / f"{safe_ep}_patched.srt"
    shutil.copy2(patch_res["srt_path"], patched_srt)

    output_mp4 = out_dir / f"{safe_ep}_patched.mp4"
    remux_res = remux_and_master_patched_video(
        updated_manifest,
        work_cache,
        patched_srt,
        output_mp4,
    )

    qc_res = qc_gate.run_qc_gate(
        output_mp4,
        patched_srt,
        episode=f"{episode_id}_PATCHED",
    )
    print(qc_res.telegram_summary, flush=True)

    delivery_info: Dict[str, Any] = {"drive_url": "", "telegram_sent": False, "channel_label": "skipped"}
    delivered = False
    if qc_res.passed or ignore_qc_fail:
        if deliver:
            delivery_info = deliver_patched_video(
                mode_code,
                episode_id,
                output_mp4,
                patch_res["patched_lines"],
                qc_res,
                title=str(updated_manifest.get("title") or episode_id),
            )
            delivered = True
    else:
        print("❌ [LinePatch] QC failed -> blocking Drive/Telegram delivery", flush=True)
        bot_tok, chat_id, _ = _resolve_patch_telegram_target(mode_code)
        if deliver and bot_tok and chat_id:
            qc_gate.send_qc_telegram_alert(qc_res, bot_token=bot_tok, chat_id=chat_id)

    report = {
        "mode": mode_code,
        "episode_id": episode_id,
        "cache_dir": str(work_cache),
        "output_mp4": str(output_mp4),
        "patched_srt": str(patched_srt),
        "patched_lines": patch_res["patched_lines"],
        "qc_passed": qc_res.passed,
        "qc_issues": qc_res.issues,
        "qc_metrics": qc_res.metrics,
        "delivered": delivered,
        "delivery": delivery_info,
        "master_result": {
            "bgm_used": remux_res["master_result"]["bgm_used"],
            "target_lufs": remux_res["master_result"]["target_lufs"],
        },
    }
    (out_dir / f"{safe_ep}_patch_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Surgically patch specific episode lines without full re-render.")
    parser.add_argument("--mode", required=True, help="Channel mode code: 01, 02, 03, 05, 07, 09, or 92.")
    parser.add_argument("--episode-id", required=True, help="Target episode ID (e.g. EP01).")
    parser.add_argument("--cache-dir", required=True, help="Path to segment cache folder, zip, or downloaded artifact dir.")
    parser.add_argument("--line-numbers", required=True, help='Comma-separated 1-based line numbers (e.g. "3,7").')
    parser.add_argument("--new-texts", required=True, help='Replacement texts separated by "||".')
    parser.add_argument("--output-dir", default="_patch_out", help="Output directory for patched MP4, SRT, and refreshed cache.")
    parser.add_argument("--no-deliver", action="store_true", help="Skip Google Drive and Telegram delivery.")
    parser.add_argument("--ignore-qc-fail", action="store_true", help="Deliver even if QC gate reports issues.")
    args = parser.parse_args(argv)

    report = patch_episode(
        mode=args.mode,
        episode_id=args.episode_id,
        cache_path=args.cache_dir,
        line_numbers=args.line_numbers,
        new_texts=args.new_texts,
        output_dir=args.output_dir,
        deliver=not args.no_deliver,
        ignore_qc_fail=args.ignore_qc_fail,
    )
    return 0 if (report["qc_passed"] or args.ignore_qc_fail) else 1


if __name__ == "__main__":
    raise SystemExit(main())
