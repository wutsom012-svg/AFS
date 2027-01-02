"""Comprehensive unit tests for Mode 12 Hybrid LHOPLAY Engine & Shared Voice/Subtitle Core."""

from __future__ import annotations

import json
import math
import os
import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine import shared_voice_sub as svs
from engine.cutout_drama import ALL_SHOT_TEMPLATES, LHOPLAY_SHOT_PRESETS, SHOT_TEMPLATES
from engine.cutout_drama import audio_mixer as am12
from engine.cutout_drama import run_mode12 as rm12
from engine.cutout_drama import scene_renderer as sr12
from engine.cutout_drama import story_queue as sq12
from engine.cutout_drama import story_writer as sw12
from engine.cutout_drama import visual_director as vd12
import shared_media_core as smc


def _make_tone_with_pauses(
    cue_durations: list[float],
    *,
    sr: int = 48000,
    freq_hz: float = 140.0,
    pause_sec: float = 0.45,
) -> np.ndarray:
    """Synthesize deterministic tone bursts separated by clean silence intervals."""
    parts: list[np.ndarray] = [np.zeros(int(sr * 0.08), dtype=np.float32)]
    for idx, dur in enumerate(cue_durations):
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
        seg = (0.35 * np.sin(2.0 * math.pi * freq_hz * t)).astype(np.float32)
        parts.append(seg)
        if idx < len(cue_durations) - 1:
            parts.append(np.zeros(int(sr * pause_sec), dtype=np.float32))
    parts.append(np.zeros(int(sr * 0.08), dtype=np.float32))
    return np.concatenate(parts)


