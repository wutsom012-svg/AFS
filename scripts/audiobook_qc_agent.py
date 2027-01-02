# -*- coding: utf-8 -*-
# Anime-Studio-Factory V13.1 — Pre-Render AI QC Agent (Audio Acoustic QC + Gemini Vision Contact-Sheet QC)
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import json
import re
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from gemini_client import (  # noqa: E402
    API_BASE_GEMINI,
    TIER_VISION_QC,
    extract_gemini_text,
    generate_content_with_rotation,
    parse_json_lenient,
    redact_key_error,
)


def estimate_median_f0_hz(
    wav_path: Path,
    fmin_hz: float = 75.0,
    fmax_hz: float = 350.0,
    expected_gender: str = "",
) -> float:
    """
    Pure-numpy voiced-frame NSDF (Normalized Square Difference Function / McLeod Pitch Method)
    fundamental frequency (F0) estimator (75–350 Hz) with 2x/3x octave-doubling harmonic rejection.
    Returns the median F0 in Hz across voiced frames, or 0.0 if unvoiced/unreadable.
    """
    p = Path(wav_path)
    if not p.exists() or p.stat().st_size < 400:
        return 0.0
    try:
        with wave.open(str(p), "rb") as wf:
            sr = int(wf.getframerate() or 0)
            n_frames = int(wf.getnframes())
            sw = int(wf.getsampwidth())
            ch = int(wf.getnchannels() or 1)
            raw = wf.readframes(n_frames)
        if sr <= 0 or sw != 2 or not raw:
            return 0.0
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if ch > 1:
            samples = samples.reshape(-1, ch).mean(axis=1)
        if len(samples) < int(sr * 0.12):
            return 0.0

        # Anti-aliased block-average decimation to ~8 kHz for fast, accurate 75-350 Hz NSDF
        step = max(1, int(round(sr / 8000.0)))
        if step > 1:
            usable = (len(samples) // step) * step
            if usable < step * 64:
                return 0.0
            x = samples[:usable].reshape(-1, step).mean(axis=1)
            eff_sr = float(sr) / float(step)
        else:
            x = samples
            eff_sr = float(sr)

        rms_global = float(np.sqrt(np.mean(x * x) + 1e-12))
        if rms_global < 1e-4:
            return 0.0

        # 45 ms window ensures >3 full periods even at 75 Hz so sub-harmonic lags stay well-resolved
        win = max(64, int(round(eff_sr * 0.045)))
        hop = max(32, int(round(eff_sr * 0.020)))
        if len(x) < win:
            return 0.0

        min_lag = max(1, int(np.floor(eff_sr / float(fmax_hz))))
        max_lag = min(win - 2, int(np.ceil(eff_sr / float(fmin_hz))))
        if max_lag <= min_lag:
            return 0.0

        total_frames = 1 + (len(x) - win) // hop
        frame_stride = max(1, total_frames // 120)
        energy_thr = (rms_global * 0.35) ** 2
        n_fft = 1 << (2 * win - 1).bit_length()
        lags = np.arange(max_lag + 1, dtype=np.int32)
        exp_gender = str(expected_gender or "").strip().lower()
        f0s: List[float] = []

        for fi in range(0, total_frames, frame_stride):
            i0 = fi * hop
            frame = x[i0 : i0 + win]
            zf = frame - float(np.mean(frame))
            sq = zf * zf
            e0 = float(np.sum(sq))
            if e0 < energy_thr * win:
                continue

            # Unbiased Normalized Square Difference Function: nsdf[tau] = 2*r[tau] / (E_left + E_right)
            # Eliminates the (1 - lag/W) triangle-taper bias that caused 2x octave-doubling on male voices.
            spec = np.fft.rfft(zf, n=n_fft)
            ac = np.fft.irfft(spec * np.conj(spec), n=n_fft)[: max_lag + 1]
            cs = np.empty(win + 1, dtype=np.float64)
            cs[0] = 0.0
            np.cumsum(sq, out=cs[1:])
            denom_e = cs[win - lags] + (cs[win] - cs[lags])
            nsdf = (2.0 * ac) / (denom_e + 1e-12)

            band = nsdf[min_lag : max_lag + 1]
            max_idx = int(np.argmax(band))
            max_corr = float(band[max_idx])
            if max_corr < 0.35:
                continue

            # McLeod Pitch Method: select the first strong local key-maximum >= 0.90 * max_corr
            key_thr = 0.90 * max_corr
            rel_idx = max_idx
            for k in range(1, len(band) - 1):
                vk = float(band[k])
                if vk >= key_thr and vk >= float(band[k - 1]) and vk >= float(band[k + 1]):
                    rel_idx = k
                    break

            best_corr = float(band[rel_idx])
            cand_lag = min_lag + rel_idx

            # Octave-doubling harmonic rejection:
            # For a true periodic voice at `cand_lag`, nsdf[2*cand_lag] <= nsdf[cand_lag].
            # When a strong 2nd/3rd harmonic fooled the picker at `T0/2` or `T0/3`, the true
            # fundamental lag at `2*cand_lag` (or `3*cand_lag`) has a STRICTLY higher NSDF peak.
            for mult in (2, 3):
                sub_center = cand_lag * mult
                if sub_center > max_lag:
                    continue
                sub_lo = max(min_lag, int(round(sub_center * 0.92)))
                sub_hi = min(max_lag, int(round(sub_center * 1.08)))
                if sub_hi <= sub_lo:
                    continue
                sub_slice = nsdf[sub_lo : sub_hi + 1]
                sub_rel = int(np.argmax(sub_slice))
                sub_corr = float(sub_slice[sub_rel])
                sub_lag_cand = sub_lo + sub_rel
                sub_hz_cand = eff_sr / float(sub_lag_cand)
                # Slightly tighter margin when confirming a male fundamental in 75–185 Hz
                margin = 0.02 if (exp_gender == "male" and 75.0 <= sub_hz_cand <= 185.0) else 0.03
                if sub_corr > best_corr + margin:
                    cand_lag = sub_lag_cand
                    rel_idx = cand_lag - min_lag
                    best_corr = sub_corr

            best_lag = float(cand_lag)
            # 3-point parabolic refinement for sub-sample lag accuracy
            if 0 < rel_idx < len(band) - 1:
                y0 = float(band[rel_idx - 1])
                y1 = float(band[rel_idx])
                y2 = float(band[rel_idx + 1])
                denom = y0 - 2.0 * y1 + y2
                if abs(denom) > 1e-9:
                    delta = 0.5 * (y0 - y2) / denom
                    if abs(delta) <= 1.0:
                        best_lag += delta
            if best_lag > 0.0:
                hz = eff_sr / best_lag
                if fmin_hz <= hz <= fmax_hz:
                    f0s.append(hz)

        if not f0s:
            return 0.0
        return round(float(np.median(f0s)), 1)
    except Exception:
        return 0.0


def _analyze_wav_health(
    wav_path: Path,
    text: str,
    qc_profile: str = "",
    expected_gender: str = "",
    male_f0_max_hz: float = 165.0,
) -> Tuple[bool, str, float]:
    if not wav_path.exists() or wav_path.stat().st_size < 2500:
        return False, "ไฟล์เสียงหายหรือเล็กเกินไป", 0.0
    prof = str(qc_profile or "").strip().upper()
    is_en = prof == "ENGLISH_DIALOGUE"
    try:
        with wave.open(str(wav_path), "rb") as wf:
            fr = wf.getframerate() or 44100
            n_frames = wf.getnframes()
            sw = wf.getsampwidth()
            ch = wf.getnchannels() or 1
            raw = wf.readframes(n_frames)
        dur = n_frames / float(fr)
        if dur < 0.4:
            return False, f"เสียงสั้นผิดปกติ ({dur:.2f}s)", dur
        if sw == 2 and raw:
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                samples = samples.reshape(-1, ch).mean(axis=1)
            rms = float(np.sqrt(np.mean(samples * samples) + 1e-12))
            rms_db = 20.0 * float(np.log10(rms + 1e-12))
            if rms_db < -42.0:
                return False, f"เสียงเงียบผิดปกติ (RMS {rms_db:.1f} dB)", dur
            frame_sz = max(1, int(fr * 0.05))
            n_win = len(samples) // frame_sz
            if n_win >= 10:
                blk = samples[: n_win * frame_sz].reshape(n_win, frame_sz)
                blk_rms = np.sqrt(np.mean(blk * blk, axis=1) + 1e-12)
                silent_ratio = float(np.mean(blk_rms < 0.004))
                max_sil_ratio = 0.80 if is_en else 0.72
                min_sil_dur = 4.0 if is_en else 3.0
                if silent_ratio > max_sil_ratio and dur > min_sil_dur:
                    return False, f"ช่วงเงียบเกิน {silent_ratio * 100:.0f}% ({dur:.1f}s)", dur

        clean_len = len(re.sub(r"\s+", "", str(text or "")))
        is_thai_dialogue = prof in ("MODE07", "MODE12", "SHADIAN", "CUTOUT_DRAMA", "THAI_DIALOGUE")
        if is_thai_dialogue and clean_len >= 4:
            # Brisk Thai dialogue/storytelling averages ~11-18 non-space chars/sec.
            # Catch Gemini TTS English prompt-leaks where duration is abnormally long for Thai length.
            min_exp = max(0.45, clean_len / 48.0)
            max_exp = max(4.2, clean_len / 5.2 + 2.8)
            if dur < min_exp:
                return False, f"เสียงอ่านขาดห้วน ({dur:.1f}s จาก {clean_len} ตัวอักษร)", dur
            if dur > max_exp:
                return (
                    False,
                    f"เสียงยาวผิดปกติ/สงสัยอ่าน prompt หลุด ({dur:.1f}s จาก {clean_len} ตัวอักษร, เพดาน {max_exp:.1f}s)",
                    dur,
                )
        elif clean_len >= 25:
            if is_en:
                # Spoken English averages ~11-22 non-space letters/sec (plus trailing turn pause)
                min_exp = max(0.75, clean_len / 42.0)
                max_exp = max(28.0, clean_len / 1.35)
            else:
                min_exp = max(1.0, clean_len / 30.0)
                max_exp = max(14.0, clean_len / 3.2 + 4.0)
            if dur < min_exp:
                return False, f"เสียงอ่านขาดห้วน ({dur:.1f}s จาก {clean_len} ตัวอักษร)", dur
            if dur > max_exp:
                return False, f"เสียงยาวผิดปกติ/มีเสียงหลอน ({dur:.1f}s จาก {clean_len} ตัวอักษร)", dur
        elif not is_en and clean_len >= 6:
            # Even short Thai lines must reject obvious prompt-leaks (e.g., 10s+ audio for a 12-char phrase)
            max_short = max(6.5, clean_len / 3.2 + 3.2)
            if dur > max_short:
                return (
                    False,
                    f"เสียงยาวผิดปกติ/สงสัยอ่าน prompt หลุด ({dur:.1f}s จาก {clean_len} ตัวอักษร, เพดาน {max_short:.1f}s)",
                    dur,
                )

        exp_gender = str(expected_gender or "").strip().lower()
        if exp_gender in ("male", "female"):
            eff_male_max = float(male_f0_max_hz or 165.0)
            med_f0 = estimate_median_f0_hz(wav_path, expected_gender=exp_gender)
            if exp_gender == "male" and med_f0 > eff_male_max:
                return (
                    False,
                    f"เสียงชายหลุดสูงเป็นหญิง (median F0={med_f0:.1f}Hz > {eff_male_max:.1f}Hz)",
                    dur,
                )
            if exp_gender == "female" and med_f0 > 0.0 and med_f0 < 155.0:
                return (
                    False,
                    f"เสียงหญิงหลุดต่ำเป็นชาย (median F0={med_f0:.1f}Hz < 155.0Hz)",
                    dur,
                )

        return True, "OK", dur
    except Exception as ex:
        return False, f"อ่าน WAV ไม่ได้: {str(ex)[:60]}", 0.0


def qc_and_repair_audio_segments(
    seg_wavs: List[Path],
    seg_durs: List[float],
    seg_texts: List[str],
    resynth_fn: Optional[Callable[[int], Tuple[Path, float]]] = None,
    max_retries: int = 2,
    qc_profile: str = "",
) -> Dict[str, Any]:
    total = len(seg_wavs)
    failed_initial = []
    repaired = []
    still_bad = []

    for i in range(total):
        ok, reason, _ = _analyze_wav_health(seg_wavs[i], seg_texts[i] if i < len(seg_texts) else "", qc_profile=qc_profile)
        if ok:
            continue
        failed_initial.append({"idx": i + 1, "reason": reason})
        print(f"🔎 [Audio QC] ท่อน #{i + 1:03d} ไม่ผ่าน: {reason}", flush=True)
        fixed = False
        if resynth_fn is not None:
            for att in range(1, max_retries + 1):
                try:
                    print(f"🔧 [Audio QC Repair] ซ่อมเสียงท่อน #{i + 1:03d} รอบ {att}/{max_retries}...", flush=True)
                    new_wav, new_dur = resynth_fn(i)
                    ok2, reason2, _ = _analyze_wav_health(new_wav, seg_texts[i] if i < len(seg_texts) else "", qc_profile=qc_profile)
                    seg_wavs[i] = new_wav
                    seg_durs[i] = new_dur
                    if ok2:
                        repaired.append(i + 1)
                        fixed = True
                        print(f"✅ [Audio QC Repair] ท่อน #{i + 1:03d} ผ่านแล้ว ({new_dur:.1f}s)", flush=True)
                        break
                    reason = reason2
                except Exception as ex:
                    reason = str(ex)[:70]
        if not fixed:
            still_bad.append({"idx": i + 1, "reason": reason})

    summary = {
        "total_segments": total,
        "initial_failed": len(failed_initial),
        "repaired": repaired,
        "still_bad": still_bad,
    }
    print(
        f"🎙️ [Audio QC Summary] ทั้งหมด {total} ท่อน | ผ่านทันที {total - len(failed_initial)} | ซ่อมผ่าน {len(repaired)} | ยังมีปัญหา {len(still_bad)}",
        flush=True,
    )
    return summary


def _make_contact_sheet_b64(tile_items: List[Tuple[int, Path]], is_landscape: bool) -> str:
    cols = 1 if len(tile_items) == 1 else 2
    rows = (len(tile_items) + cols - 1) // cols
    tw, th = (640, 360) if is_landscape else (360, 640)
    hdr_h = 38
    cell_h = hdr_h + th
    pad = 8
    canvas = Image.new("RGB", (cols * tw + (cols + 1) * pad, rows * cell_h + (rows + 1) * pad), (24, 24, 28))
    dr = ImageDraw.Draw(canvas)

    lbl_font = None
    for _fp in (
        Path(__file__).resolve().parent.parent / "_fonts" / "Kanit-Bold.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ):
        if _fp.exists():
            try:
                lbl_font = ImageFont.truetype(str(_fp), 24)
                break
            except Exception:
                pass

    for pos, (shot_no, img_p) in enumerate(tile_items):
        r_i, c_i = divmod(pos, cols)
        x0 = pad + c_i * (tw + pad)
        y0 = pad + r_i * (cell_h + pad)
        # Dedicated top header strip so the shot number never covers any corner of the image
        dr.rectangle((x0, y0, x0 + tw - 1, y0 + hdr_h - 1), fill=(18, 20, 26), outline=(255, 232, 110), width=1)
        dr.text((x0 + 12, y0 + 5), f"Shot #{shot_no}", fill=(255, 240, 120), font=lbl_font)
        img_y0 = y0 + hdr_h
        try:
            im = Image.open(img_p).convert("RGB").resize((tw, th), Image.LANCZOS)
            canvas.paste(im, (x0, img_y0))
        except Exception:
            dr.rectangle((x0, img_y0, x0 + tw - 1, img_y0 + th - 1), fill=(60, 20, 20))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=88, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _extract_candidate_text(payload: Dict[str, Any]) -> Tuple[str, str]:
    return extract_gemini_text(payload)


def _parse_json_strict(raw_t: str) -> Tuple[Any, bool]:
    return parse_json_lenient(raw_t, expect="any")


def _extract_json_payload(raw_t: str) -> Any:
    obj, ok = _parse_json_strict(raw_t)
    return obj if ok else []


def _compose_flux_prompt(
    base_fix: str,
    attire_guard: str,
    style_suffix: str,
    max_len: int = 910,
    style_prefix: str = "",
    strip_photo_terms: bool = True,
) -> str:
    try:
        import shared_media_core as _smc
        return _smc.compose_flux_prompt(
            base_fix,
            style_prefix=style_prefix,
            tail_parts=[attire_guard, style_suffix],
            max_len=max_len,
            strip_photo_terms=strip_photo_terms,
        )
    except Exception:
        clean_base = re.sub(r"\s+", " ", str(base_fix or "")).strip(" ,.")
        clean_pre = re.sub(r"\s+", " ", str(style_prefix or "")).strip(" ,.")
        clean_att = re.sub(r"\s+", " ", str(attire_guard or "")).strip(" ,.")
        clean_sty = re.sub(r"\s+", " ", str(style_suffix or "")).strip(" ,.")
        tail_parts = [p for p in (clean_att, clean_sty) if p]
        if "no text" not in clean_sty.lower():
            tail_parts.append("no text, no watermark, no letters")
        tail = ", ".join(tail_parts)
        pre_s = f"{clean_pre}, " if (clean_pre and not clean_base.lower().startswith(clean_pre[:24].lower())) else ""
        reserve = len(pre_s) + len(tail) + 2
        if reserve >= max_len - 40:
            tail = tail[: max(40, max_len - len(pre_s) - 42)].rsplit(" ", 1)[0].strip(" ,.")
            reserve = len(pre_s) + len(tail) + 2
        budget = max(40, max_len - reserve)
        if len(clean_base) > budget:
            clean_base = clean_base[:budget].rsplit(" ", 1)[0].strip(" ,.")
        return f"{pre_s}{clean_base}, {tail}"[:max_len].strip(" ,.")


def _redact_err(msg: Any) -> str:
    return redact_key_error(msg, 120)


def _vision_inspect_grid(
    tile_items: List[Tuple[int, Path]],
    excerpts_by_shot: Dict[int, str],
    is_book: bool,
    is_landscape: bool,
    keys: List[str],
    dead_pairs: set,
    batch_idx: int,
    rnd: int = 1,
    state_lock: Optional[threading.Lock] = None,
    model_fail_counts: Optional[Dict[str, int]] = None,
    is_luktham_nature: bool = False,
    qc_profile: str = "",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    b64_grid = _make_contact_sheet_b64(tile_items, is_landscape=is_landscape)
    shot_nums = [sn for sn, _ in tile_items]
    ctx_lines = "\n".join(
        f"- Shot #{sn}: {excerpts_by_shot.get(sn, '(calm ambient transition)')[:160]}"
        for sn in shot_nums
    )
    prof = str(qc_profile or "").strip().upper()
    if prof == "HISTORY":
        style_rule = (
            "1) HISTORICAL REALISM STYLE: Must look like cinematic historical documentary realism with a 35mm film photography aesthetic, "
            "dramatic chiaroscuro lighting, authentic ancient period architecture and textures, atmospheric depth, ships, ancient cities, palaces, maps, artifacts, or landscapes "
            "(NO oil pastel, NO wax crayon, NO cartoon). "
            "Non-Buddhist world & Thai historical settings (European palaces, ancient Rome, Silk Road, Ayutthaya, samurai Japan, sailing ships, period attire/armor) are EXPECTED and ALLOWED. "
            "REJECT if it looks like oil pastel/wax crayon cartoon, flat illustration, harsh plastic 3D CGI, sci-fi neon, or severely distorted image.\n"
            "2) PERIOD AUTHENTICITY & ANATOMY: Period-dressed historical figures, diplomats, scholars, soldiers, or crowds are ALLOWED (pure historical architecture/landscapes without people are ALSO ALLOWED — DO NOT fail images for lacking characters). "
            "REJECT obvious modern anachronisms (smartphones, modern cars, modern streetwear) unless matched to modern narration, and REJECT melted faces, extra/missing limbs, or deformed hands.\n"
        )
        retry_hint = (
            "\nRETRY ROUND GUIDANCE: These shots failed earlier. For any shot that still fails, write a SIMPLER, wide panoramic historical landscape, period architecture, antique map, or sailing ship cinematic historical documentary realism scene (35mm film photography aesthetic) with generous headroom so figure/limb errors cannot recur.\n"
            if rnd >= 2 else ""
        )
        prompt = (
            f"You are a strict Historical Art Director QA inspecting a high-detail labeled contact sheet containing shots {shot_nums} (each shot number is in the header strip directly above its image).\n"
            f"Check EVERY numbered panel carefully against ALL rules:\n"
            f"{style_rule}"
            f"3) COMPOSITION & PERSPECTIVE: REJECT meaningless/floating blobs, broken perspective, or awkwardly cropped heads.\n"
            f"4) CLEANLINESS: REJECT readable text, garbled text, gibberish letters, logos, or watermarks.\n"
            f"5) HISTORICAL RELEVANCE: PASS cinematic historical documentary realism film stills that fit the era/mood of the narration excerpt below.\n"
            f"{retry_hint}\n"
            f"Historical narration per shot:\n{ctx_lines}\n\n"
            f"Return ONLY a JSON array for shots that FAILED (return [] ONLY if ALL panels truly pass every rule!).\n"
            f"IMPORTANT for fix_prompt: Describe historical visual details in English cinematic historical documentary realism, 35mm film photography aesthetic, dramatic chiaroscuro lighting, authentic ancient period architecture and textures, wide scenic framing, and generous headroom.\n"
            f"Each failed item must be:\n"
            f'{{"shot": <number>, "reason": "<short Thai/English reason>", "fix_prompt": "<English cinematic historical documentary realism scene prompt>"}}'
        )
    elif is_luktham_nature or prof == "ENGLISH_DIALOGUE":
        is_en_prof = prof == "ENGLISH_DIALOGUE" and not is_luktham_nature
        nar_lbl = "English dialogue" if is_en_prof else "Thai narration"
        if is_en_prof:
            style_desc = (
                "clean modern editorial watercolor and gouache ambient illustration style "
                "(soft natural daylight, calm everyday atmosphere — quiet park bench, sunlit cafe terrace, misty hills, calm pond, garden path, warm sunset sky)"
            )
            style_short = "modern editorial watercolor and gouache ambient illustration"
            retry_examples = (
                "quiet sunlit park bench, sunlit cafe terrace, misty morning hills, calm pond, garden path, or warm sunset sky"
            )
        else:
            style_desc = (
                "oil pastel, soft crayon, and warm oil painting illustration style "
                "(visible gentle brushstrokes, warm comforting storybook atmosphere, soft natural lighting)"
            )
            style_short = "oil pastel, soft crayon, and warm oil painting illustration"
            retry_examples = (
                "misty morning hills, sunlight filtering through trees, calm river or lotus pond, wildflowers, golden hour clouds, quiet garden path, or serene empty wooden bench under a tree"
            )
        style_rule = (
            f"1) STYLE: Must be a clean, peaceful ambient scenery illustration in {style_desc}. "
            "REJECT if it looks photorealistic, like a real photograph, a harsh 3D render/CGI, glossy digital art, dark horror, harsh neon, or severely distorted.\n"
            "2) ZERO HUMANS & ZERO ANIMALS (HARD RULE): REJECT IMMEDIATELY if ANY human, person, human silhouette, face, hand, "
            "animal, bird, cat, dog, pet, or insect appears anywhere in the image (even tiny or far away). "
            "PASS clean, peaceful empty nature/landscape scenery — DO NOT fail images for lacking characters or people; pure ambient scenery without characters is required.\n"
        )
        retry_hint = (
            f"\nRETRY ROUND GUIDANCE: These shots failed earlier. For any shot that still fails, write a SIMPLER, ultra-calm pure empty scenery prompt "
            f"({retry_examples}) "
            "with ZERO humans and ZERO animals.\n"
            if rnd >= 2 else ""
        )
        prompt = (
            f"You are a strict Art Director QA inspecting a high-detail labeled contact sheet containing shots {shot_nums} (each shot number is in the header strip directly above its image).\n"
            f"Check EVERY numbered panel carefully against ALL rules:\n"
            f"{style_rule}"
            f"3) COMPOSITION & DISTORTION: REJECT severely distorted scenery, meaningless/floating blobs, broken perspective, or awkward artifacts.\n"
            f"4) CLEANLINESS: REJECT any readable text, garbled text, gibberish letters, logos, or watermarks.\n"
            f"5) MOOD HARMONY: PASS peaceful scenery illustrations in {style_short} style that harmonize with the gentle mood of the {nar_lbl} below (NEVER fail an image for lacking characters).\n"
            f"{retry_hint}\n"
            f"{nar_lbl} mood reference per shot:\n{ctx_lines}\n\n"
            f"Return ONLY a JSON array for shots that FAILED (return [] ONLY if ALL panels truly pass every rule!).\n"
            f"IMPORTANT for fix_prompt: Describe ONLY pure peaceful empty ambient scenery in English {style_short} style. "
            f"NEVER include people, human figures, silhouettes, hands, faces, clothing, animals, birds, pets, or insects in fix_prompt.\n"
            f"Each failed item must be:\n"
            f'{{"shot": <number>, "reason": "<short Thai/English reason>", "fix_prompt": "<English serene empty ambient scenery {style_short} prompt>"}}'
        )
    else:
        if is_book:
            style_rule = (
                "1) STYLE: Must look like a flat hand-drawn soft warm muted wax-crayon / oil-pastel storybook illustration on textured cream paper. "
                "REJECT if it looks like a real photograph, photorealistic human photo, glossy 3D CGI, dark horror, or harsh neon.\n"
                "2) PEOPLE, MODESTY & ANATOMY: People are ALLOWED when they fit the narration. "
                "Inspect hands, arms, legs, feet, and faces at ANY distance (wide, medium, or close-up): "
                "REJECT bare back/shoulders, strapless or revealing clothes, melted/distorted faces, extra or missing limbs/fingers, "
                "twisted/merged legs or feet, or unnatural gripping hands.\n"
            )
            retry_hint = (
                "\nRETRY ROUND GUIDANCE: These shots failed earlier. For any shot that still fails, write a SIMPLER, calmer wide scenic storybook prompt "
                "(nature, symbolic objects, or very small distant silhouettes with arms relaxed at sides and generous empty headroom above them) so limb/prop errors cannot recur.\n"
                if rnd >= 2 else ""
            )
            prompt = (
                f"You are a strict Art Director QA inspecting a high-detail labeled contact sheet containing shots {shot_nums} (each shot number is in the header strip directly above its image).\n"
                f"Check EVERY numbered panel carefully against ALL rules:\n"
                f"{style_rule}"
                f"3) PROPS, FRAMING & PERSPECTIVE: REJECT unexplained or random objects held in a character's hand "
                f"(e.g., mystery black stick, remote, tube, phone, melted tool that does not match the narration), "
                f"meaningless/floating blobs, merged objects, broken perspective, or awkwardly cropped heads/chins/bodies.\n"
                f"4) CLEANLINESS: REJECT garbled text, gibberish letters, logos, or watermarks.\n"
                f"5) RELEVANCE: REJECT if the scene clashes badly with the Thai narration excerpt below.\n"
                f"{retry_hint}\n"
                f"Thai narration per shot:\n{ctx_lines}\n\n"
                f"Return ONLY a JSON array for shots that FAILED (return [] ONLY if ALL panels truly pass every rule!).\n"
                f"IMPORTANT for fix_prompt: Describe ONLY positive visual details in English (never write 'NO photo', 'NO hands', or other negative phrases inside fix_prompt). "
                f"Frame subjects inside the middle horizontal band with generous empty headroom above heads, in wide scenic wax-crayon storybook style with modest full-sleeve attire and empty relaxed hands.\n"
                f"Each failed item must be:\n"
                f'{{"shot": <number>, "reason": "<short Thai/English reason>", "fix_prompt": "<pure positive English wax-crayon storybook scene prompt>"}}'
            )
        else:
            style_rule = (
                "1) STYLE: Must look like warm, luminous Cinematic Atmospheric Sacred Realism of an open-air ancient Indian Bodh Gaya forest grove "
                "(lush full emerald-green leafy Bodhi tree canopy, deep teal and emerald twilight sky lit by a glowing golden full moon, warm golden amber clay oil lamp glow, "
                "small terracotta clay diya oil bowls resting on low sandstone steps, volumetric golden rays, blooming sacred lotus pond, floating fireflies, "
                "misty Neranjara river, distant silhouetted hemispherical Sanchi stone dome, dramatic depth of field, rich realistic textures). "
                "NOTE: A simple distant silhouetted hemispherical Buddhist stupa / Sanchi dome IS EXPECTED and ALLOWED (do NOT reject a distant stupa dome as a 'building'). "
                "REJECT ONLY if it shows East Asian curved roofs, tiered Chinese pagodas, modern buildings, hanging lanterns, string lights, paper lanterns, Chinese red lanterns, "
                "bare, leafless, skeletal, gnarled, dead, spooky, or horror tree branches; cold dreary dark atmosphere lacking warm golden light; "
                "duplicate suns/moons (two suns or two moons in one frame); wax crayon, oil pastel, flat cartoon/illustration, sketchy paper drawing, modern clothes, or harsh neon.\n"
                "2) PEOPLE, FRAMING, MODESTY & ANATOMY: Pure open-air landscapes without people are PREFERRED (do NOT fail images for lacking people). "
                "If a monk/human silhouette appears, REJECT IMMEDIATELY if cropped or sliced in half at the bottom or side edge of the frame (headless, waist-cut, or shoulder-cut figure). "
                "Also inspect hands, arms, legs, feet, and faces at ANY distance: REJECT distorted faces, extra or missing limbs/fingers, twisted/merged legs or feet, "
                "unnatural gripping hands, bare back/shoulders, or inappropriate/revealing clothing.\n"
            )
            retry_hint = (
                "\nRETRY ROUND GUIDANCE: These shots failed earlier. For any shot that still fails, write a pure warm luminous OPEN-AIR ancient Indian nature landscape prompt "
                "(lush vibrant emerald-green leafy Bodhi tree canopy, single glowing golden full moon OR soft golden rays on serene teal-blue twilight sky, blooming sacred lotus pond, "
                "low carved sandstone steps with tiny clay diya oil bowls on the ground, optional distant dark silhouetted hemispherical Sanchi stone dome framed by green leafy branches, "
                "pure positive open-air serene imagery with a single celestial light source only) "
                "with generous empty headroom so cropping and limb errors cannot recur.\n"
                if rnd >= 2 else ""
            )
            prompt = (
                f"You are a strict Art Director QA inspecting a high-detail labeled contact sheet containing shots {shot_nums} (each shot number is in the header strip directly above its image).\n"
                f"Check EVERY numbered panel carefully against ALL rules:\n"
                f"{style_rule}"
                f"3) PROPS, FRAMING & PERSPECTIVE: REJECT unexplained or random objects held in a character's hand "
                f"(e.g., mystery black stick, remote, tube, phone, melted tool that does not match the narration), "
                f"meaningless/floating blobs, merged objects, broken perspective, or awkwardly cropped heads/chins/bodies.\n"
                f"4) CLEANLINESS: REJECT garbled text, gibberish letters, logos, or watermarks.\n"
                f"5) RELEVANCE: REJECT if the scene clashes badly with the Thai narration excerpt below.\n"
                f"{retry_hint}\n"
                f"Thai narration per shot:\n{ctx_lines}\n\n"
                f"Return ONLY a JSON array for shots that FAILED (return [] ONLY if ALL panels truly pass every rule!).\n"
                f"IMPORTANT for fix_prompt: Describe ONLY positive visual details in English cinematic atmospheric sacred realism style "
                "(lush vibrant emerald-green leafy Bodhi tree canopy, single glowing golden full moon OR soft golden rays on serene teal-blue twilight sky, blooming sacred lotus pond, "
                "low carved sandstone steps with tiny terracotta clay diya oil bowls on the ground, optional distant silhouetted hemispherical Sanchi stone dome, floating fireflies, single celestial light source only). "
                "Frame subjects cleanly inside the middle horizontal band with generous empty headroom.\n"
                f"Each failed item must be:\n"
                f'{{"shot": <number>, "reason": "<short Thai/English reason>", "fix_prompt": "<English warm luminous lush open-air ancient Indian nature cinematic realism scene prompt>"}}'
            )

    if not keys:
        return [], {"ok": False, "model": "", "error": "no_keys"}

    valid_set = set(shot_nums)

    def _validate_qc_list(raw_t: str) -> Tuple[bool, Any, str]:
        parsed, parse_ok = _parse_json_strict(raw_t)
        if not parse_ok:
            return False, None, "bad_json"
        if isinstance(parsed, dict):
            if "shot" in parsed:
                parsed = [parsed]
            else:
                extracted = None
                for dk in ("failed", "issues", "shots", "panels"):
                    if isinstance(parsed.get(dk), list):
                        extracted = parsed[dk]
                        break
                if extracted is None:
                    return False, None, "unexpected_dict_keys"
                parsed = extracted
        if not isinstance(parsed, list):
            return False, None, "non_list_json"

        cleaned: List[Dict[str, Any]] = []
        for it in parsed:
            if not isinstance(it, dict):
                continue
            try:
                sn = int(re.sub(r"[^\d]", "", str(it.get("shot", ""))))
            except Exception:
                continue
            if sn in valid_set:
                cleaned.append({
                    "shot": sn,
                    "reason": str(it.get("reason") or "QC rejected")[:120],
                    "fix_prompt": str(it.get("fix_prompt") or "").strip(),
                })
        return True, cleaned, ""

    _, meta = generate_content_with_rotation(
        parts=[
            {"text": prompt},
            {"inlineData": {"mimeType": "image/jpeg", "data": b64_grid}},
        ],
        models=TIER_VISION_QC,
        keys=keys,
        temperature=0.2,
        max_output_tokens=4096,
        response_mime_type="application/json",
        timeout=22,
        key_offset=batch_idx,
        quota_sleep_sec=0.4,
        transient_sleep_sec=0.4,
        reject_max_tokens=True,
        dead_pairs=dead_pairs,
        state_lock=state_lock,
        model_fail_counts=model_fail_counts,
        validator=_validate_qc_list,
    )
    if meta.get("ok") and isinstance(meta.get("value"), list):
        return meta["value"], {"ok": True, "model": str(meta.get("model") or ""), "error": ""}
    return [], {"ok": False, "model": "", "error": str(meta.get("error") or "all_attempts_failed")}


def qc_and_repair_shots_vision(
    shot_jpgs: List[Path],
    buckets: List[str],
    style_suffix: str,
    safe_fallback_p: str,
    is_book: bool,
    width: int,
    height: int,
    keys: List[str],
    smc: Any,
    max_rounds: int = 2,
    max_repairs_per_round: int = 12,
    is_luktham_nature: bool = False,
    qc_profile: str = "",
) -> Dict[str, Any]:
    if not keys or not shot_jpgs:
        print("ℹ️ [Vision QC] ข้าม (ไม่มี Gemini Key หรือไม่มีภาพ)", flush=True)
        return {
            "enabled": False,
            "status": "SKIPPED",
            "checked": 0,
            "grids_total": 0,
            "grids_ok": 0,
            "grids_failed": 0,
            "repaired_count": 0,
            "repaired_shots": [],
            "uninspected_shots": [],
            "still_bad": [],
            "api_errors": [],
            "models_used": [],
        }

    excerpts_by_shot = {i + 1: (buckets[i] if i < len(buckets) else "") for i in range(len(shot_jpgs))}
    dead_pairs: set = set()
    state_lock = threading.Lock()
    model_fail_counts: Dict[str, int] = {}
    qc_t0 = time.monotonic()
    max_qc_seconds = 480.0
    to_check = list(range(1, len(shot_jpgs) + 1))
    repaired_history: List[Dict[str, Any]] = []
    api_errors: List[str] = []
    models_used: List[str] = []
    uninspected_shots: List[int] = []
    still_bad_map: Dict[int, Dict[str, Any]] = {}
    init_grids_total = 0
    init_grids_ok = 0
    init_grids_failed = 0
    recheck_grids_ok = 0
    recheck_grids_failed = 0

    prof = str(qc_profile or "").strip().upper()
    strip_photo = True
    if prof == "HISTORY":
        style_prefix = (
            "cinematic historical documentary realism, 35mm film photography aesthetic, "
            "dramatic chiaroscuro lighting, authentic ancient period architecture and textures, "
            "atmospheric depth, NO oil pastel, NO wax crayon, NO cartoon, NO text, NO watermark"
        )
        strip_photo = False
    elif is_luktham_nature:
        style_prefix = "oil pastel and oil painting illustration, soft crayon texture, visible gentle brushstrokes, warm comforting storybook atmosphere, soft natural lighting"
    elif prof == "ENGLISH_DIALOGUE":
        style_prefix = "clean modern editorial watercolor and gouache ambient illustration, soft natural daylight, calm everyday atmosphere"
    elif is_book:
        style_prefix = "flat hand-drawn pastel wax crayon and colored pencil picture-book illustration on textured cream cotton sketchbook paper"
    else:
        style_prefix = (
            "cinematic ultra-detailed atmospheric realism, open-air ancient Indian Bodh Gaya forest grove, "
            "lush full emerald-green leafy Bodhi tree canopy, deep teal and emerald twilight sky lit by a glowing golden full moon, "
            "warm golden amber clay oil lamp glow, volumetric god rays, blooming sacred lotus pond, "
            "distant silhouetted hemispherical Sanchi sandstone stupa, soft glowing golden lotus and floating fireflies, "
            "dramatic depth of field, rich realistic textures, 8k film still, "
            "NO wax crayon, NO oil pastel, NO flat illustration, NO text, NO watermark"
        )
        strip_photo = False

    for rnd in range(1, max_rounds + 1):
        if not to_check:
            break
        if rnd > 1 and (time.monotonic() - qc_t0) >= max_qc_seconds:
            print(f"⏱️ [Vision QC] ใช้เวลาครบงบ {int(max_qc_seconds)}s -> หยุดรอบ {rnd}/{max_rounds} เพื่อกันคิวเรนเดอร์ FFmpeg หมดเวลา", flush=True)
            break
        grid_size = 4
        batches = [to_check[gi:gi + grid_size] for gi in range(0, len(to_check), grid_size)]
        qc_workers = min(3, len(batches), max(1, len(keys)))
        print(f"👁️ [Vision QC รอบ {rnd}/{max_rounds}] ตรวจภาพ {len(to_check)} ช็อต ({len(batches)} กริด, workers={qc_workers})...", flush=True)
        failed_by_shot: Dict[int, Dict[str, Any]] = {}
        rnd_ok = 0
        rnd_fail = 0

        def _run_grid(b_i: int, batch_nums: List[int]) -> Tuple[int, List[int], List[Dict[str, Any]], Dict[str, Any]]:
            tiles = [(sn, shot_jpgs[sn - 1]) for sn in batch_nums if shot_jpgs[sn - 1].exists()]
            if not tiles:
                return b_i, batch_nums, [], {"ok": True, "model": "", "error": "", "skipped": True}
            issues_r, meta_r = _vision_inspect_grid(
                tiles,
                excerpts_by_shot,
                is_book=is_book,
                is_landscape=(width >= height),
                keys=keys,
                dead_pairs=dead_pairs,
                batch_idx=(rnd * 10 + (b_i - 1)),
                rnd=rnd,
                state_lock=state_lock,
                model_fail_counts=model_fail_counts,
                is_luktham_nature=is_luktham_nature,
                qc_profile=qc_profile,
            )
            return b_i, batch_nums, issues_r, meta_r

        grid_results: Dict[int, Tuple[List[int], List[Dict[str, Any]], Dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=qc_workers) as qpool:
            qfuts = [qpool.submit(_run_grid, b_i, batch_nums) for b_i, batch_nums in enumerate(batches, start=1)]
            for qf in as_completed(qfuts):
                b_i, batch_nums, issues, meta = qf.result()
                grid_results[b_i] = (batch_nums, issues, meta)

        for b_i in sorted(grid_results.keys()):
            batch_nums, issues, meta = grid_results[b_i]
            if meta.get("skipped"):
                continue
            if meta.get("ok"):
                rnd_ok += 1
                mdl = str(meta.get("model") or "")
                if mdl and mdl not in models_used:
                    models_used.append(mdl)
                failed_in_batch = set()
                for it in issues:
                    sn_i = int(it["shot"])
                    failed_in_batch.add(sn_i)
                    if sn_i not in failed_by_shot:
                        failed_by_shot[sn_i] = it
                # Any shot in a genuinely inspected grid that was NOT flagged has passed this round
                for sn_ok in batch_nums:
                    if sn_ok not in failed_in_batch:
                        still_bad_map.pop(sn_ok, None)
                if issues:
                    print(f"🚨 [Vision QC R{rnd} Grid {b_i}/{len(batches)} {batch_nums}] {mdl} -> พบไม่ผ่าน {len(failed_in_batch)} ภาพ", flush=True)
                else:
                    print(f"✅ [Vision QC R{rnd} Grid {b_i}/{len(batches)} {batch_nums}] {mdl} -> ผ่านครบ", flush=True)
            else:
                rnd_fail += 1
                err_txt = str(meta.get("error") or "unknown")
                api_errors.append(f"R{rnd}G{b_i}:{err_txt}")
                print(f"⚠️ [Vision QC R{rnd} Grid {b_i}/{len(batches)} {batch_nums}] API ล้มเหลว ({err_txt}) — ไม่นับว่าผ่าน!", flush=True)
                uninspected_shots.extend(batch_nums)

        if rnd == 1:
            init_grids_total = len(batches)
            init_grids_ok = rnd_ok
            init_grids_failed = rnd_fail
        else:
            recheck_grids_ok += rnd_ok
            recheck_grids_failed += rnd_fail

        failed_all = [failed_by_shot[k] for k in sorted(failed_by_shot.keys())]

        if rnd_ok == 0 and rnd_fail > 0:
            print(f"❌ [Vision QC รอบ {rnd}] ตรวจไม่สำเร็จทุกกริด ({rnd_fail}/{len(batches)}) -> หยุดรอบนี้ (ไม่ถือว่าผ่าน QC)", flush=True)
            break
        if not failed_all:
            if rnd_fail == 0:
                print(f"✅ [Vision QC รอบ {rnd}] ผ่านครบทุกช็อตที่ตรวจจริง! ({rnd_ok}/{len(batches)} กริด)", flush=True)
            else:
                print(f"⚠️ [Vision QC รอบ {rnd}] ไม่พบภาพพังในกริดที่ตรวจได้ ({rnd_ok}/{len(batches)} กริด), แต่มี {rnd_fail} กริดตรวจไม่สำเร็จ", flush=True)
            break

        if rnd == max_rounds:
            for it in failed_all:
                still_bad_map[int(it["shot"])] = it
            break

        failed_capped = failed_all[:max_repairs_per_round]
        if len(failed_all) > max_repairs_per_round:
            for it_ov in failed_all[max_repairs_per_round:]:
                still_bad_map[int(it_ov["shot"])] = it_ov
        print(f"🔧 [Vision QC รอบ {rnd}] พบภาพไม่ผ่าน {len(failed_all)} ช็อต -> เจนซ่อมใหม่ {len(failed_capped)} ช็อต", flush=True)
        for it in failed_capped:
            print(f"  • Shot #{it['shot']:02d}: {it['reason']}", flush=True)

        next_check: List[int] = []
        if prof == "HISTORY":
            attire_guard = (
                "wide scenic historical framing with generous headroom above distant figures in the middle horizontal band, "
                "authentic period architecture and period-accurate historical clothing, natural relaxed posture"
            )
        elif is_luktham_nature or prof == "ENGLISH_DIALOGUE":
            attire_guard = (
                "pure peaceful ambient nature scenery only, serene empty landscape with balanced horizon, "
                "no people, no human figures, no silhouettes, no hands, no faces, no animals, no birds, no cats, no dogs, no insects"
            )
        elif is_book:
            attire_guard = "wide scenic storybook framing with generous headroom above small figures in the middle horizontal band, modest comfortable full-sleeve cotton clothing, relaxed empty hands at sides"
        else:
            attire_guard = (
                "pure serene sacred landscape with lush emerald-green leafy Bodhi tree canopy, glowing golden full moon, "
                "warm golden volumetric rays, blooming lotus pond, distant silhouetted hemispherical Sanchi stupa, generous headroom"
            )
        _m02_person_re = re.compile(
            r"\b(?:monks?|buddha|hermit|brahmin|ascetic|disciple|person|people|figure|figures|meditator|pilgrim|man|woman|elder|sage|seated|cross[- ]?legged)\b",
            flags=re.IGNORECASE,
        )
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(failed_capped)))) as pool:
            futs = {}
            for it in failed_capped:
                sn = int(it["shot"])
                base_fix = it["fix_prompt"] or safe_fallback_p
                eff_attire_guard = attire_guard
                if prof not in ("HISTORY", "ENGLISH_DIALOGUE") and not is_luktham_nature and not is_book:
                    base_fix = re.sub(
                        r"\b(?:ZERO|NO|WITHOUT|AVOID|NEVER)\b[^,.;()\n]*",
                        " ",
                        base_fix,
                        flags=re.IGNORECASE,
                    )
                    base_fix = re.sub(r"\s{2,}", " ", base_fix).strip(" ,.;")
                    base_fix = re.sub(
                        r"\b(?:hanging\s+|string\s+|paper\s+|red\s+|chinese\s+|temple\s+|festival\s+|glowing\s+)?(?:lanterns?|string\s+lights?|fairy\s+lights?)\b",
                        "small terracotta earthen oil bowls resting on low stone steps",
                        base_fix,
                        flags=re.IGNORECASE,
                    )
                    base_fix = re.sub(
                        r"\b(?:tiered\s+|chinese\s+|asian\s+)?pagodas?\b",
                        "weathered hemispherical Sanchi sandstone dome",
                        base_fix,
                        flags=re.IGNORECASE,
                    )
                    base_fix = re.sub(
                        r"\b(?:curved\s+|tiled\s+|wooden\s+)?(?:temple\s+|monastery\s+|pagoda\s+|roof\s+)?(?:eaves|roofs?|rooftops?)\b",
                        "lush vibrant green-leafed Bodhi tree canopy",
                        base_fix,
                        flags=re.IGNORECASE,
                    )
                    base_fix = re.sub(
                        r"\b(?:temple\s+|monastery\s+|sanctuary\s+)?(?:gates?|archways?|corridors?|halls?|pavilions?|courtyards?|colonnades?|balconies?|towers?|spires?)\b",
                        "open-air stone-stepped forest clearing",
                        base_fix,
                        flags=re.IGNORECASE,
                    )
                    base_fix = re.sub(
                        r"\b(?:bare|leafless|dead|withered|gnarled|skeletal|twisted|spooky|eerie|haunted|creepy|ominous|horror)\s+(?:tree\s+)?(?:branches|trees?|limbs?|twigs?|forest|woods?)\b",
                        "lush emerald-green leafy Bodhi tree canopy",
                        base_fix,
                        flags=re.IGNORECASE,
                    )
                    base_fix = re.sub(
                        r"\b(?:gnarled|leafless|skeletal|spooky|eerie|haunted|horror)\b",
                        "serene luminous warm sacred",
                        base_fix,
                        flags=re.IGNORECASE,
                    )
                    base_fix = re.sub(
                        r"\b(?:(?:foreground|close[- ]?up|back[- ]?view)\s+)+(?:silhouette\s+of\s+(?:a\s+)?)?(?:buddhist\s+)?monks?\b",
                        "serene lush green Bodhi grove and blooming golden lotus pond",
                        base_fix,
                        flags=re.IGNORECASE,
                    )
                    if _m02_person_re.search(base_fix):
                        eff_attire_guard = (
                            "tiny distant full-body meditating figure in modest full-coverage saffron-ochre traditional robes "
                            "centered in the middle horizontal band with full lotus base visible well above the bottom edge, "
                            "lush emerald-green leafy Bodhi canopy, warm golden full moon rays"
                        )
                full_fix = _compose_flux_prompt(
                    base_fix,
                    eff_attire_guard,
                    style_suffix,
                    max_len=910,
                    style_prefix=style_prefix,
                    strip_photo_terms=strip_photo,
                )
                out_p = shot_jpgs[sn - 1]
                futs[pool.submit(smc.generate_flux_image_failfast, full_fix, out_p, (width, height), sn + rnd * 100, 40, safe_fallback_p)] = (sn, it["reason"], it)
            for fut in as_completed(futs):
                sn, rsn, orig_it = futs[fut]
                try:
                    ok_reg = bool(fut.result())
                    repaired_history.append({"round": rnd, "shot": sn, "reason": rsn, "regenerated": ok_reg})
                    if ok_reg:
                        next_check.append(sn)
                    else:
                        still_bad_map[sn] = {"shot": sn, "reason": f"{rsn} (regen_failed)"[:120], "fix_prompt": orig_it.get("fix_prompt", "")}
                except Exception as ex:
                    err_s = _redact_err(ex)
                    print(f"⚠️ [Vision QC Repair #{sn:02d}] เจนใหม่ไม่สำเร็จ: {err_s}", flush=True)
                    repaired_history.append({"round": rnd, "shot": sn, "reason": rsn, "regenerated": False})
                    still_bad_map[sn] = {"shot": sn, "reason": f"{rsn} (regen_error: {err_s[:40]})"[:120], "fix_prompt": orig_it.get("fix_prompt", "")}
        to_check = sorted(set(next_check))

    still_bad = [still_bad_map[k] for k in sorted(still_bad_map.keys())]
    uninspected_uniq = sorted(set(uninspected_shots))

    if init_grids_ok == 0:
        status = "API_FAILED"
    elif init_grids_failed > 0 or recheck_grids_failed > 0:
        status = "PARTIAL"
    elif still_bad:
        status = "ISSUES_REMAINING"
    else:
        status = "OK"

    summary = {
        "enabled": True,
        "status": status,
        "checked": len(shot_jpgs) - len(uninspected_uniq),
        "total_shots": len(shot_jpgs),
        "grids_total": init_grids_total,
        "grids_ok": init_grids_ok,
        "grids_failed": init_grids_failed,
        "recheck_grids_ok": recheck_grids_ok,
        "recheck_grids_failed": recheck_grids_failed,
        "repaired_count": len(repaired_history),
        "repaired_shots": repaired_history,
        "uninspected_shots": uninspected_uniq,
        "still_bad": still_bad,
        "models_used": models_used,
        "api_errors": api_errors[:10],
    }
    print(
        f"👁️ [Vision QC Summary] status={status} | กริดรอบแรก {init_grids_ok}/{init_grids_total} "
        f"| ตรวจจริง {summary['checked']}/{len(shot_jpgs)} ภาพ | เจนซ่อม {len(repaired_history)} ครั้ง "
        f"| ค้างตรวจไม่ได้ {len(summary['uninspected_shots'])} ภาพ | ค้างไม่ผ่าน {len(still_bad)} ภาพ {[x['shot'] for x in still_bad] if still_bad else ''} | โมเดล {models_used or 'none'}",
        flush=True,
    )
    return summary
