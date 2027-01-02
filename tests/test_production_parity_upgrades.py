# -*- coding: utf-8 -*-
"""
Comprehensive unit & regression tests for Production Parity, Forensic Fixes,
CC0 Audio Kit + Inline [sfx=...], > CAST: Auto-Cutout, and 100% Fresh Scene Policy.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np
import yaml
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import asset_scene_director as asd  # noqa: E402
import audio_mastering as am  # noqa: E402
import auto_cast_builder as acb  # noqa: E402
import dharma_hyperframes_engine as dhe  # noqa: E402
import dharma_pure_60s_engine as dp60  # noqa: E402
import drive_asset_bank as dab  # noqa: E402
import patch_audio_segment as pas  # noqa: E402
import physics_hydrogen_render as phr  # noqa: E402
import thai_tts_normalizer as ttn  # noqa: E402
import ton_freestyle_talk_engine as m05  # noqa: E402
import visual_bank as vb  # noqa: E402
from engine.cutout_drama import audio_mixer as am12  # noqa: E402
from engine.cutout_drama import scene_renderer as sr12  # noqa: E402
from engine.cutout_drama import story_writer as sw12  # noqa: E402


def _make_white_bg_character_png() -> bytes:
    """Create a synthetic character on a pure #FFFFFF background for auto-cutout testing."""
    im = Image.new("RGB", (320, 420), (255, 255, 255))
    dr = ImageDraw.Draw(im)
    # Dark ink outline + vibrant character body & head centered
    dr.ellipse([(95, 50), (225, 180)], fill=(248, 212, 182), outline=(24, 24, 30), width=6)
    dr.rounded_rectangle([(80, 178), (240, 390)], radius=24, fill=(36, 98, 210), outline=(24, 24, 30), width=6)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _write_tone_wav(path: Path, dur_sec: float = 0.6, freq_hz: float = 440.0, sr: int = 48000) -> Path:
    n = int(sr * dur_sec)
    t = np.arange(n, dtype=np.float64) / sr
    sig = (0.35 * np.sin(2.0 * np.pi * freq_hz * t) * 32767.0).astype(np.int16)
    stereo = np.column_stack([sig, sig]).reshape(-1)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return path