def _write_pcm_wav(path: Path, samples: np.ndarray, sr: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


class TestHybridLhoplaySharedVoiceAndSub(unittest.TestCase):
    def test_per_char_block_single_api_call_and_exact_silence_slicing(self) -> None:
        sr = 48000
        cues = [
            {"text": "บรรทัดแรกของพีทในบทนี้ครับ"},
            {"text": "บรรทัดที่สองเราต้องรีบเช็กข้อสอบเก่า"},
            {"text": "บรรทัดที่สามคะแนนต้องขยับขึ้นให้ได้"},
            {"text": "บรรทัดที่สี่พรุ่งนี้เช้าเริ่มติวพร้อมกัน"},
            {"text": "บรรทัดที่ห้าห้ามยอมแพ้เด็ดขาด"},
        ]
        block_audio = _make_tone_with_pauses([0.9, 1.1, 1.0, 1.2, 0.85], sr=sr, freq_hz=145.0, pause_sec=0.45)

        calls: list[str] = []

        def fake_synth(joined_text: str, blk: list[dict]) -> tuple[np.ndarray, str]:
            calls.append(joined_text)
            return block_audio, "gemini_tts:test"

        clips, stats = svs.synthesize_speaker_block_with_fallback(
            speaker="pete",
            cues=cues,
            synth_fn=fake_synth,
            sr=sr,
        )
        self.assertEqual(len(calls), 1, "All 5 cues for one speaker should synthesize in 1 API call")
        self.assertEqual(len(clips), 5)
        self.assertEqual(stats["api_calls"], 1)
        self.assertFalse(stats["fallback_triggered"])
        for arr, eng in clips:
            self.assertEqual(eng, "gemini_tts:test")
            self.assertGreater(len(arr), int(sr * 0.4))

    def test_per_char_block_guardrail_falls_back_only_for_mismatched_speaker(self) -> None:
        sr = 48000
        # Speaker A (pete): clean 4 cues -> 1 API call, zero fallback
        cues_a = [{"text": f"พีทพูดประโยคที่ {i} แบบต่อเนื่องครับ"} for i in range(1, 5)]
        audio_a = _make_tone_with_pauses([0.8, 0.9, 0.85, 0.95], sr=sr, freq_hz=140.0, pause_sec=0.45)
        calls_a = 0

        def synth_a(txt: str, blk: list[dict]):
            nonlocal calls_a
            calls_a += 1
            return audio_a, "gemini_tts:test"

        clips_a, stats_a = svs.synthesize_speaker_block_with_fallback(
            speaker="pete", cues=cues_a, synth_fn=synth_a, sr=sr
        )
        self.assertEqual(calls_a, 1)
        self.assertEqual(len(clips_a), 4)
        self.assertFalse(stats_a["fallback_triggered"])

        # Speaker B (may): 7 cues where full 7-cue block has NO silence breaks (mismatch!),
        # triggering automatic fallback for ONLY Speaker B into 3-4 line sub-blocks (never hard-crashing).
        cues_b = [{"text": f"เมย์อธิบายข้อสอบข้อที่ {i} ให้เข้าใจง่ายที่สุด"} for i in range(1, 8)]
        sub_calls_b: list[int] = []

        def synth_b(txt: str, blk: list[dict]):
            sub_calls_b.append(len(blk))
            if len(blk) >= 5:
                # Continuous tone with ZERO pauses -> silence slicer sees 1 segment != 7
                t = np.linspace(0.0, 6.0, int(sr * 6.0), endpoint=False, dtype=np.float32)
                return (0.3 * np.sin(2.0 * math.pi * 220.0 * t)).astype(np.float32), "gemini_tts:test"
            # 3-4 line sub-block returns clean silence-separated cues
            return _make_tone_with_pauses([0.8] * len(blk), sr=sr, freq_hz=220.0, pause_sec=0.45), "gemini_tts:test"

        clips_b, stats_b = svs.synthesize_speaker_block_with_fallback(
            speaker="may", cues=cues_b, synth_fn=synth_b, sr=sr, sub_block_size=3
        )
        self.assertEqual(len(clips_b), 7)
        self.assertTrue(stats_b["fallback_triggered"])
        self.assertGreaterEqual(stats_b["sub_blocks_used"], 2)
        self.assertEqual(sub_calls_b[0], 7)
        self.assertTrue(all(n <= 4 for n in sub_calls_b[1:]), f"Sub-blocks must be <=4 lines: {sub_calls_b}")
        # Confirm Speaker A was completely unaffected
        self.assertEqual(calls_a, 1)

    def test_male_pitch_gate_190hz_and_charon_orus_fallback_no_fenrir_repeat(self) -> None:
        self.assertAlmostEqual(svs.MALE_PITCH_GATE_MAX_HZ, 190.0)
        self.assertAlmostEqual(smc.MALE_PITCH_GATE_MAX_HZ, 190.0)
        # Never repeat Fenrir when primary is Fenrir or Puck
        self.assertEqual(svs.resolve_grounded_male_retry_voices("Fenrir", max_retries=2), ["Charon", "Orus"])
        self.assertEqual(svs.resolve_grounded_male_retry_voices("Puck", max_retries=2), ["Charon", "Orus"])
        self.assertEqual(svs.resolve_grounded_male_retry_voices("Charon", max_retries=2), ["Orus", "Puck"])

        sr = am12.SAMPLE_RATE
        t = np.linspace(0.0, 1.8, int(sr * 1.8), dtype=np.float32)
        male_182 = (0.3 * np.sin(2.0 * math.pi * 182.0 * t)).astype(np.float32)
        high_206 = (0.3 * np.sin(2.0 * math.pi * 206.0 * t)).astype(np.float32)
        deep_125 = (0.3 * np.sin(2.0 * math.pi * 125.0 * t)).astype(np.float32)

        def fake_postproc(raw_src: Path, out_wav: Path, **kw):
            shutil.copyfile(raw_src, out_wav)
            with wave.open(str(out_wav), "rb") as wf:
                arr = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            return arr, len(arr) / float(sr)

        # 1) 182 Hz male PASSES on attempt 1 under 190.0 Hz ceiling (would have failed old 165.0 Hz)
        with tempfile.TemporaryDirectory() as td:
            out1 = Path(td) / "ton_182.wav"
            with (
                mock.patch.object(am12, "_synthesize_gemini_tts_shot", return_value=(male_182, "gemini_tts:test")) as m_g,
                mock.patch.object(am12, "_postprocess_mode12_tts_wav", side_effect=fake_postproc),
            ):
                _, dur, _ = am12.synthesize_shot_voice(
                    "ต้นพูดจังหวะตื่นเต้นแต่ยังเป็นเสียงผู้ชายแท้ครับ",
                    speaker="ton",
                    out_wav=out1,
                    allow_offline_fallback=False,
                    allow_edge_fallback=False,
                    line_type="dialogue",
                )
            self.assertGreater(dur, 1.0)
            self.assertEqual(m_g.call_count, 1)

        # 2) Fenrir speaker (ton) hitting 206 Hz retries Charon -> Orus (NEVER repeats Fenrir)
        seen_overrides: list[str | None] = []

        def fake_fenrir_retry(clean_text: str, **kwargs):
            vo = kwargs.get("voice_override")
            seen_overrides.append(vo)
            if vo == "Orus":
                return deep_125, "gemini_tts:test"
            return high_206, "gemini_tts:test"

        with tempfile.TemporaryDirectory() as td:
            out2 = Path(td) / "ton_retry.wav"
            with (
                mock.patch.object(am12, "_synthesize_gemini_tts_shot", side_effect=fake_fenrir_retry),
                mock.patch.object(am12, "_postprocess_mode12_tts_wav", side_effect=fake_postproc),
            ):
                _, dur2, _ = am12.synthesize_shot_voice(
                    "ต้นเตือนเพื่อนให้ตั้งสติในห้องสอบทันที",
                    speaker="ton",
                    out_wav=out2,
                    allow_offline_fallback=False,
                    allow_edge_fallback=False,
                    line_type="dialogue",
                )
            self.assertGreater(dur2, 1.0)
            self.assertEqual(seen_overrides, [None, "Charon", "Orus"])
            self.assertNotIn("Fenrir", seen_overrides)

        # 3) If all Gemini male voices have male median (<=170Hz) with Thai tone P90 spikes (202-222Hz),
        # keep the lowest-P90 Gemini take instead of switching to Edge-TTS mid-episode.
        t_long = np.linspace(0.0, 2.0, int(sr * 2.0), dtype=np.float32)
        n_low = int(len(t_long) * 0.80)

        def _make_spiky_male(med_hz: float, spike_hz: float) -> np.ndarray:
            arr = np.empty_like(t_long)
            arr[:n_low] = 0.3 * np.sin(2.0 * math.pi * med_hz * t_long[:n_low])
            arr[n_low:] = 0.3 * np.sin(2.0 * math.pi * spike_hz * t_long[n_low:])
            return arr

        spiky_215 = _make_spiky_male(132.0, 215.0)
        spiky_202 = _make_spiky_male(128.0, 202.0)
        spiky_210 = _make_spiky_male(145.0, 210.0)

        def fake_all_spiky(clean_text: str, **kwargs):
            vo = kwargs.get("voice_override")
            if vo == "Charon":
                return spiky_202, "gemini_tts:charon"
            if vo == "Orus":
                return spiky_210, "gemini_tts:orus"
            return spiky_215, "gemini_tts:primary"

        with tempfile.TemporaryDirectory() as td:
            out3 = Path(td) / "narrator_spiky.wav"
            with (
                mock.patch.object(am12, "_synthesize_gemini_tts_shot", side_effect=fake_all_spiky),
                mock.patch.object(am12, "_postprocess_mode12_tts_wav", side_effect=fake_postproc),
                mock.patch.object(am12, "_edge_tts_save") as m_edge,
            ):
                _, dur3, eng3 = am12.synthesize_shot_voice(
                    "ต้นเดินเข้ามาในห้องสอบด้วยใจที่นิ่งสนิทและพร้อมสู้เต็มที่",
                    speaker="narrator",
                    out_wav=out3,
                    allow_offline_fallback=False,
                    allow_edge_fallback=True,
                    line_type="narration",
                )
            self.assertGreater(dur3, 1.5)
            self.assertEqual(eng3, "gemini_tts:charon")
            self.assertTrue(out3.is_file() and out3.stat().st_size > 1000)
            m_edge.assert_not_called()

        # 4) Stale edge_tts_fallback entries in _line_tts_cache must be ignored when Gemini keys are present
        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td) / "_line_tts_cache"
            src_w = _write_pcm_wav(Path(td) / "src.wav", deep_125)
            with mock.patch.object(am12, "get_gemini_api_keys", return_value=[]):
                am12._save_cached_line_audio(
                    cdir, "ch01_s01", 0, "narrator", "Puck", "ทดสอบแคช", src_w, "edge_tts_fallback", 1.8
                )
            with mock.patch.object(am12, "get_gemini_api_keys", return_value=["AIzaFakeKey1234567890"]):
                self.assertIsNone(am12._load_cached_line_audio(cdir, "ch01_s01", 0, "Puck", "ทดสอบแคช"))

    def test_thai_word_boundary_subtitles_never_split_preorder_and_non_truncating_titles(self) -> None:
        sample = "วันนี้ยอดพรีออเดอร์สินค้าทะลุเป้าหมายเกินหนึ่งพันกล่องภายในสามชั่วโมงแรก"

        # Test BOTH with pythainlp AND with regex fallback (tokenize_fn=None)
        for tok_fn in (svs._UNSET, None):
            cues = svs.wrap_thai_subtitle_lines(sample, max_line_width=24.0, max_lines=2, tokenize_fn=tok_fn)
            self.assertTrue(cues)
            for cue in cues:
                lines = cue.split("\n")
                self.assertLessEqual(len(lines), 2, f"Cue exceeded 2 lines: {cue!r}")
                for ln in lines:
                    self.assertFalse(ln.endswith("ยอดพ"), f"Split ยอดพรีออเดอร์ mid-word: {cues!r}")
                    self.assertFalse(ln.startswith("รีออเดอร์"), f"Split ยอดพรีออเดอร์ mid-word: {cues!r}")
            joined = "".join(c.replace("\n", "") for c in cues).replace(" ", "")
            self.assertIn("ยอดพรีออเดอร์", joined)

        # Also verify audio_mixer.build_subtitle_cues enforces <= 2 lines/cue and no mid-word split
        sub_cues = am12.build_subtitle_cues(sample, start_sec=0.0, voice_dur_sec=6.0)
        self.assertTrue(sub_cues)
        for sc in sub_cues:
            self.assertLessEqual(len(sc["display_text"].split("\n")), 2)
            self.assertNotIn("ยอดพ\nรีออเดอร์", sc["display_text"])

        # Non-truncating Thai card title: long chapter title NEVER clipped mid-word via [:24]
        long_title = "บทที่ 2: เปิดโปงยอดพรีออเดอร์ปลอมกลางห้องประชุมใหญ่"
        cap = sr12.derive_dynamic_prop_caption(
            {
                "shot_id": "ch02_s01",
                "template": "prop_badge_side",
                "props": ["unknown_custom_prop"],
                "lines": [{"speaker": "narrator", "text": "เหตุการณ์ตึงเครียดกำลังเริ่มต้นขึ้นแล้ว"}],
            },
            chapter_title=long_title,
        )
        self.assertIn("headline_font_px", cap)
        self.assertGreaterEqual(cap["headline_font_px"], 24)
        self.assertLessEqual(cap["headline_font_px"], 40)
        # Verify wrap_thai_card_title preserves entire title cleanly without ellipsis truncation
        fitted = svs.wrap_thai_card_title("เปิดโปงยอดพรีออเดอร์ปลอมกลางห้องประชุมใหญ่", max_line_width=18.0, max_lines=2)
        self.assertNotIn("…", fitted["text"])
        self.assertLessEqual(len(fitted["lines"]), 2)
        self.assertIn("ยอดพรีออเดอร์", fitted["text"].replace("\n", "").replace(" ", ""))


