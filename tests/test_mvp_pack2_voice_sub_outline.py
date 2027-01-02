#!/usr/bin/env python3
"""Unit tests for MVP Pack 2: die-cut sprite outline, voice mapping/cache/P90 QC, Thai subtitle & audio sync."""

from __future__ import annotations

import math
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

from engine.cutout_drama import audio_mixer as am12
from engine.cutout_drama.sprite_style import apply_diecut_outline
from engine import shared_voice_sub as svs


def _make_sine_segments(
    segments: list[tuple[float, float]],
    sr: int = 48000,
    amp: float = 0.45,
) -> np.ndarray:
    """Concatenate `(freq_hz, duration_sec)` sine tones with gentle edge tapers."""
    chunks: list[np.ndarray] = []
    for freq_hz, dur_sec in segments:
        n = int(round(sr * dur_sec))
        t = np.arange(n, dtype=np.float32) / float(sr)
        wave_arr = amp * np.sin(2.0 * math.pi * float(freq_hz) * t)
        chunks.append(wave_arr.astype(np.float32))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)


def _write_wav(path: Path, samples: np.ndarray, sr: int = 48000) -> None:
    pcm = (np.clip(samples, -0.98, 0.98) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class TestSpriteDiecutOutline(unittest.TestCase):
    def test_alpha_preservation_white_outline_and_shadow(self) -> None:
        src = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
        draw = ImageDraw.Draw(src)
        draw.rectangle([25, 25, 55, 55], fill=(220, 40, 40, 255))
        orig_copy = src.copy()

        out = apply_diecut_outline(
            src,
            width=5,
            color=(255, 255, 255, 255),
            shadow_offset=(0, 6),
            shadow_alpha=60,
        )

        # Input must not be mutated
        self.assertEqual(src.tobytes(), orig_copy.tobytes())
        self.assertEqual(out.mode, "RGBA")
        # Canvas expanded to keep outline & shadow unclipped inside transparent bounds
        self.assertGreater(out.width, src.width)
        self.assertGreater(out.height, src.height)

        # All four canvas corners remain completely transparent
        for cx, cy in [(0, 0), (out.width - 1, 0), (0, out.height - 1), (out.width - 1, out.height - 1)]:
            self.assertEqual(out.getpixel((cx, cy))[3], 0)

        # Locate the red square center after padding
        arr = np.array(out)
        red_mask = (arr[:, :, 0] > 200) & (arr[:, :, 1] < 80) & (arr[:, :, 3] == 255)
        ys, xs = np.where(red_mask)
        self.assertGreater(len(xs), 0)
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        mid_x = (x0 + x1) // 2

        # Pixels 3px outside top/left/right edge must be crisp white outline
        top_outline = arr[y0 - 3, mid_x]
        self.assertEqual(tuple(int(v) for v in top_outline), (255, 255, 255, 255))

        # Pixel just below the bottom white outline should carry subtle dark drop shadow
        shadow_region = arr[y1 + 6 : y1 + 14, mid_x]
        has_shadow = any(int(px[3]) > 0 and int(px[0]) < 80 for px in shadow_region)
        self.assertTrue(has_shadow, "Expected subtle dark drop shadow below white outline")

    def test_fully_transparent_sprite_stays_transparent(self) -> None:
        empty = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        out = apply_diecut_outline(empty)
        self.assertEqual(out.mode, "RGBA")
        self.assertIsNone(out.getchannel("A").getbbox())


class TestVoiceMappingCacheAndP90QC(unittest.TestCase):
    def test_pond_and_news_anchor_voice_mappings_no_fenrir(self) -> None:
        # pond_student and pond_ceo: Charon primary, Orus fallback, NEVER Fenrir
        for role in ("pond_student", "pond_ceo"):
            self.assertEqual(am12.GEMINI_VOICE_CAST[role]["voice"], "Charon")
            self.assertEqual(am12.GEMINI_VOICE_CAST[role]["fallback_voice"], "Orus")
            self.assertNotEqual(am12.GEMINI_VOICE_CAST[role]["voice"], "Fenrir")
            self.assertEqual(am12._PREFERRED_DYNAMIC_VOICES[role], ("Charon", "male"))
            self.assertEqual(am12.resolve_line_speaker_and_voice(role, "dialogue"), (role, "Charon"))
            fbs = svs.resolve_fallback_voices(role, "Charon", expected_gender="male")
            self.assertEqual(fbs[0], "Orus")
            self.assertNotIn("Fenrir", fbs)

        # news_anchor: explicit female Kore primary, Aoede fallback, even on narration opening lines
        self.assertEqual(am12.GEMINI_VOICE_CAST["news_anchor"]["voice"], "Kore")
        self.assertEqual(am12.GEMINI_VOICE_CAST["news_anchor"]["fallback_voice"], "Aoede")
        self.assertEqual(am12.GEMINI_VOICE_CAST["news_anchor"]["gender"], "female")
        self.assertEqual(am12.resolve_line_speaker_and_voice("news_anchor", "dialogue"), ("news_anchor", "Kore"))
        self.assertEqual(am12.resolve_line_speaker_and_voice("news_anchor", "narration"), ("news_anchor", "Kore"))
        bound = am12.bind_line_voice_state(
            {"speaker": "news_anchor", "type": "narration", "text": "สวัสดีค่ะ"}
        )
        self.assertEqual(bound["speaker"], "news_anchor")
        self.assertEqual(bound["voice_id"], "Kore")
        self.assertEqual(bound["expected_gender"], "female")
        self.assertEqual(svs.resolve_fallback_voices("news_anchor", "Kore", expected_gender="female")[0], "Aoede")

    def test_tts_cache_key_includes_resolved_voice_name(self) -> None:
        stem_charon, dig_charon = am12.compute_line_tts_cache_key("ch01_s01", 0, "Charon", "ทดสอบ")
        stem_fenrir, dig_fenrir = am12.compute_line_tts_cache_key("ch01_s01", 0, "Fenrir", "ทดสอบ")
        stem_kore, dig_kore = am12.compute_line_tts_cache_key("ch01_s01", 0, "Kore", "สวัสดีค่ะ")
        stem_puck, dig_puck = am12.compute_line_tts_cache_key("ch01_s01", 0, "Puck", "สวัสดีค่ะ")

        self.assertIn("Charon", stem_charon)
        self.assertIn("Fenrir", stem_fenrir)
        self.assertIn("Kore", stem_kore)
        self.assertIn("Puck", stem_puck)
        self.assertNotEqual(stem_charon, stem_fenrir)
        self.assertNotEqual(dig_charon, dig_fenrir)
        self.assertNotEqual(stem_kore, stem_puck)
        self.assertNotEqual(dig_kore, dig_puck)

    def test_p90_f0_catches_short_high_pitched_spike(self) -> None:
        # 80% steady low male (125 Hz) + 20% short high spike (245 Hz)
        # Median F0 stays ~125 Hz, while P90 F0 jumps to ~245 Hz and MUST fail QC!
        spiky_audio = _make_sine_segments([(125.0, 1.6), (245.0, 0.4)], sr=48000)
        clean_audio = _make_sine_segments([(125.0, 2.0)], sr=48000)

        spiky_stats = svs.estimate_f0_stats_hz(spiky_audio, sr=48000, expected_gender="male")
        self.assertLess(spiky_stats["median_f0_hz"], 150.0)
        self.assertGreater(spiky_stats["p90_f0_hz"], 220.0)

        ok_spiky, reason_spiky, p90_spiky = svs.check_voice_pitch_qc(
            spiky_audio,
            expected_gender="male",
            male_f0_max_hz=190.0,
            sr=48000,
        )
        self.assertFalse(ok_spiky)
        self.assertIn("P90 F0", reason_spiky)
        self.assertGreater(p90_spiky, 190.0)

        ok_clean, reason_clean, p90_clean = svs.check_voice_pitch_qc(
            clean_audio,
            expected_gender="male",
            male_f0_max_hz=190.0,
            sr=48000,
        )
        self.assertTrue(ok_clean, reason_clean)
        self.assertLessEqual(p90_clean, 190.0)

    def test_synthesize_shot_voice_escalates_on_p90_spike(self) -> None:
        spiky_audio = _make_sine_segments([(125.0, 1.6), (245.0, 0.4)], sr=48000)
        clean_audio = _make_sine_segments([(125.0, 2.0)], sr=48000)
        voices_called: list[str] = []

        def fake_gem(text: str, speaker: str, **kwargs):
            v = kwargs.get("voice_override") or am12.GEMINI_VOICE_CAST[speaker]["voice"]
            voices_called.append(v)
            if v == "Charon":
                return spiky_audio, "gemini_tts:fake"
            return clean_audio, "gemini_tts:fake"

        def fake_post(raw_src: Path, out_wav: Path, **kwargs):
            with wave.open(str(raw_src), "rb") as wf:
                raw = wf.readframes(wf.getnframes())
            arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            _write_wav(out_wav, arr, sr=48000)
            return arr, len(arr) / 48000.0

        with tempfile.TemporaryDirectory() as td:
            out_wav = Path(td) / "pond_student.wav"
            with mock.patch.object(am12, "_synthesize_gemini_tts_shot", side_effect=fake_gem), mock.patch.object(
                am12, "_postprocess_mode12_tts_wav", side_effect=fake_post
            ):
                _samples, dur, eng = am12.synthesize_shot_voice(
                    "ผมสั่งของไปเรียบร้อยแล้วครับ",
                    speaker="pond_student",
                    out_wav=out_wav,
                    line_type="dialogue",
                    allow_edge_fallback=False,
                    allow_offline_fallback=False,
                )
            self.assertEqual(eng, "gemini_tts:fake")
            self.assertAlmostEqual(dur, 2.0, places=2)
            self.assertEqual(voices_called, ["Charon", "Orus"])
            self.assertNotIn("Fenrir", voices_called)


class TestThaiSubtitleBreakingAndSync(unittest.TestCase):
    def test_thai_number_quantity_kept_together(self) -> None:
        text = "ลูกค้าสั่งเข้ามาทั้งหมดร้อยสี่สิบชุดภายในคืนเดียวเลยครับ"
        lines = svs.split_thai_subtitle_lines(text, max_chars=26, tokenize_fn=None)
        self.assertTrue(
            any("ร้อยสี่สิบชุด" in ln for ln in lines),
            f"Expected 'ร้อยสี่สิบชุด' kept together, got {lines}",
        )
        cues = svs.wrap_thai_subtitle_lines(text, max_line_width=24.0, max_lines=2, tokenize_fn=None)
        self.assertTrue(
            any("ร้อยสี่สิบชุด" in cue.replace("\n", "") and "ร้อย\nสี่สิบ" not in cue for cue in cues),
            f"Expected 'ร้อยสี่สิบชุด' unbroken in cues, got {cues}",
        )

    def test_no_dangling_trailing_words_on_non_final_cues(self) -> None:
        for bad_word in ("แต่วัด", "เดี๋ยว", "เกือบ", "แต่", "และ", "เพราะ", "ที่", "ว่า", "กับ", "ของ"):
            raw_chunks = [f"เขาเดินมาถึงหน้าประตู {bad_word}", "แล้วหยุดคิดสักครู่ก่อนเดินต่อ"]
            fixed = svs.rebalance_dangling_thai_cues(raw_chunks, max_chars=36)
            self.assertGreaterEqual(len(fixed), 2)
            self.assertIsNone(
                svs.ends_with_dangling_thai_word(fixed[0]),
                f"Dangling '{bad_word}' remained at end of non-final cue: {fixed}",
            )
            self.assertIn(bad_word, fixed[1], f"Expected '{bad_word}' moved to start of next cue: {fixed}")

    def test_exact_subtitle_audio_sync(self) -> None:
        segments = [
            {"text": "สวัสดีค่ะ", "duration_sec": 1.125},
            {"text": "วันนี้มีข่าวด่วนเรื่องธุรกิจ", "samples": np.zeros(int(48000 * 2.35), dtype=np.float32), "sr": 48000},
            {"text": "ติดตามรายละเอียดได้เลยค่ะ", "duration_sec": 1.775},
        ]
        timeline = svs.build_synced_subtitle_timeline(segments, start_sec=0.35, gap_sec=0.18)
        self.assertEqual(len(timeline), 3)

        self.assertAlmostEqual(timeline[0]["start_sec"], 0.35, places=3)
        self.assertAlmostEqual(timeline[0]["end_sec"], 1.475, places=3)
        self.assertAlmostEqual(timeline[1]["start_sec"], 1.655, places=3)
        self.assertAlmostEqual(timeline[1]["end_sec"], 4.005, places=3)
        self.assertAlmostEqual(timeline[2]["start_sec"], 4.185, places=3)
        self.assertAlmostEqual(timeline[2]["end_sec"], 5.96, places=3)


if __name__ == "__main__":
    unittest.main()
