#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Single-Line Audio Patch CLI (`scripts/patch_audio_segment.py`).

Synthesizes one replacement Thai voice line using `gemini-3.8-flash-lite-tts`
(with automatic key rotation & safe fallback) and splices it cleanly over the
exact `[start, end]` timestamp window of `--input-mp4` via FFmpeg with short
crossfades and `-c:v copy` (ZERO video frame re-rendering).

Example:
  python scripts/patch_audio_segment.py \
      --input-mp4 output/ep01.mp4 \
      --start 41.2 \
      --end 45.8 \
      --text "เฮ้ย พีท นายไปซุ่มอ่านโจทย์ข้อนี้มาจากไหน" \
      --voice Aoede \
      --output-mp4 output/ep01_patched.mp4
"""
from __future__ import annotations

import argparse
import math
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

DEFAULT_TTS_MODEL = "gemini-3.8-flash-lite-tts"
TTS_MODEL_CHAIN: Tuple[str, ...] = (
    "gemini-3.8-flash-lite-tts",
    "gemini-3.8-flash-tts",
    "gemini-2.5-flash-preview-tts",
)
SAMPLE_RATE = 48000


def _read_wav_stereo_float(path: Path, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Decode any audio/video container's audio stream to stereo float32 PCM at `sr` Hz."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "2",
        "-ar",
        str(int(sr)),
        "-f",
        "f32le",
        "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, check=True)
    raw = np.frombuffer(res.stdout, dtype=np.float32)
    n_frames = len(raw) // 2
    if n_frames <= 0:
        return np.zeros((0, 2), dtype=np.float32)
    return raw[: n_frames * 2].reshape(n_frames, 2).copy()


def _write_wav_stereo(path: Path, stereo: np.ndarray, sr: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.asarray(stereo, dtype=np.float32)
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    safe = np.clip(np.nan_to_num(arr, nan=0.0, posinf=0.98, neginf=-0.98), -0.98, 0.98)
    pcm = (safe * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm.tobytes())


def synthesize_replacement_line(
    text: str,
    voice: str,
    out_wav: Path,
    *,
    model: str = DEFAULT_TTS_MODEL,
    speed: float = 1.0,
) -> Dict[str, Any]:
    """Synthesize a single Thai replacement line via `gemini-3.8-flash-lite-tts` (with fallback)."""
    import shared_media_core as smc
    import thai_tts_normalizer as ttn

    clean_text = ttn.normalize_for_tts(str(text or "").strip(), mode="DHARMA") or str(text or "").strip()
    if not clean_text:
        raise ValueError("Replacement text must not be empty")

    primary_model = str(model or DEFAULT_TTS_MODEL).strip() or DEFAULT_TTS_MODEL
    models = tuple(dict.fromkeys((primary_model,) + TTS_MODEL_CHAIN))

    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = out_wav.with_name(f"{out_wav.stem}_raw.wav")

    engine = f"gemini:{primary_model}"
    ok = smc.gemini_tts_with_cooldown(
        clean_text,
        str(voice or "Puck").strip() or "Puck",
        raw_wav,
        models=models,
        temperature=0.2,
        timeout=36,
        min_bytes=2000,
    )
    if not ok or not raw_wav.is_file():
        v_low = str(voice or "").strip().lower()
        is_female = v_low in ("aoede", "leda", "kore", "zephyr", "th-th-premwadeeneural", "th-th-acharaneural")
        edge_v = "th-TH-PremwadeeNeural" if is_female else "th-TH-NiwatNeural"
        edge_mp3 = out_wav.with_name(f"{out_wav.stem}_edge.mp3")
        ok_edge = smc.synthesize_edge_tts_safe(
            clean_text,
            edge_mp3,
            voice=edge_v,
            rate="+6%",
            timeout=45,
        )
        if not ok_edge or not edge_mp3.is_file():
            raise RuntimeError(f"Failed to synthesize replacement audio for voice={voice}")
        raw_wav = edge_mp3
        engine = f"edge:{edge_v}"

    af = smc.build_thai_tts_audio_filter(
        trim_silence=True,
        speed=float(speed),
        pad_tail=0.06,
        highpass_hz=80,
        fade_in_sec=0.012,
        loudnorm=True,
    )
    smc.postprocess_tts_to_wav(raw_wav, out_wav, af_filter=af, sample_rate=SAMPLE_RATE, channels=2)
    try:
        raw_wav.unlink(missing_ok=True)
    except OSError:
        pass
    dur = smc.probe_media_duration(out_wav, default=0.0)
    return {
        "wav_path": str(out_wav),
        "normalized_text": clean_text,
        "voice": voice,
        "model": primary_model,
        "engine": engine,
        "duration_sec": round(dur, 3),
    }


def splice_audio_window(
    base_stereo: np.ndarray,
    replacement_stereo: np.ndarray,
    *,
    start_sec: float,
    end_sec: float,
    sr: int = SAMPLE_RATE,
    crossfade_ms: float = 35.0,
    fit_to_window: bool = True,
) -> np.ndarray:
    """
    Splice `replacement_stereo` cleanly over `[start_sec, end_sec]` of `base_stereo`
    with smooth raised-cosine crossfades at both boundaries, preserving total audio duration
    so video/audio sync for the rest of the MP4 remains untouched.
    """
    if start_sec < 0 or end_sec <= start_sec:
        raise ValueError(f"Invalid time window: start={start_sec}, end={end_sec}")
    total_n = len(base_stereo)
    if total_n == 0:
        raise ValueError("Base audio track is empty")

    s_idx = max(0, min(total_n, int(round(start_sec * sr))))
    e_idx = max(s_idx + 1, min(total_n, int(round(end_sec * sr))))
    win_n = e_idx - s_idx

    rep = np.asarray(replacement_stereo, dtype=np.float32)
    if rep.ndim == 1:
        rep = np.stack([rep, rep], axis=1)

    if fit_to_window:
        if len(rep) > win_n:
            # Trim gently with a short fade-out so we never shift downstream A/V timestamps
            rep_fit = rep[:win_n].copy()
        elif len(rep) < win_n:
            # Center-left pad with silence inside the exact replacement window
            rep_fit = np.zeros((win_n, 2), dtype=np.float32)
            rep_fit[: len(rep)] = rep
        else:
            rep_fit = rep.copy()
    else:
        rep_fit = rep.copy()

    # Match loudness level smoothly to surrounding program audio if base window had speech
    base_win = base_stereo[s_idx:e_idx]
    base_rms = float(np.sqrt(np.mean(base_win.astype(np.float64) ** 2))) if len(base_win) else 0.0
    rep_rms = float(np.sqrt(np.mean(rep_fit.astype(np.float64) ** 2))) if len(rep_fit) else 0.0
    if base_rms > 0.01 and rep_rms > 0.01:
        gain = max(0.55, min(1.65, base_rms / rep_rms))
        rep_fit = np.clip(rep_fit * gain, -0.96, 0.96)

    out = base_stereo.copy()
    xf = min(
        int(round(sr * max(2.0, float(crossfade_ms)) / 1000.0)),
        win_n // 3,
        max(1, s_idx),
        max(1, total_n - e_idx),
    )

    if xf > 1:
        ramp_in = (0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, xf, dtype=np.float32))))[:, None]
        ramp_out = 1.0 - ramp_in
        out[s_idx : s_idx + xf] = base_stereo[s_idx : s_idx + xf] * ramp_out + rep_fit[:xf] * ramp_in
        if win_n > 2 * xf:
            out[s_idx + xf : e_idx - xf] = rep_fit[xf : win_n - xf]
        out[e_idx - xf : e_idx] = rep_fit[win_n - xf :] * ramp_out + base_stereo[e_idx - xf : e_idx] * ramp_in
    else:
        out[s_idx:e_idx] = rep_fit[:win_n]

    return out


def patch_mp4_audio_segment(
    input_mp4: Path,
    start_sec: float,
    end_sec: float,
    text: str,
    voice: str,
    output_mp4: Path,
    *,
    crossfade_ms: float = 35.0,
    speed: float = 1.0,
    model: str = DEFAULT_TTS_MODEL,
    synth_fn: Any = None,
) -> Dict[str, Any]:
    """
    Replace audio inside `[start_sec, end_sec]` of `input_mp4` with one newly synthesized line
    and remux using FFmpeg `-c:v copy` (zero video frame re-rendering).
    """
    in_p = Path(input_mp4)
    out_p = Path(output_mp4)
    if not in_p.is_file():
        raise FileNotFoundError(f"Input MP4 not found: {in_p}")
    if start_sec < 0 or end_sec <= start_sec:
        raise ValueError(f"Invalid patch window [{start_sec}, {end_sec}]")
    out_p.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="afs_audio_patch_") as td:
        td_p = Path(td)
        rep_wav = td_p / "replacement_line.wav"
        patched_wav = td_p / "patched_master.wav"

        synth_callable = synth_fn if synth_fn is not None else synthesize_replacement_line
        synth_meta = synth_callable(text, voice, rep_wav, model=model, speed=speed)

        base_audio = _read_wav_stereo_float(in_p, sr=SAMPLE_RATE)
        rep_audio = _read_wav_stereo_float(rep_wav, sr=SAMPLE_RATE)
        spliced = splice_audio_window(
            base_audio,
            rep_audio,
            start_sec=start_sec,
            end_sec=end_sec,
            sr=SAMPLE_RATE,
            crossfade_ms=crossfade_ms,
        )
        _write_wav_stereo(patched_wav, spliced, sr=SAMPLE_RATE)

        mux_cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(in_p),
            "-i",
            str(patched_wav),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "2",
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_p),
        ]
        subprocess.run(mux_cmd, check=True)

    return {
        "ok": True,
        "input_mp4": str(in_p),
        "output_mp4": str(out_p),
        "start_sec": float(start_sec),
        "end_sec": float(end_sec),
        "crossfade_ms": float(crossfade_ms),
        "video_reencoded": False,
        "ffmpeg_video_codec": "copy",
        "synthesis": synth_meta,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Splice a single newly synthesized Thai TTS line cleanly over [start, end] of an MP4 without re-rendering video frames."
    )
    p.add_argument("--input-mp4", required=True, help="Source MP4 video path")
    p.add_argument("--start", type=float, required=True, help="Replacement window start time in seconds")
    p.add_argument("--end", type=float, required=True, help="Replacement window end time in seconds")
    p.add_argument("--text", required=True, help="Replacement Thai spoken line")
    p.add_argument("--voice", default="Puck", help="Gemini TTS prebuilt voice name (e.g. Puck, Charon, Aoede, Fenrir, Orus, Leda)")
    p.add_argument("--output-mp4", required=True, help="Destination patched MP4 path")
    p.add_argument("--crossfade-ms", type=float, default=35.0, help="Boundary crossfade duration in milliseconds (default 35)")
    p.add_argument("--speed", type=float, default=1.0, help="TTS speaking tempo multiplier (default 1.0)")
    p.add_argument("--model", default=DEFAULT_TTS_MODEL, help=f"Primary Gemini TTS model (default {DEFAULT_TTS_MODEL})")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    res = patch_mp4_audio_segment(
        input_mp4=Path(args.input_mp4),
        start_sec=float(args.start),
        end_sec=float(args.end),
        text=str(args.text),
        voice=str(args.voice),
        output_mp4=Path(args.output_mp4),
        crossfade_ms=float(args.crossfade_ms),
        speed=float(args.speed),
        model=str(args.model),
    )
    print(
        f"✅ [AudioPatch] {res['output_mp4']} | window=[{res['start_sec']:.2f}s..{res['end_sec']:.2f}s] "
        f"| voice={args.voice} | engine={res['synthesis'].get('engine')} | -c:v copy",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