class TestUpstreamMetadataVisualPresetsAndRepair(unittest.TestCase):
    def test_story_queue_columns_lq_and_backward_compatible_defaults(self) -> None:
        # Row WITH columns L:Q
        full_row = {
            "Episode_ID": "S01_EP03",
            "Series_Name": "S01",
            "Day_No": "3",
            "Title_TH": "เปิดโปงยอดพรีออเดอร์",
            "Target_Minutes": "8",
            "Status": "SCRIPT_READY",
            "Director_Style": "LHOPLAY_CINEMATIC",
            "Voice_Mode": "PER_CHAR_BLOCK",
            "FLUX_Insert_Budget": "6",
            "Camera_Pace_Sec": "3.5",
            "Director_Notes": "เน้น close-up มือและเอกสาร",
            "Repair_Shots": "ch02_s03, ch03_s01",
            "row_index": 5,
        }
        norm = sq12._normalize_queue_entry(
            full_row, "# script", source="sheet", spreadsheet_id="sheet1", sheet_name="Story_Queue"
        )
        self.assertEqual(norm["director_style"].upper(), "LHOPLAY_CINEMATIC")
        self.assertEqual(norm["voice_mode"], "PER_CHAR_BLOCK")
        self.assertEqual(norm["flux_insert_budget"], 6)
        self.assertAlmostEqual(norm["camera_pace_sec"], 3.5)
        self.assertEqual(norm["director_notes"], "เน้น close-up มือและเอกสาร")
        self.assertEqual(norm["repair_shots"], ["ch02_s03", "ch03_s01"])

        # Legacy row WITHOUT columns L:Q -> safe defaults
        legacy_row = {
            "Episode_ID": "S01_EP01",
            "Title_TH": "ตอนเก่า",
            "Status": "SCRIPT_READY",
        }
        norm_legacy = sq12._normalize_queue_entry(
            legacy_row, "# legacy", source="sheet", spreadsheet_id="sheet1", sheet_name="Story_Queue"
        )
        self.assertEqual(norm_legacy["director_style"].lower(), "lhoplay_hybrid")
        self.assertEqual(norm_legacy["voice_mode"], "PER_CHAR_BLOCK")
        self.assertEqual(norm_legacy["flux_insert_budget"], 4)
        self.assertAlmostEqual(norm_legacy["camera_pace_sec"], 4.0)
        self.assertEqual(norm_legacy["repair_shots"], [])

    def test_beat_directive_parsing_and_backward_compatibility(self) -> None:
        md_with_beats = (
            "# เปิดโปงบัญชีมืด\n"
            "- target_minutes: 8\n"
            "- director_style: LHOPLAY_HYBRID\n"
            "- voice_mode: PER_CHAR_BLOCK\n"
            "- flux_insert_budget: 5\n"
            "- camera_pace_sec: 3.5\n\n"
            "## Chapter 1: หลักฐานชิ้นแรก [bgm=drama_tense]\n\n"
            "### SHOT [id=ch01_s01 | template=two_shot_punch | bg=classroom_day | chars=pete:determined@left,may:shock@right | props=exam_score_sheet | sfx=paper_slam]\n"
            "> BEAT [t=0-4s | mode=two_shot_punch | cam=zoom_in | speaker=pete | note=เปิดฉากโต้เถียง]\n"
            "> BEAT [t=4-8s | mode=flux_insert | cam=push_in | prompt=close up of hands placing a stamped paper ledger on a wooden desk, warm lamp light]\n"
            "> BEAT [t=8-12s | mode=motion_stat_card | stat_label=ยอดพรีออเดอร์ | stat_value=1,250 กล่อง]\n"
            "[pete|dialogue|determined] ดูตัวเลขในหน้านี้ให้ชัดสิเมย์\n"
            "[may|dialogue|shock] เดี๋ยวนะ นี่มันยอดพรีออเดอร์ที่หายไปนี่\n"
        )
        bible = sw12.parse_script_markdown(md_with_beats)
        self.assertEqual(bible["director_style"], "LHOPLAY_HYBRID")
        self.assertEqual(bible["voice_mode"], "PER_CHAR_BLOCK")
        self.assertEqual(bible["flux_insert_budget"], 5)
        self.assertAlmostEqual(bible["camera_pace_sec"], 3.5)

        sh = bible["chapters"][0]["shots"][0]
        self.assertEqual(sh["template"], "two_shot_punch")
        beats = sh.get("beat_directives") or []
        self.assertEqual(len(beats), 3)
        self.assertEqual(beats[0]["mode"], "two_shot_punch")
        self.assertAlmostEqual(beats[0]["t_start"], 0.0)
        self.assertAlmostEqual(beats[0]["t_end"], 4.0)
        self.assertEqual(beats[1]["mode"], "flux_insert")
        self.assertIn("wooden desk", beats[1]["flux_prompt"])
        self.assertEqual(beats[2]["mode"], "motion_stat_card")
        self.assertEqual(beats[2]["stat_label"], "ยอดพรีออเดอร์")

        # Round-trip markdown serialization preserves metadata & > BEAT directives
        md_rt = sw12.story_bible_to_markdown(bible)
        self.assertIn("- director_style:", md_rt)
        self.assertIn("> BEAT [", md_rt)
        bible_rt = sw12.parse_script_markdown(md_rt)
        self.assertEqual(len(bible_rt["chapters"][0]["shots"][0].get("beat_directives") or []), 3)

        # Legacy script WITHOUT > BEAT tags parses with 0 errors
        legacy_md = (
            "# บทเก่าไม่มีบีต\n"
            "## Chapter 1: เริ่มเรื่อง [bgm=warm_nostalgic]\n"
            "### SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=classroom_day | chars=pete:neutral@left,may:happy@right | props= | sfx=none]\n"
            "[narrator|narration|neutral] เช้าวันจันทร์ในห้องเรียนเดิม\n"
        )
        legacy_bible = sw12.parse_script_markdown(legacy_md)
        self.assertEqual(len(legacy_bible["chapters"][0]["shots"]), 1)
        self.assertEqual(legacy_bible["chapters"][0]["shots"][0].get("beat_directives") or [], [])

    def test_lhoplay_presets_safe_zone_template_anti_ppt_and_flux_fallback(self) -> None:
        # 1) Verify template.html kills right-edge clipping, adds 10%-90% safe zone & all 8 LHOPLAY presets
        tpl_html = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("right: 24px", tpl_html, "Old right-edge-clipping prop_closeup positioning must be removed")
        self.assertIn("clampCharSafeZoneLeft", tpl_html)
        self.assertIn("autoFitThaiTitle", tpl_html)
        self.assertIn("flux-insert-layer", tpl_html)
        self.assertIn("prop-badge-side", tpl_html)
        self.assertIn("motion-stat-card", tpl_html)
        self.assertIn("silhouette-backlight", tpl_html)
        for preset_name in LHOPLAY_SHOT_PRESETS:
            self.assertIn(preset_name, tpl_html, f"Preset {preset_name!r} missing from template.html")
            self.assertIn(preset_name, ALL_SHOT_TEMPLATES)
        self.assertEqual(len(SHOT_TEMPLATES), 7)

        # 2) Anti-PPT visual beats break a 12s shot into 3-5s beats
        long_shot = {
            "shot_id": "ch01_s01",
            "template": "two_shot_dialogue",
            "start_sec": 0.0,
            "end_sec": 12.0,
            "duration_sec": 12.0,
            "characters": [{"id": "pete", "slot": "left"}, {"id": "may", "slot": "right"}],
            "props": ["exam_score_sheet"],
        }
        beats = vd12.build_anti_ppt_visual_beats(long_shot, camera_pace_sec=4.0)
        self.assertGreaterEqual(len(beats), 3)
        for b in beats:
            dur_b = float(b["end_sec"]) - float(b["start_sec"])
            self.assertGreaterEqual(dur_b, 2.0)
            self.assertLessEqual(dur_b, 5.5)

        # 3) Safe FLUX B-roll prompt: 100% English, strips character names, positive blank-surface phrasing (no pink-elephant negative triggers)
        safe_p = vd12.build_safe_flux_broll_prompt("pete and may holding a glowing receipt on wooden desk ข้อความไทย")
        self.assertNotIn("pete", safe_p.lower())
        self.assertNotIn("may", safe_p.lower())
        self.assertNotRegex(safe_p, r"[\u0E00-\u0E7F]")
        self.assertNotIn("no text", safe_p.lower())
        self.assertNotIn("no letters", safe_p.lower())
        self.assertNotIn("no chinese signs", safe_p.lower())
        self.assertIn("unbranded blank-surface", safe_p.lower())

        # 4) hydrate_flux_insert_broll gracefully falls back to prop_badge_side on CF FLUX failure (USE_PAID_IMAGE=false)
        plan = {
            "version": "2.0",
            "source": "offline_heuristic",
            "director_meta": {"flux_insert_budget": 2, "camera_pace_sec": 4.0},
            "shots": {
                "ch01_s01": {
                    "visual_preset": "flux_insert",
                    "flux_prompt": "close up of vintage brass alarm clock on wooden desk at dawn",
                    "primary_prop": "alarm_clock",
                }
            },
        }
        bible_stub = {
            "flux_insert_budget": 2,
            "chapters": [{"chapter_id": 1, "shots": [{"shot_id": "ch01_s01", "bg": "bedroom_desk_night"}]}],
        }
        manifest_stub = {"backgrounds": [{"id": "bedroom_desk_night", "path": "backgrounds/bedroom_desk_night.jpg"}]}
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"CF_ACCOUNTS": "", "USE_PAID_IMAGE": "false"}):
            res = vd12.hydrate_flux_insert_broll(
                visual_plan=plan,
                bible=bible_stub,
                manifest=manifest_stub,
                asset_root=Path(td),
                output_dir=Path(td),
            )
            self.assertEqual(res, [])
            self.assertEqual(plan["shots"]["ch01_s01"]["visual_preset"], "wide_pan_ltr")
            self.assertEqual(plan["shots"]["ch01_s01"]["prop_position"], "none")

    def test_shot_level_cache_and_only_shots_selective_repair(self) -> None:
        # 1) Verify compute_shot_frame_ranges partitions [0, total_frames) contiguously
        ch_mock = {
            "chapter_id": 2,
            "duration_sec": 6.0,
            "shots": [
                {"shot_id": "ch02_s01", "start_sec": 0.0, "end_sec": 2.0},
                {"shot_id": "ch02_s02", "start_sec": 2.0, "end_sec": 4.0},
                {"shot_id": "ch02_s03", "start_sec": 4.0, "end_sec": 6.0},
            ],
        }
        ranges = sr12.compute_shot_frame_ranges(ch_mock, fps=15)
        self.assertEqual(len(ranges), 3)
        self.assertEqual(ranges[0], ("ch02_s01", 0, 30))
        self.assertEqual(ranges[1], ("ch02_s02", 30, 60))
        self.assertEqual(ranges[2], ("ch02_s03", 60, 90))

        # 2) Verify render_all_chapters with only_shots=['ch02_s02'] skips untouched Ch 1 & untouched Ch 2 shots
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            asset_root = out_dir / "assets"
            asset_root.mkdir(parents=True, exist_ok=True)
            wav1 = _write_pcm_wav(out_dir / "ch01.wav", np.zeros(48000, dtype=np.float32))
            wav2 = _write_pcm_wav(out_dir / "ch02.wav", np.zeros(48000, dtype=np.float32))

            timelines = [
                {
                    "chapter_id": 1,
                    "title": "บทที่ 1",
                    "duration_sec": 4.0,
                    "audio_wav": str(wav1),
                    "shots": [
                        {"shot_id": "ch01_s01", "template": "two_shot_dialogue", "bg": "classroom_day", "start_sec": 0.0, "end_sec": 2.0, "subtitles": []},
                        {"shot_id": "ch01_s02", "template": "two_shot_dialogue", "bg": "classroom_day", "start_sec": 2.0, "end_sec": 4.0, "subtitles": []},
                    ],
                },
                {
                    "chapter_id": 2,
                    "title": "บทที่ 2",
                    "duration_sec": 4.0,
                    "audio_wav": str(wav2),
                    "shots": [
                        {"shot_id": "ch02_s01", "template": "two_shot_dialogue", "bg": "classroom_day", "start_sec": 0.0, "end_sec": 2.0, "subtitles": []},
                        {"shot_id": "ch02_s02", "template": "two_shot_dialogue", "bg": "classroom_day", "start_sec": 2.0, "end_sec": 4.0, "subtitles": []},
                    ],
                },
            ]

            # Pre-populate cached outputs from an earlier full render
            (out_dir / "chapters").mkdir(parents=True, exist_ok=True)
            (out_dir / "chapters" / "ch01.mp4").write_bytes(b"CACHED_CH01_MP4")
            (out_dir / "ep_test_thumb.jpg").write_bytes(b"CACHED_THUMB")
            shots_cache = out_dir / "_shot_cache" / "shots"
            shots_cache.mkdir(parents=True, exist_ok=True)
            (shots_cache / "ch01_s01.mp4").write_bytes(b"CACHED_SHOT")
            (shots_cache / "ch01_s02.mp4").write_bytes(b"CACHED_SHOT")
            (shots_cache / "ch02_s01.mp4").write_bytes(b"CACHED_SHOT_OLD")
            (shots_cache / "ch02_s02.mp4").write_bytes(b"CACHED_SHOT_OLD")

            rendered_clips: list[str] = []

            def fake_render_clip(page, sf, ef, out_mp4, **kw):
                rendered_clips.append(out_mp4.stem)
                out_mp4.write_bytes(b"NEW_RENDERED_SHOT")
                return out_mp4

            def fake_concat_chunks(chunk_mp4s, audio_wav, out_mp4, work_dir):
                out_mp4.write_bytes(b"MUXED_CHAPTER")
                return out_mp4

            def fake_concat_chapters(chapter_mp4s, final_mp4, work_dir):
                final_mp4.write_bytes(b"FINAL_MP4")
                return final_mp4

            class _FakePage:
                def goto(self, *a, **kw):
                    pass

                def evaluate(self, *a, **kw):
                    return []

            class _FakeContext:
                def new_page(self):
                    return _FakePage()

            class _FakeBrowser:
                def new_context(self, **kw):
                    return _FakeContext()

                def close(self):
                    pass

            class _FakePW:
                def __enter__(self):
                    self.chromium = mock.Mock(launch=mock.Mock(return_value=_FakeBrowser()))
                    return self

                def __exit__(self, *a):
                    pass

            manifest_min = {"backgrounds": [], "characters": [], "props": []}
            with (
                mock.patch.object(sr12, "sync_playwright", return_value=_FakePW()),
                mock.patch.object(sr12, "_preload_urls_on_page", return_value=[]),
                mock.patch.object(sr12, "_render_shot_clip_on_page", side_effect=fake_render_clip),
                mock.patch.object(sr12, "_concat_video_chunks_with_audio", side_effect=fake_concat_chunks),
                mock.patch.object(sr12, "concat_chapters_lossless", side_effect=fake_concat_chapters),
            ):
                res = sr12.render_all_chapters(
                    chapter_timelines=timelines,
                    manifest=manifest_min,
                    asset_root=asset_root,
                    output_dir=out_dir,
                    slug="ep_test",
                    title="ตอนทดสอบซ่อมช็อต",
                    fps=15,
                    max_workers=1,
                    only_shots=["ch02_s02"],
                )

            self.assertEqual(rendered_clips, ["ch02_s02"], "ONLY ch02_s02 should be re-rendered!")
            self.assertEqual(res["shots_rendered"], ["ch02_s02"])
            self.assertEqual(sorted(res["shots_reused"]), ["ch01_s01", "ch01_s02", "ch02_s01"])
            self.assertTrue((out_dir / "_shot_cache" / "resolved_manifest.json").is_file())
            self.assertEqual((shots_cache / "ch02_s01.mp4").read_bytes(), b"CACHED_SHOT_OLD")
            self.assertEqual((shots_cache / "ch02_s02.mp4").read_bytes(), b"NEW_RENDERED_SHOT")

    def test_run_mode12_only_shots_reuses_cached_voices_and_passes_only_shots(self) -> None:
        args = rm12.build_arg_parser().parse_args(["--only-shots", "ch02_s03,ch03_s01", "--mode", "render_from_script"])
        self.assertEqual(args.only_shots, "ch02_s03,ch03_s01")

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            script_p = out_dir / "script.md"
            script_p.write_text(
                "# ตอนทดสอบซ่อมเสียงไม่เจนซ้ำ\n"
                "## Chapter 1: บทแรก [bgm=warm_nostalgic]\n"
                "### SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=classroom_day | chars=pete:neutral@left | props= | sfx=none]\n"
                "[pete|dialogue|neutral] ทดสอบซ่อมช็อตแบบไม่เจนเสียงซ้ำ\n",
                encoding="utf-8",
            )
            cached_wav = _write_pcm_wav(out_dir / "_audio_work" / "ch01.wav", np.zeros(48000, dtype=np.float32))
            cached_tl = [
                {
                    "chapter_id": 1,
                    "title": "บทแรก",
                    "duration_sec": 1.0,
                    "audio_wav": str(cached_wav),
                    "tts_engines": ["gemini_tts:test"],
                    "sfx_events": [],
                    "shots": [
                        {
                            "shot_id": "ch01_s01",
                            "template": "two_shot_dialogue",
                            "bg": "classroom_day",
                            "start_sec": 0.0,
                            "end_sec": 1.0,
                            "subtitles": [],
                        }
                    ],
                }
            ]
            (out_dir / "chapter_timelines.json").write_text(json.dumps(cached_tl, ensure_ascii=False), encoding="utf-8")

            with (
                mock.patch.object(rm12, "_ensure_missing_backgrounds", return_value=[]),
                mock.patch.object(rm12, "_ensure_missing_props", return_value=[]),
                mock.patch.object(rm12, "_ensure_missing_cast_sprites", return_value=[]),
                mock.patch.object(rm12, "mix_chapter_audio") as m_mix,
                mock.patch.object(
                    rm12,
                    "render_all_chapters",
                    return_value={"final_mp4": str(out_dir / "out.mp4"), "duration_sec": 1.0, "shots_rendered": ["ch01_s01"]},
                ) as m_ren,
            ):
                summary = rm12.run_pipeline(
                    mode="render_from_script",
                    script_path=str(script_p),
                    output_dir=str(out_dir),
                    deliver=False,
                    only_shots="ch01_s01",
                )
            m_mix.assert_not_called()
            self.assertEqual(summary["reused_audio_chapters"], [1])
            self.assertEqual(summary["only_shots"], ["ch01_s01"])
            self.assertEqual(m_ren.call_args.kwargs.get("only_shots"), ["ch01_s01"])

    def test_render_from_script_falls_back_to_queue_when_local_script_missing(self) -> None:
        sample_md = (
            "# ทดสอบดึงบทจากคิว\n"
            "## Chapter 1: เปิดฉาก [bgm=warm_nostalgic]\n"
            "### SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=classroom_day | chars=pete:neutral@left | props= | sfx=none]\n"
            "[pete|dialogue|neutral] ทดสอบการเรนเดอร์จากบทในคิวเมื่อไม่มีไฟล์ในเครื่อง\n"
        )
        fake_queue_entry = {
            "ep_id": "S02_DAY01",
            "source": "mock_drive",
            "row_index": 2,
            "script_link": "https://example.com/s02",
            "target_minutes": 4,
            "script_md": sample_md,
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "mode12_run"
            with (
                mock.patch.object(rm12, "fetch_next_ready_story", return_value=fake_queue_entry) as m_fetch,
                mock.patch.object(rm12, "_ensure_missing_backgrounds", return_value=[]),
                mock.patch.object(rm12, "_ensure_missing_props", return_value=[]),
                mock.patch.object(rm12, "_ensure_missing_cast_sprites", return_value=[]),
                mock.patch.object(
                    rm12,
                    "mix_chapter_audio",
                    return_value={
                        "chapter_id": 1,
                        "title": "เปิดฉาก",
                        "audio_wav": str(out_dir / "ch01.wav"),
                        "duration_sec": 2.0,
                        "tts_engines": ["gemini_tts"],
                        "shots": [],
                    },
                ),
                mock.patch.object(rm12, "assert_episode_voice_consistency", return_value={"ok": True}),
                mock.patch.object(
                    rm12,
                    "render_all_chapters",
                    return_value={"final_mp4": str(out_dir / "out.mp4"), "duration_sec": 2.0},
                ),
                mock.patch.object(rm12, "mark_story_rendered", return_value=True),
            ):
                summary = rm12.run_pipeline(
                    mode="render_from_script",
                    series_slot="S02",
                    ep_no="1",
                    output_dir=str(out_dir),
                    deliver=False,
                )
            m_fetch.assert_called_once()
            self.assertEqual(summary["queue_entry"]["ep_id"], "S02_DAY01")
            self.assertTrue((out_dir / "script.md").is_file())
            self.assertTrue((out_dir / "story_bible.json").is_file())

    def test_workflow_12_concurrency_5ep_matrix_and_only_shots_contract(self) -> None:
        wf_path = REPO_ROOT / ".github" / "workflows" / "12_cutout_longform_drama.yml"
        raw = wf_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(raw)

        # 1) Exact concurrency contract
        conc = doc["concurrency"]
        self.assertEqual(conc["group"], "mode12-${{ inputs.series_slot }}-${{ inputs.ep_no }}-${{ github.run_id }}")
        self.assertIs(conc["cancel-in-progress"], False)

        # 2) Inputs: only_shots & batch_eps present, use_paid_image locked false
        on_cfg = doc.get("on") or doc.get(True)
        inputs = on_cfg["workflow_dispatch"]["inputs"]
        self.assertIn("only_shots", inputs)
        self.assertEqual(inputs["only_shots"]["type"], "string")
        self.assertIn("batch_eps", inputs)
        self.assertEqual(inputs["batch_eps"]["type"], "string")
        self.assertIs(inputs["use_paid_image"]["default"], False)

        # 3) 5-episode parallel matrix + staggered delay + USE_PAID_IMAGE='false'
        jobs = doc["jobs"]
        self.assertIn("plan_matrix", jobs)
        self.assertIn("timeout-minutes", jobs["plan_matrix"])
        render_job = jobs["cutout_longform_drama"]
        self.assertEqual(render_job["needs"], "plan_matrix")
        self.assertEqual(render_job["strategy"]["max-parallel"], 5)
        self.assertIs(render_job["strategy"]["fail-fast"], False)
        self.assertEqual(str(render_job["env"]["USE_PAID_IMAGE"]).lower(), "false")
        self.assertIn("MATRIX_INDEX * 20", raw)
        self.assertIn("--only-shots", raw)
        self.assertIn("_shot_cache", raw)


if __name__ == "__main__":
    unittest.main()