class TestMode12ForensicFixesAndCaching(unittest.TestCase):
    def test_consecutive_may_to_narrator_voice_isolation(self) -> None:
        """Regression test for 0:56-1:01 narrator voice bleed: consecutive may -> narrator MUST bind distinct male voice."""
        v_may = am12.bind_line_voice_state(
            {"speaker": "may", "type": "dialogue", "emotion": "happy", "text": "เฮ้ย พีท รีบไปอ่านหนังสือกันเถอะ"}
        )
        v_narr = am12.bind_line_voice_state(
            {"speaker": "narrator", "type": "narration", "emotion": "happy", "text": "ผมยิ้มตอบเมย์แล้วรีบเก็บสมุดใส่กระเป๋าทันที"}
        )

        self.assertEqual(v_may["expected_gender"], "female")
        self.assertEqual(v_narr["expected_gender"], "male")
        self.assertNotEqual(v_may["voice_id"], v_narr["voice_id"])
        self.assertEqual(v_narr["voice_id"], "Puck")
        self.assertEqual(v_narr["edge_voice"], "th-TH-NiwatNeural")
        self.assertEqual(v_may["edge_voice"], "th-TH-PremwadeeNeural")

        # Also verify mix_chapter_audio dispatches distinct voice bindings on consecutive may -> narrator lines
        dispatched: list[tuple[str, str]] = []

        def fake_synth(text, speaker="narrator", out_wav=None, emotion="neutral", line_type="narration", **_kw):
            bound = am12.bind_line_voice_state({"speaker": speaker, "type": line_type, "emotion": emotion, "text": text})
            dispatched.append((bound["speaker"], bound["voice_id"]))
            if out_wav is not None:
                _write_tone_wav(Path(out_wav), dur_sec=0.4, freq_hz=220.0 if bound["expected_gender"] == "male" else 440.0, sr=am12.SAMPLE_RATE)
            n = int(am12.SAMPLE_RATE * 0.4)
            samples = np.zeros(n, dtype=np.float32)
            return samples, 0.4, "mock_tts"

        chapter = {
            "chapter_id": 1,
            "title": "ทดสอบแยกเสียง",
            "bgm": "warm_nostalgic",
            "shots": [
                {
                    "shot_id": "ch01_s01",
                    "template": "two_shot_dialogue",
                    "bg": "classroom_day",
                    "characters": [
                        {"id": "pete", "emotion": "neutral", "slot": "left"},
                        {"id": "may", "emotion": "happy", "slot": "right"},
                    ],
                    "props": [],
                    "bgm": "warm_nostalgic",
                    "sfx": "none",
                    "lines": [
                        {"speaker": "may", "type": "dialogue", "emotion": "happy", "text": "เฮ้ย พีท รีบไปอ่านหนังสือกันเถอะ"},
                        {"speaker": "narrator", "type": "narration", "emotion": "happy", "text": "ผมยิ้มตอบเมย์แล้วรีบเก็บสมุดใส่กระเป๋าทันที"},
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(am12, "synthesize_shot_voice", side_effect=fake_synth):
                am12.mix_chapter_audio(chapter, work_dir=Path(td), allow_offline_fallback=True)
        self.assertEqual(dispatched, [("may", "Aoede"), ("narrator", "Puck")])

    def test_two_shot_dialogue_framing_and_thumbnail_badge(self) -> None:
        """Verify two_shot_dialogue locks framing='two_shot' (never drops listener) and thumbnail badge respects target_minutes."""
        self.assertEqual(sr12.resolve_thumbnail_badge(1), "EP.1")
        self.assertEqual(sr12.resolve_thumbnail_badge(4), "EP.1")
        self.assertEqual(sr12.resolve_thumbnail_badge(5), "เต็มเรื่อง")
        self.assertEqual(sr12.resolve_thumbnail_badge(25), "เต็มเรื่อง")

        ch_tl = {
            "chapter_id": 1,
            "title": "ทดสอบเฟรมคู่",
            "bgm": "warm_nostalgic",
            "duration_sec": 6.0,
            "shots": [
                {
                    "shot_id": "ch01_s01",
                    "template": "two_shot_dialogue",
                    "bg": "classroom_day",
                    "speaker": "may",
                    "start": 0.0,
                    "end": 6.0,
                    "duration": 6.0,
                    "characters": [
                        {"id": "pete", "emotion": "neutral", "slot": "left"},
                        {"id": "may", "emotion": "smirk", "slot": "right"},
                    ],
                    "props": [],
                    "speaker_cues": [
                        {"speaker": "may", "type": "dialogue", "emotion": "smirk", "start": 0.0, "end": 3.0},
                        {"speaker": "pete", "type": "dialogue", "emotion": "determined", "start": 3.0, "end": 6.0},
                    ],
                    "lines": [
                        {"speaker": "may", "type": "dialogue", "emotion": "smirk", "text": "พร้อมยังพีท", "start": 0.0, "end": 3.0},
                        {"speaker": "pete", "type": "dialogue", "emotion": "determined", "text": "พร้อมลุยเต็มร้อย", "start": 3.0, "end": 6.0},
                    ],
                }
            ],
        }
        payload = sr12.prepare_stage_chapter_payload(ch_tl)
        cues = payload["shots"][0]["speaker_cues"]
        self.assertGreaterEqual(len(cues), 2)
        for c in cues:
            self.assertEqual(c["framing"], "two_shot")

        tpl_html = (ROOT / "engine" / "cutout_drama" / "template.html").read_text(encoding="utf-8")
        self.assertIn("lerp(1.0, 0.72, dimW)", tpl_html)
        self.assertIn("1.03", tpl_html)

    def test_thai_exclamation_normalization_and_line_level_tts_cache(self) -> None:
        self.assertEqual(ttn.normalize_thai_exclamations_for_tts("เห้ยพีท รีบมาดูนี่"), "เฮ้ย พีท รีบมาดูนี่")
        self.assertEqual(am12.normalize_mode12_tts_text("เห้ยพีท"), "เฮ้ย พีท")

        # Line-level TTS cache: changing 1 line only regenerates that single line
        synth_calls: list[str] = []

        def fake_synth(text, speaker="narrator", out_wav=None, **_kw):
            synth_calls.append(text)
            if out_wav is not None:
                _write_tone_wav(Path(out_wav), dur_sec=0.35, sr=am12.SAMPLE_RATE)
            n = int(am12.SAMPLE_RATE * 0.35)
            return np.zeros(n, dtype=np.float32), 0.35, "mock_tts"

        def make_chapter(line2_text: str) -> dict:
            return {
                "chapter_id": 1,
                "title": "ทดสอบแคช",
                "bgm": "warm_nostalgic",
                "shots": [
                    {
                        "shot_id": "ch01_s01",
                        "template": "two_shot_dialogue",
                        "bg": "classroom_day",
                        "characters": [{"id": "pete", "emotion": "neutral", "slot": "left"}],
                        "props": [],
                        "bgm": "warm_nostalgic",
                        "sfx": "none",
                        "lines": [
                            {"speaker": "narrator", "type": "narration", "emotion": "neutral", "text": "ประโยคแรกเหมือนเดิมทุกตัวอักษร"},
                            {"speaker": "pete", "type": "dialogue", "emotion": "happy", "text": line2_text},
                        ],
                    }
                ],
            }

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            with mock.patch.object(am12, "synthesize_shot_voice", side_effect=fake_synth):
                am12.mix_chapter_audio(make_chapter("ประโยคสองเวอร์ชันแรก"), work_dir=work, allow_offline_fallback=True)
                self.assertEqual(len(synth_calls), 2)
                # Edit ONLY line 2 -> line 1 hits cache, only line 2 synthesizes!
                am12.mix_chapter_audio(make_chapter("ประโยคสองที่เพิ่งแก้ใหม่"), work_dir=work, allow_offline_fallback=True)
                self.assertEqual(len(synth_calls), 3)
                self.assertEqual(synth_calls[-1], "ประโยคสองที่เพิ่งแก้ใหม่")


class TestPatchAudioSegmentCLI(unittest.TestCase):
    def test_patch_audio_segment_splices_without_reencoding_video(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg required")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src_mp4 = td_p / "input.mp4"
            out_mp4 = td_p / "patched.mp4"
            # Generate 2.0s synthetic MP4 with audio
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=navy:s=320x240:r=24:d=2.0",
                    "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=2.0",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-ar", "48000", "-ac", "2",
                    str(src_mp4),
                ],
                check=True,
                timeout=30,
            )

            def fake_tts(_text, voice, wav_path, **_kw):
                _write_tone_wav(wav_path, dur_sec=0.5, freq_hz=880.0, sr=48000)
                return {"engine": f"mock:{voice}"}

            res = pas.patch_mp4_audio_segment(
                input_mp4=src_mp4,
                output_mp4=out_mp4,
                start_sec=0.5,
                end_sec=1.1,
                text="เฮ้ย พีท แก้คำนี้แล้วนะ",
                voice="Puck",
                synth_fn=fake_tts,
            )
            self.assertTrue(out_mp4.is_file() and out_mp4.stat().st_size > 2000)
            self.assertFalse(res["video_reencoded"])
            self.assertEqual(res["ffmpeg_video_codec"], "copy")
            self.assertAlmostEqual(res["start_sec"], 0.5, places=2)
            self.assertAlmostEqual(res["end_sec"], 1.1, places=2)


class TestCC0AudioKitAndInlineSFX(unittest.TestCase):
    def test_cc0_bgm_and_rich_sfx_kit_exist_and_mix_with_inline_triggers(self) -> None:
        required_bgm = (
            "dharma_calm.mp3",
            "mystery_history.mp3",
            "tense_clock.mp3",
            "study_focus.mp3",
            "emotional_piano.mp3",
            "warm_nostalgic.mp3",
            "comedy_light.mp3",
            "boss_theme.mp3",
        )
        for fn in required_bgm:
            p = am.resolve_audio_kit_bgm(fn)
            self.assertTrue(p is not None and p.is_file() and p.stat().st_size > 50_000, f"Missing CC0 BGM: {fn}")

        required_sfx = (
            "fanfare_ta_da.wav",
            "record_scratch.wav",
            "dun_dun.wav",
            "sparkle_ding.wav",
            "pop_boing.wav",
            "crickets.wav",
            "whoosh_in.wav",
            "gasp_hit.wav",
            "paper_slam.wav",
            "school_bell.wav",
            "clock_tick.wav",
            "heartbeat.wav",
            "pen_write.wav",
            "tag_slide.wav",
            "temple_bell.wav",
            "page_turn.wav",
            "dramatic_hit.wav",
        )
        for fn in required_sfx:
            p = am.AUDIO_KIT_SFX_DIR / fn
            self.assertTrue(p.is_file() and p.stat().st_size > 8_000, f"Missing SFX stinger: {p}")

        # Verify inline [sfx=fanfare_ta_da] extraction strips tag from text and emits beat ratio
        clean_txt, events = sw12.extract_inline_sfx_from_text("ผมบุ๊ด นักธุรกิจมือหนึ่ง! [sfx=fanfare_ta_da] พร้อมลุยเลย")
        self.assertNotIn("[sfx=", clean_txt)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["sfx"], "fanfare_ta_da")
        self.assertGreater(events[0]["position_ratio"], 0.3)

        # Verify mix_sfx_events_into_wav actually overlays stinger onto voice bed cleanly
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            base_wav = _write_tone_wav(td_p / "base.wav", dur_sec=2.0, freq_hz=200.0, sr=48000)
            n_mixed = am.mix_sfx_events_into_wav(
                base_wav,
                [(0.4, "fanfare_ta_da")],
                sfx_gain_db=-7.5,
            )
            self.assertEqual(n_mixed, 1)
            self.assertTrue(base_wav.is_file() and base_wav.stat().st_size > 50_000)


class TestAutoCastBuilderAndNaming(unittest.TestCase):
    def test_cast_markdown_parser_gender_voice_binding_and_auto_cutout(self) -> None:
        md = (
            "# ละครทดสอบ CAST\n\n"
            "- target_minutes: `1`\n\n"
            '> CAST: {"id": "bud", "name": "บุ๊ด", "gender": "male", "visual_prompt": "cheerful Thai businessman in navy suit", "emotions": ["neutral", "happy"]}\n'
            '> CAST: {"id": "ploy", "name": "พลอย", "gender": "female", "visual_prompt": "smart Thai female architect in white shirt", "emotions": ["neutral", "smirk"]}\n\n'
            "## Chapter 1: เปิดตัว [bgm=comedy_light]\n\n"
            "### SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=classroom_day | speaker=bud | chars=bud:happy@left,ploy:smirk@right | props= | bgm=comedy_light | sfx=none]\n"
            "[bud|dialogue|happy] ผมบุ๊ด นักธุรกิจมือหนึ่ง [sfx=fanfare_ta_da]\n"
            "[ploy|dialogue|smirk] ยินดีที่ได้รู้จักนะบุ๊ด\n"
        )
        cast_specs = acb.parse_cast_directives_from_markdown(md, mode="12")
        self.assertEqual([c["id"] for c in cast_specs], ["bud", "ploy"])

        # Mode 12 parse_script_markdown accepts custom > CAST: characters & strips [sfx=...]
        bible = sw12.parse_script_markdown(md)
        self.assertEqual(len(bible.get("cast") or []), 2)
        first_line = bible["chapters"][0]["shots"][0]["lines"][0]
        self.assertEqual(first_line["speaker"], "bud")
        self.assertNotIn("[sfx=", first_line["text"])
        self.assertEqual(first_line["inline_sfx"][0]["sfx"], "fanfare_ta_da")

        # Gender voice mapping never assigns wrong gender
        v_bud = acb.assign_gender_locked_voice("bud", "male")
        v_ploy = acb.assign_gender_locked_voice("ploy", "female")
        self.assertEqual(v_bud["gender"], "male")
        self.assertIn(v_bud["voice"], acb.MALE_GEMINI_VOICES)
        self.assertEqual(v_ploy["gender"], "female")
        self.assertIn(v_ploy["voice"], acb.FEMALE_GEMINI_VOICES)

        # Clean per-mode cutout filenames
        self.assertEqual(dab.format_mode_cutout_filename("06", "nen", "talk"), "m06_nen_talk.png")
        self.assertEqual(dab.format_mode_cutout_filename("07", "pao", "neutral"), "m07_pao_neutral.png")
        self.assertEqual(dab.format_mode_cutout_filename("12", "bud", "happy"), "m12_bud_happy.png")

        # Auto-cutout produces transparent corners + uploads with m12_<char>_<expr>.png naming
        raw_png = _make_white_bg_character_png()
        with tempfile.TemporaryDirectory() as td:
            res = acb.auto_generate_and_cutout_character(
                cast_specs[0],
                mode="12",
                asset_root=Path(td),
                bank_files=[],
                upload_to_bank=False,
                flux_generator=lambda _p, _w, _h: raw_png,
            )
            self.assertEqual(res["bank_filenames"]["neutral"], "m12_bud_neutral.png")
            self.assertEqual(res["bank_filenames"]["happy"], "m12_bud_happy.png")
            self.assertEqual(res["generated_count"], 2)
            cut_img = Image.open(res["emotions"]["neutral"]).convert("RGBA")
            # Corner pixel MUST be fully transparent (alpha == 0)
            self.assertEqual(cut_img.getpixel((0, 0))[3], 0)
            self.assertEqual(cut_img.getpixel((cut_img.width - 1, 0))[3], 0)


class TestModes06_07_08_10_AndFreshPolicy(unittest.TestCase):
    def test_mode06_png_sprites_no_svg_bean_puppets_and_card_spacing(self) -> None:
        for fn in ("m06_nen_neutral.png", "m06_nen_talk.png", "m06_monk_neutral.png", "m06_monk_talk.png"):
            p = ROOT / "assets" / "sprites" / "m06" / fn
            self.assertTrue(p.is_file() and p.stat().st_size > 10_000, f"Missing Mode 06 PNG: {p}")
            im = Image.open(p).convert("RGBA")
            self.assertEqual(im.getpixel((0, 0))[3], 0, f"Mode 06 sprite corner not transparent: {fn}")

        self.assertTrue((ROOT / "assets" / "backgrounds" / "bg_temple_morning.jpg").is_file())
        src = (SCRIPTS_DIR / "dharma_hyperframes_engine.py").read_text(encoding="utf-8")
        self.assertNotIn("makeWalkCharSvg", src)
        self.assertIn("m06_nen_neutral", src)
        self.assertIn("m06_monk_neutral", src)
        self.assertIn("brightness(0.72)", src)
        self.assertIn("top: 204px !important", src)

    def test_mode07_zero_black_frame_transitions_and_dedicated_cast(self) -> None:
        for fn in ("m07_pao_neutral.png", "m07_pao_talk.png", "m07_khao_neutral.png", "m07_khao_talk.png"):
            p = ROOT / "assets" / "sprites" / "m07" / fn
            self.assertTrue(p.is_file() and p.stat().st_size > 10_000, f"Missing Mode 07 PNG: {p}")
        self.assertIn("m07_pao", asd.SHADIAN_VOICE_CAST)
        self.assertIn("m07_khao", asd.SHADIAN_VOICE_CAST)
        src = (SCRIPTS_DIR / "asset_scene_director.py").read_text(encoding="utf-8")
        self.assertIn("resolveActiveSceneIndex", src)
        self.assertIn("brightness(0.72)", src)
        gas_src = (SCRIPTS_DIR / "gas_dharma_drive_organizer.gs").read_text(encoding="utf-8")
        self.assertIn("collectNonTrashedVisualBankFiles_", gas_src)

    def test_mode08_rotation_locked_without_ramp_rank_drop(self) -> None:
        self.assertEqual(phr.ARCADE_GAME_MODES, ("exp_wall_race", "ring_escape", "growing_ball_duel"))
        self.assertNotIn("ramp_rank_drop", phr.ARCADE_GAME_MODES)
        self.assertNotEqual(phr.resolve_arcade_game_mode("ramp_rank_drop"), "ramp_rank_drop")
        self.assertNotEqual(phr.resolve_arcade_game_mode("random", "MULTIPLY_DROP"), "ramp_rank_drop")

    def test_mode10_sutta_explainer_prompt(self) -> None:
        prompt_txt = (ROOT / "prompts" / "dharma_60s_pure_prompt.md").read_text(encoding="utf-8")
        self.assertIn("วันนี้มาทำความรู้จัก", prompt_txt)
        sutta_prompt = dp60.build_sutta_explainer_prompt("มงคลสูตร — มงคล 38 ประการ")
        self.assertIn("วันนี้มาทำความรู้จัก", sutta_prompt)
        self.assertIn("มงคลสูตร", sutta_prompt)

    def test_full_screen_narrative_modes_enforce_100_percent_fresh_and_safety_locks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            idx_p = Path(td) / "vb.json"
            for m in ("02", "03", "05", "09", "10", "11"):
                self.assertTrue(vb.is_full_screen_narrative_mode(m))
                self.assertFalse(vb.allows_visual_bank_scene_reuse(m))
                vb.save_index(
                    {
                        "version": 1,
                        "items": [
                            {
                                "file_id": f"f_{m}_{k}",
                                "mode": m,
                                "aspect_ratio": "9:16",
                                "scene_tags": ["scene"],
                                "qc_score": 9.5,
                                "last_used_ep": 0,
                                "ken_burns_dir": "zoom_in",
                            }
                            for k in range(5)
                        ],
                    },
                    idx_p,
                )
                plan = vb.plan_episode_shot_sources(8, m, 20, "9:16", ["scene"] * 8, index_path=idx_p)
                self.assertTrue(all(s["source"] == "fresh" and s["bank_item"] is None for s in plan), f"Mode {m} reused bank!")

        for m_stage in ("06", "07", "12"):
            self.assertTrue(vb.allows_visual_bank_scene_reuse(m_stage))
            self.assertFalse(vb.is_full_screen_narrative_mode(m_stage))

        # Mode 05 (>=0.70s tail hold) & Mode 09 (+0.60s tail padding parity)
        self.assertGreaterEqual(m05.FINAL_TAIL_PAD_SEC, 0.70)
        r9_src = (SCRIPTS_DIR / "render_from_sheet.py").read_text(encoding="utf-8")
        self.assertIn("FINAL_TAIL_PAD_SEC = 0.60", r9_src)

        # Strict Zero-Cost & Safety Locks across active workflows
        for wf_path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            raw = wf_path.read_text(encoding="utf-8")
            self.assertNotIn("HF_TOKEN", raw, f"HF_TOKEN found in {wf_path.name}")
            data = yaml.safe_load(raw) or {}
            on_cfg = data.get(True) if True in data else data.get("on", {})
            wd = (on_cfg or {}).get("workflow_dispatch") if isinstance(on_cfg, dict) else {}
            inputs = (wd or {}).get("inputs") or {}
            if "use_paid_image" in inputs:
                self.assertIs(inputs["use_paid_image"].get("default"), False, f"use_paid_image default != false in {wf_path.name}")


if __name__ == "__main__":
    unittest.main()
