# -*- coding: utf-8 -*-
"""Comprehensive unit tests for Mode 09 audit fixes & Mode 12 V15 upgrades:
- AI Visual Director (1 Free-First LLM pass + deterministic offline fallback + 04_props staging
  + anti-hardcoded-calendar guard + character exit + off-screen PiP + camera motion)
- Clean Subtitle vs TTS separation (`display_text` keeps 38/100, TGAT, A-Level; `tts_text` fixes พีท & ติว)
- Parser hardening (`### SHOT [...]` and `SHOT [...]` stripped by Google Docs)
- Render speedup (`ShotAssetCache`, parallel 4-vCPU workers, 15fps, x264 `veryfast`, SRT export)
- TTS RPD fast-fail after 1 full 65s backoff round across 8 free keys
- Mode 09 & Mode 12 workflow Free-Only & custom_topic isolation checks
"""

from __future__ import annotations

import base64
import json
import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for p in (str(ROOT), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import thai_tts_normalizer as ttn  # noqa: E402
from engine.cutout_drama import DEFAULT_MANIFEST_PATH  # noqa: E402
from engine.cutout_drama import audio_mixer as am12  # noqa: E402
from engine.cutout_drama import run_mode12 as rm12  # noqa: E402
from engine.cutout_drama import scene_renderer as sr12  # noqa: E402
from engine.cutout_drama import story_writer as sw12  # noqa: E402
from engine.cutout_drama import visual_director as vd12  # noqa: E402

ASSET_ROOT = DEFAULT_MANIFEST_PATH.parent


def _make_fake_pcm_b64(dur_sec: float = 1.0, sr: int = 24000, freq_hz: float = 135.0) -> str:
    n = int(sr * dur_sec)
    samples = [int(0.45 * 32767.0 * math.sin(2.0 * math.pi * freq_hz * i / sr)) for i in range(n)]
    pcm = struct.pack(f"<{n}h", *samples)
    return base64.b64encode(pcm).decode("ascii")


class TestAuditMode09AndMode12Workflows(unittest.TestCase):
    def test_workflows_yaml_free_only_nvidia_and_zero_broken_bgm(self) -> None:
        wf09_path = ROOT / ".github" / "workflows" / "auto_anime_factory.yml"
        wf12_path = ROOT / ".github" / "workflows" / "12_cutout_longform_drama.yml"
        stale_bgm_prefix = "/".join(("assets", "audio", "bgm")) + "/"
        for wf_path in (wf09_path, wf12_path):
            raw = wf_path.read_text(encoding="utf-8")
            self.assertNotIn(stale_bgm_prefix, raw, f"Broken BGM ref in {wf_path.name}")
            self.assertIn("NVIDIA_API_KEY", raw, f"Missing NVIDIA_API_KEY wiring in {wf_path.name}")
            data = yaml.safe_load(raw)
            self.assertIsInstance(data, dict)
            on_block = data.get("on") or data.get(True)
            inputs = on_block["workflow_dispatch"]["inputs"]
            max_in = 25 if wf_path.name == "12_cutout_longform_drama.yml" else 10
            self.assertLessEqual(len(inputs), max_in)
            self.assertIs(inputs["use_paid_image"]["default"], False)

        wf12_data = yaml.safe_load(wf12_path.read_text(encoding="utf-8"))
        on12 = wf12_data.get("on") or wf12_data.get(True)
        in12 = on12["workflow_dispatch"]["inputs"]
        self.assertIn("send_delivery", in12)
        self.assertIn("custom_topic", in12["mode"]["options"])
        self.assertIn("1", in12["target_minutes"]["options"])
        self.assertEqual(str(wf12_data["jobs"]["cutout_longform_drama"]["env"]["USE_PAID_IMAGE"]).lower(), "false")

    def test_mode12_custom_topic_target_1_never_touches_sheet_queue(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(rm12, "fetch_next_ready_story") as m_fetch,
                mock.patch.object(rm12, "mark_story_rendered") as m_mark,
                mock.patch.object(rm12, "_ensure_missing_backgrounds", return_value=[]),
                mock.patch.object(rm12, "_ensure_missing_props", return_value=[]),
                mock.patch.object(rm12, "_ensure_missing_cast_sprites", return_value=[]),
                mock.patch.object(rm12, "plan_episode_visuals", return_value={"version": "1.0", "source": "offline_heuristic", "shots": {}}),
                mock.patch.object(rm12, "mix_chapter_audio", return_value={
                    "chapter_id": 1, "title": "t", "duration_sec": 3.0, "audio_wav": str(Path(td) / "a.wav"),
                    "tts_engines": ["offline_cadence_fallback"], "sfx_events": [], "shots": [],
                }),
                mock.patch.object(rm12, "render_all_chapters", return_value={
                    "final_mp4": str(Path(td) / "out.mp4"), "duration_sec": 3.0,
                }),
            ):
                summary = rm12.run_pipeline(
                    mode="custom_topic",
                    topic="ทดสอบเรื่องสั้นพรีวิว 1 นาที",
                    target_minutes="1",
                    output_dir=td,
                    deliver=False,
                )
            m_fetch.assert_not_called()
            m_mark.assert_not_called()
            self.assertEqual(summary["mode"], "custom_topic")
            self.assertEqual(summary["target_minutes"], 1)
            self.assertNotIn("queue_entry", summary)

    def test_mode09_strict_flux_prompt_honors_aspect_ratio_and_no_letters(self) -> None:
        import types

        if "tts_pipeline" not in sys.modules:
            fake_tts = types.ModuleType("tts_pipeline")
            fake_tts.generate_scene_audios = lambda *_a, **_kw: []
            sys.modules["tts_pipeline"] = fake_tts
        import render_from_sheet as rfs

        with mock.patch.dict(os.environ, {"ASPECT_RATIO": "16:9"}):
            p16 = rfs._v903_sanitize_flux_prompt("bloody sword fight", strict=True)
            self.assertIn("16:9", p16)
            self.assertIn("no text, no watermark, no letters", p16)

        with mock.patch.dict(os.environ, {"ASPECT_RATIO": "9:16"}):
            p9 = rfs._v903_sanitize_flux_prompt("bloody sword fight", strict=True)
            self.assertIn("9:16", p9)
            self.assertIn("no text, no watermark, no letters", p9)


class TestMode12VisualDirector(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = sw12.load_manifest(DEFAULT_MANIFEST_PATH)

    def _sample_drama_bible(self) -> dict:
        return {
            "mode": "12_cutout_longform_drama",
            "series_id": "series_01_tcas_30days",
            "title": "ทดสอบ AI Visual Director",
            "target_minutes": 1,
            "chapters": [
                {
                    "chapter_id": 1,
                    "title": "บทที่ 1 คืนชี้ชะตา",
                    "bgm": "tense_clock",
                    "shots": [
                        {
                            "shot_id": "ch01_s01",
                            "template": "prop_closeup",
                            "bg": "bedroom_desk_night",
                            "speaker": "narrator",
                            "characters": [{"id": "pete", "emotion": "shock", "slot": "center"}],
                            "props": ["countdown_calendar"],  # wrong default prop on a phone message beat!
                            "bgm": "tense_clock",
                            "sfx": "none",
                            "lines": [
                                {
                                    "speaker": "narrator",
                                    "type": "narration",
                                    "emotion": "shock",
                                    "text": "สี่ทุ่มกว่าหน้าจอมือถือเด้งแจ้งเตือนข้อความ LINE จากเมย์เรื่องประกาศ TCAS",
                                }
                            ],
                        },
                        {
                            "shot_id": "ch01_s02",
                            "template": "prop_closeup",
                            "bg": "classroom_day",
                            "speaker": "narrator",
                            "characters": [{"id": "pete", "emotion": "shock", "slot": "center"}],
                            "props": [],
                            "bgm": "tense_clock",
                            "sfx": "paper_slam",
                            "lines": [
                                {
                                    "speaker": "narrator",
                                    "type": "narration",
                                    "emotion": "shock",
                                    "text": "กระดาษคำตอบข้อสอบจำลองแดงเถือกได้แค่ 38/100 คะแนนเท่านั้น",
                                }
                            ],
                        },
                        {
                            "shot_id": "ch01_s03",
                            "template": "prop_closeup",
                            "bg": "classroom_day",
                            "speaker": "narrator",
                            "characters": [{"id": "pete", "emotion": "determined", "slot": "center"}],
                            "props": ["countdown_calendar"],
                            "bgm": "tense_clock",
                            "sfx": "clock_tick",
                            "lines": [
                                {
                                    "speaker": "narrator",
                                    "type": "narration",
                                    "emotion": "determined",
                                    "text": "ปฏิทินแขวนผนังนับถอยหลังเหลืออีก 30 วันก่อนสอบจริง",
                                }
                            ],
                        },
                        {
                            "shot_id": "ch01_s04",
                            "template": "two_shot_dialogue",
                            "bg": "bedroom_desk_night",
                            "speaker": "pete",
                            "characters": [
                                {"id": "pete", "emotion": "neutral", "slot": "left"},
                                {"id": "ton", "emotion": "neutral", "slot": "right"},
                            ],
                            "props": [],
                            "bgm": "study_focus",
                            "sfx": "none",
                            "lines": [
                                {
                                    "speaker": "narrator",
                                    "type": "narration",
                                    "emotion": "neutral",
                                    "text": "ต้นเก็บกระเป๋าแล้วเดินออกจากห้องไปเงียบๆ ปล่อยให้พีทนั่งคนเดียว",
                                },
                                {
                                    "speaker": "may",
                                    "type": "dialogue",
                                    "emotion": "serious",
                                    "text": "พีท เสียงจากสายโทรเข้ามือถือเมย์ดังขึ้น นายเปิดโจทย์แคลคูลัสหน้าสิบสองดูเดี๋ยวนี้เลย",
                                },
                                {
                                    "speaker": "pete",
                                    "type": "dialogue",
                                    "emotion": "shock",
                                    "text": "ช็อกเลยเมย์ ผมนึกว่าข้อนี้มันออกแค่รอบปีที่แล้วซะอีก",
                                },
                            ],
                        },
                    ],
                }
            ],
        }

    def test_offline_visual_director_stages_props_suppresses_calendar_exits_and_pip(self) -> None:
        bible = self._sample_drama_bible()
        with tempfile.TemporaryDirectory() as td:
            vp_path = Path(td) / "visual_plan.json"
            plan = vd12.plan_episode_visuals(
                bible=bible,
                manifest=self.manifest,
                asset_root=ASSET_ROOT,
                use_llm=False,
                output_path=vp_path,
            )
            self.assertTrue(vp_path.is_file())
            self.assertEqual(plan["source"], "offline_heuristic")

        # 1) Late-night phone message beat stages smartphone_tcas & suppresses hardcoded calendar SVG
        s01 = plan["shots"]["ch01_s01"]
        self.assertEqual(s01["primary_prop"], "smartphone_tcas")
        self.assertTrue(s01["suppress_calendar_svg"])
        self.assertEqual(s01["beats"][0]["prop_id"], "")

        # 2) Exam paper beat stages exam_score_sheet & suppresses calendar SVG
        s02 = plan["shots"]["ch01_s02"]
        self.assertEqual(s02["primary_prop"], "exam_score_sheet")
        self.assertTrue(s02["suppress_calendar_svg"])
        self.assertEqual(s02["beats"][0]["camera_motion"], "micro_shake_shock")

        # 3) Genuine countdown calendar beat allows countdown_calendar & calendar SVG
        s03 = plan["shots"]["ch01_s03"]
        self.assertEqual(s03["primary_prop"], "countdown_calendar")
        self.assertFalse(s03["suppress_calendar_svg"])

        # 4) Character exit + off-screen phone-call PiP + shock micro-shake
        s04 = plan["shots"]["ch01_s04"]
        b0, b1, b2 = s04["beats"]
        # Line 0: ton leaves the room
        self.assertTrue(
            any(ev["id"] == "ton" and ev["action"] == "exit" for ev in b0["character_events"]),
            f"Expected ton exit event in {b0}",
        )
        self.assertIn("ton", b0["exited_chars"])
        self.assertIn("ton", b1["exited_chars"])
        # Line 1: off-screen speaker 'may' gets a phone_call PiP overlay (never invisible!)
        self.assertIsNotNone(b1["pip_speaker"])
        self.assertEqual(b1["pip_speaker"]["id"], "may")
        self.assertEqual(b1["pip_speaker"]["mode"], "phone_call")
        self.assertEqual(b1["prop_id"], "")
        self.assertEqual(b1["camera_motion"], "zoom_in_tension")
        # Line 2: pete shocked -> micro_shake_shock
        self.assertEqual(b2["camera_motion"], "micro_shake_shock")

    def test_llm_visual_director_parses_json_sanitizes_hallucinations_and_falls_back(self) -> None:
        bible = self._sample_drama_bible()
        llm_payload = {
            "shots": {
                "ch01_s01": {
                    "primary_prop": "smartphone_tcas",
                    "suppress_calendar_svg": True,
                    "beats": [
                        {
                            "line_index": 0,
                            "prop_id": "hallucinated_laser_prop",  # must be dropped -> fallback to real smartphone_tcas
                            "prop_position": "closeup",
                            "character_events": [],
                            "pip_speaker": None,
                            "emotion_overrides": {"pete": "laser_eyes"},  # invalid emotion -> sanitized to valid pete emotion
                            "camera_motion": "zoom_in_tension",
                        }
                    ],
                }
            }
        }

        class _FakeResp:
            status_code = 200

            def __init__(self, body):
                self._body = body

            def json(self):
                return self._body

        fake_ok = _FakeResp(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "internal thought ignore me"},
                                {"text": "```json\n" + json.dumps(llm_payload, ensure_ascii=False) + "\n```"},
                            ]
                        }
                    }
                ]
            }
        )
        with (
            mock.patch.dict(os.environ, {"GEMINI_API_KEYS": "FREE_VD_KEY_1"}, clear=False),
            mock.patch.object(vd12.requests, "post", return_value=fake_ok),
        ):
            plan = vd12.plan_episode_visuals(bible, self.manifest, ASSET_ROOT, use_llm=True)
        self.assertTrue(plan["source"].startswith("gemini_llm:"))
        beat0 = plan["shots"]["ch01_s01"]["beats"][0]
        self.assertEqual(plan["shots"]["ch01_s01"]["primary_prop"], "smartphone_tcas")
        self.assertTrue(plan["shots"]["ch01_s01"]["suppress_calendar_svg"])
        self.assertEqual(beat0["prop_id"], "")
        self.assertEqual(beat0["camera_motion"], "zoom_in_tension")
        self.assertIn(beat0["emotion_overrides"]["pete"], self.manifest["characters"][0]["emotions"])

        # Invalid JSON from LLM -> safe deterministic offline fallback
        fake_bad = _FakeResp({"candidates": [{"content": {"parts": [{"text": "not valid json {"}]}}]})
        with (
            mock.patch.dict(os.environ, {"GEMINI_API_KEYS": "FREE_VD_KEY_1"}, clear=False),
            mock.patch.object(vd12.requests, "post", return_value=fake_bad),
        ):
            fb_plan = vd12.plan_episode_visuals(bible, self.manifest, ASSET_ROOT, use_llm=True)
        self.assertEqual(fb_plan["source"], "offline_heuristic")
        self.assertEqual(fb_plan["shots"]["ch01_s01"]["primary_prop"], "smartphone_tcas")

    def test_apply_visual_plan_wires_stage_payload_and_preloads_pip_and_props(self) -> None:
        bible = self._sample_drama_bible()
        plan = vd12.plan_episode_visuals(bible, self.manifest, ASSET_ROOT, use_llm=False)
        ch_tl = {
            "chapter_id": 1,
            "title": "บทที่ 1",
            "duration_sec": 12.0,
            "shots": [
                {
                    **sh,
                    "start_sec": idx * 3.0,
                    "end_sec": (idx + 1) * 3.0,
                    "speaker_cues": [
                        {
                            "line_index": li,
                            "active_speaker": ln["speaker"],
                            "speaker": ln["speaker"],
                            "type": ln["type"],
                            "emotion": ln["emotion"],
                            "start_sec": idx * 3.0 + li * 0.9,
                            "end_sec": idx * 3.0 + (li + 1) * 0.9,
                        }
                        for li, ln in enumerate(sh["lines"])
                    ],
                }
                for idx, sh in enumerate(bible["chapters"][0]["shots"])
            ],
        }
        stage = sr12.prepare_stage_chapter_payload(ch_tl, visual_plan=plan)
        s04 = stage["shots"][3]
        self.assertIn("ton", s04["speaker_cues"][0]["exited_chars"])
        self.assertEqual(s04["speaker_cues"][1]["pip_speaker"]["id"], "may")
        urls = sr12._collect_chapter_asset_urls(stage, self.manifest, "file:///assets")
        self.assertTrue(any("smartphone_tcas.png" in u for u in urls))
        self.assertTrue(any("may/serious.png" in u for u in urls))


class TestSubtitleTtsSeparationAndPronunciation(unittest.TestCase):
    def test_display_text_keeps_digits_acronyms_while_tts_text_normalizes_pete_tiw_and_scores(self) -> None:
        raw = "พีทไปติวเข้มสอบ TGAT กับ A-Level หลังได้คะแนน 38/100 เมื่อคืน!"
        display_text, tts_text = ttn.split_display_and_tts_text(raw, mode="MODE12")

        # On-screen display_text MUST preserve digits, acronyms, and original Thai words
        self.assertIn("38/100", display_text)
        self.assertIn("TGAT", display_text)
        self.assertIn("A-Level", display_text)
        self.assertIn("พีท", display_text)
        self.assertIn("ติว", display_text)
        self.assertNotIn("สามสิบแปด", display_text)
        self.assertNotIn("ทีแกต", display_text)
        self.assertNotIn("เอเลเวล", display_text)

        # Spoken tts_text MUST normalize scores, acronyms, พีท -> พีต, ติว -> ติ้ว
        self.assertIn("สามสิบแปดเต็มร้อย", tts_text)
        self.assertIn("ทีแกต", tts_text)
        self.assertIn("เอเลเวล", tts_text)
        self.assertIn("พีต", tts_text)
        self.assertIn("ติ้ว", tts_text)
        self.assertNotIn("38/100", tts_text)
        self.assertNotIn("TGAT", tts_text)
        self.assertNotIn("A-Level", tts_text)

        # ติวเตอร์ must stay protected as ติว เตอร์ (never ติ้วเตอร์)
        _, tts_tutor = ttn.split_display_and_tts_text("พี่ณัฐเป็นติวเตอร์คณิตที่เก่งที่สุด", mode="MODE12")
        self.assertIn("ติว เตอร์", tts_tutor)
        self.assertNotIn("ติ้วเตอร์", tts_tutor)

    def test_subtitle_cues_and_srt_never_render_phonetic_tts_and_weight_by_spoken_length(self) -> None:
        line_text = "คะแนนสอบจำลองรอบแรกได้แค่ 38/100 วิชา TGAT กับ A-Level จนผมต้องเริ่มติวใหม่ทันที"
        cues = am12.build_subtitle_cues(line_text, start_sec=1.0, voice_dur_sec=6.0, max_chars=44)
        self.assertGreaterEqual(len(cues), 2)
        joined_display = " ".join(c["display_text"] for c in cues)
        self.assertIn("38/100", joined_display)
        self.assertIn("TGAT", joined_display)
        self.assertIn("A-Level", joined_display)
        self.assertNotIn("สามสิบแปด", joined_display)
        self.assertNotIn("ทีแกต", joined_display)
        self.assertNotIn("ติ้ว", joined_display)
        # First cue starts exactly at line start; last cue ends exactly at line start + voice_dur_sec
        self.assertAlmostEqual(cues[0]["start_sec"], 1.0, places=3)
        self.assertAlmostEqual(cues[-1]["end_sec"], 7.0, places=3)
        # Monotonic non-overlapping boundaries
        for prev_c, next_c in zip(cues[:-1], cues[1:]):
            self.assertLessEqual(prev_c["end_sec"], next_c["start_sec"] + 0.001)

        with tempfile.TemporaryDirectory() as td:
            srt_p = Path(td) / "ep.srt"
            sr12.write_episode_srt(
                [{"chapter_id": 1, "duration_sec": 8.0, "shots": [{"subtitles": cues}]}],
                srt_p,
            )
            srt_txt = srt_p.read_text(encoding="utf-8")
            self.assertIn("38/100", srt_txt)
            self.assertIn("TGAT", srt_txt)
            self.assertNotIn("สามสิบแปด", srt_txt)


class TestParserHardening(unittest.TestCase):
    def test_parse_script_markdown_accepts_both_hash_shot_and_bare_shot(self) -> None:
        manifest = sw12.load_manifest(DEFAULT_MANIFEST_PATH)
        md_with_hashes = """# Day 1/30: ทดสอบพาร์เซอร์
- target_minutes: 1
- series_id: `series_01_tcas_30days`

## Chapter 1: เปิดฉาก [bgm=tense_clock]

### SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=classroom_day | speaker=pete | chars=pete:determined@left,may:serious@right | props=exam_score_sheet | bgm=tense_clock | sfx=paper_slam]
[narrator|narration|neutral] ผมเปิดดูผลสอบจำลองได้แค่ 38/100 คะแนนเท่านั้น
[may|dialogue|serious] พีท นายต้องเริ่มติว TGAT กับ A-Level วันนี้เลย
"""
        md_stripped_by_gdocs = (
            md_with_hashes
            .replace("## Chapter 1:", "Chapter 1:")
            .replace("### SHOT [", "SHOT [")
        )
        b_hash = sw12.parse_script_markdown(md_with_hashes, manifest=manifest)
        b_bare = sw12.parse_script_markdown(md_stripped_by_gdocs, manifest=manifest)

        self.assertEqual(b_bare["total_chapters"], b_hash["total_chapters"])
        self.assertEqual(b_bare["total_shots"], b_hash["total_shots"])
        self.assertEqual(b_bare["chapters"][0]["shots"][0]["shot_id"], "ch01_s01")
        self.assertEqual(b_bare["chapters"][0]["shots"][0]["props"], ["exam_score_sheet"])
        self.assertEqual(len(b_bare["chapters"][0]["shots"][0]["lines"]), 2)

        # Validation is NOT weakened: empty script with zero valid shots must still raise ValueError
        with self.assertRaises(ValueError):
            sw12.parse_script_markdown("# Empty\nSHOT [id=bad_only]\n", manifest=manifest)


class TestRenderSpeedupCachingAndTtsRpdFastFail(unittest.TestCase):
    def test_shot_asset_cache_hits_and_oversized_bg_downscale(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            big_bg = td_p / "big_bg.png"
            Image.new("RGB", (3840, 2160), (40, 60, 90)).save(big_bg)
            big_sp = td_p / "big_sp.png"
            Image.new("RGBA", (800, 1600), (180, 90, 60, 255)).save(big_sp)

            cache = sr12.ShotAssetCache(cache_dir=td_p / "_cache")
            im1 = cache.get_resized_bg(big_bg)
            im2 = cache.get_resized_bg(big_bg)
            self.assertEqual(im1.size, (1920, 1080))
            self.assertIs(im1, im2)
            self.assertEqual(cache.misses, 1)
            self.assertEqual(cache.hits, 1)

            sp1 = cache.get_resized_sprite(big_sp, max_height=900)
            sp2 = cache.get_resized_sprite(big_sp, max_height=900)
            self.assertGreaterEqual(sp1.size[0], 450)
            self.assertGreaterEqual(sp1.size[1], 900)
            self.assertIs(sp1, sp2)
            self.assertEqual(cache.hits, 2)

            disk_p1 = cache.ensure_cached_disk_file(big_bg, kind="bg")
            disk_p2 = cache.ensure_cached_disk_file(big_bg, kind="bg")
            self.assertEqual(disk_p1, disk_p2)
            self.assertNotEqual(disk_p1, big_bg.resolve())
            with Image.open(disk_p1) as down:
                self.assertEqual(down.size, (1920, 1080))

    def test_render_workers_frame_ranges_and_15fps_veryfast_defaults(self) -> None:
        self.assertEqual(sr12.FPS, 15)
        self.assertEqual(sr12.DEFAULT_X264_PRESET, "veryfast")
        self.assertEqual(sr12.resolve_render_workers(4, shot_count=20, requested_workers=1), 1)
        self.assertEqual(sr12.resolve_render_workers(1, shot_count=1, requested_workers=4), 1)
        self.assertLessEqual(sr12.resolve_render_workers(8, shot_count=40, requested_workers=8), 4)

        ranges = sr12.split_chapter_frame_ranges(150, 4)
        self.assertEqual(len(ranges), 4)
        self.assertEqual(ranges[0][0], 0)
        self.assertEqual(ranges[-1][1], 150)
        for a, b in zip(ranges[:-1], ranges[1:]):
            self.assertEqual(a[1], b[0])

    def test_tts_rpd_fast_fail_after_one_65s_round_across_8_free_keys(self) -> None:
        am12.reset_tts_rpd_fastfail()
        free_8 = [f"FREE_KEY_{i}" for i in range(1, 9)]
        paid_key = "PAID_KEY_RESCUE"
        pcm_b64 = _make_fake_pcm_b64(dur_sec=0.8)

        calls: list[str] = []
        sleeps: list[float] = []

        class _FakeResp:
            def __init__(self, code: int, body: dict):
                self.status_code = code
                self._body = body
                self.text = json.dumps(body)

            def json(self):
                return self._body

        def _fake_post(url, json=None, timeout=None):
            k = url.split("key=")[-1]
            calls.append(k)
            if k == paid_key:
                return _FakeResp(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {"inlineData": {"mimeType": "audio/L16;rate=24000", "data": pcm_b64}}
                                    ]
                                }
                            }
                        ]
                    },
                )
            return _FakeResp(429, {"error": {"message": "RPD quota exceeded"}})

        try:
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "GEMINI_API_KEYS": ",".join(free_8),
                        "GEMINI_API_KEY": "",
                        "GEMINI_IMAGE_PAID_KEY": paid_key,
                        "ALLOW_PAID_TEXT_TTS_FALLBACK": "true",
                    },
                    clear=False,
                ),
                mock.patch.dict(am12._KEY_COOLDOWN_UNTIL, {}, clear=True),
                mock.patch.dict(am12._KEY_LAST_USED_AT, {}, clear=True),
                mock.patch.object(am12.requests, "post", side_effect=_fake_post),
                mock.patch.object(am12.time, "sleep", side_effect=lambda s: sleeps.append(float(s))),
                mock.patch.object(am12, "_should_pace_gemini_calls", return_value=False),
            ):
                # Call 1: 8 free keys fail round 1 -> 1 full 65s sleep -> 8 free keys fail round 2 -> FAST-FAIL to paid key!
                res1 = am12._synthesize_gemini_tts_shot(
                    "ทดสอบการสลับคีย์เมื่อโควต้ารายวันเต็ม",
                    speaker="narrator",
                    max_rounds=3,
                    backoff_base_sec=8.0,
                )
                self.assertIsNotNone(res1)
                free_calls_1 = [c for c in calls if c in free_8]
                paid_calls_1 = [c for c in calls if c == paid_key]
                # Exactly 2 rounds x 8 keys = 16 free calls (NOT 3 rounds = 24!) and EXACTLY 1 x 65s sleep!
                self.assertEqual(len(free_calls_1), 16)
                self.assertEqual(len(sleeps), 1)
                self.assertGreaterEqual(sleeps[0], 65.0)
                self.assertEqual(len(paid_calls_1), 1)

                # Call 2: RPD circuit breaker skips free pool in 0s (0 extra free calls, 0 extra sleeps!) straight to paid key!
                calls.clear()
                sleeps.clear()
                res2 = am12._synthesize_gemini_tts_shot(
                    "ประโยคถัดไปต้องข้ามไปคีย์สำรองทันที",
                    speaker="narrator",
                    max_rounds=3,
                    backoff_base_sec=8.0,
                )
                self.assertIsNotNone(res2)
                self.assertEqual([c for c in calls if c in free_8], [])
                self.assertEqual(sleeps, [])
                self.assertEqual(calls, [paid_key])
        finally:
            am12.reset_tts_rpd_fastfail()


class TestMode12ParserAndHydrationFixes(unittest.TestCase):
    """Regression tests for Run #23 Mode 12 parser & Drive hydration bugs."""

    def test_plain_text_tag_and_slam_do_not_crash(self) -> None:
        from engine.cutout_drama import story_writer as sw

        manifest = sw.load_manifest()
        md = """# มหาเศรษฐีพันล้าน... ในบัญชีเหลือ 147 บาท
- target_minutes: 8

## Chapter 1: ฝันพันล้าน [bgm=warm_nostalgic]

SHOT [id=ch01_s01 | template=hanging_profile_card | bg=classroom_day | speaker=narrator | chars=pete:neutral@left | props= | bgm=warm_nostalgic | sfx=none]
> TAG: พันล้านในจินตนาการ
> SLAM: เดี๋ยวก่อน! ตัดภาพกลับมา!
[narrator|narration|neutral] เสียงนาฬิกาปลุกดังลั่นห้องเช่า

SHOT [id=ch01_s02 | template=paper_slam_impact | bg=classroom_day | speaker=narrator | chars=pete:shock@center | props= | bgm=warm_nostalgic | sfx=none]
> TAG: {"badge": "DAY 1", "title": "ปอนด์"}
> SLAM: [{"label": "ยอดเงิน", "score": "147 บาท"}]
[narrator|narration|shock] ตัวเลขในบัญชีทำให้ตาค้าง
"""
        bible = sw.parse_script_markdown(md, manifest=manifest)
        s1 = bible["chapters"][0]["shots"][0]
        s2 = bible["chapters"][0]["shots"][1]

        self.assertEqual(s1["hanging_tag"]["title"], "พันล้านในจินตนาการ")
        self.assertEqual(len(s1["slam_papers"]), 1)
        self.assertEqual(s1["slam_papers"][0]["score"], "เดี๋ยวก่อน! ตัดภาพกลับมา!")
        self.assertEqual(s2["hanging_tag"]["badge"], "DAY 1")
        self.assertEqual(s2["hanging_tag"]["title"], "ปอนด์")
        self.assertEqual(s2["slam_papers"][0]["label"], "ยอดเงิน")
        self.assertEqual(s2["slam_papers"][0]["score"], "147 บาท")

    def test_prop_png_and_prefix_variants_resolve_without_skipping(self) -> None:
        from engine.cutout_drama import run_mode12 as rm12
        from engine.cutout_drama import story_writer as sw

        with tempfile.TemporaryDirectory() as td:
            asset_root = Path(td)
            props_dir = asset_root / "04_props"
            props_dir.mkdir(parents=True, exist_ok=True)
            (props_dir / "prop_luxury_necktie.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 512)

            manifest = {
                "backgrounds": [{"id": "classroom_day", "path": "backgrounds/classroom_day.jpg"}],
                "props": [],
                "characters": [{"id": "pete", "name_th": "พีท", "gender": "male", "emotions": {"neutral": {"path": "x.png"}}}],
            }
            prereg = rm12._preregister_drive_props(manifest, asset_root)
            self.assertIn("luxury_necktie", prereg)

            md = """# ทดสอบพร็อพ
## Chapter 1: พร็อพ [bgm=warm_nostalgic]

SHOT [id=ch01_s01 | template=prop_closeup | bg=classroom_day | speaker=narrator | chars=pete:neutral@left | props=prop_luxury_necktie.png | bgm=warm_nostalgic | sfx=none]
[narrator|narration|neutral] เนกไทหรูวางอยู่บนโต๊ะ

SHOT [id=ch01_s02 | template=prop_closeup | bg=classroom_day | speaker=narrator | chars=pete:neutral@left | props=prop_luxury_necktie | bgm=warm_nostalgic | sfx=none]
[narrator|narration|neutral] เนกไทเส้นเดิมอีกครั้ง

SHOT [id=ch01_s03 | template=prop_closeup | bg=classroom_day | speaker=narrator | chars=pete:neutral@left | props=luxury_necktie | bgm=warm_nostalgic | sfx=none]
[narrator|narration|neutral] เนกไทเส้นเดิมครั้งที่สาม
"""
            bible = sw.parse_script_markdown(md, manifest=manifest)
            for sh in bible["chapters"][0]["shots"]:
                self.assertEqual(sh["props"], ["luxury_necktie"])

            # Verify manifest entry points directly to hydrated 04_props/prop_luxury_necktie.png
            prop_entry = next(p for p in manifest["props"] if p["id"] == "luxury_necktie")
            self.assertTrue((asset_root / prop_entry["path"]).is_file())

    def test_drive_backgrounds_preregistration_prevents_classroom_fallback(self) -> None:
        from engine.cutout_drama import run_mode12 as rm12
        from engine.cutout_drama import story_writer as sw

        with tempfile.TemporaryDirectory() as td:
            asset_root = Path(td)
            bg_dir = asset_root / "02_backgrounds"
            bg_dir.mkdir(parents=True, exist_ok=True)
            (bg_dir / "bg_penthouse_spotlight_16x9.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"1" * 2048)

            manifest = {
                "backgrounds": [{"id": "classroom_day", "path": "backgrounds/classroom_day.jpg"}],
                "props": [],
                "characters": [{"id": "pete", "name_th": "พีท", "gender": "male", "emotions": {"neutral": {"path": "x.png"}}}],
            }
            prereg = rm12._preregister_drive_backgrounds(manifest, asset_root)
            self.assertIn("penthouse_spotlight", prereg)

            # All 4 variants must resolve to penthouse_spotlight (NEVER classroom_day)
            for variant in (
                "bg_penthouse_spotlight_16x9.jpg",
                "bg_penthouse_spotlight_16x9",
                "penthouse_spotlight_16x9",
                "bg_penthouse_spotlight",
                "penthouse_spotlight",
            ):
                resolved, was_fb = sw.resolve_background_id(variant, manifest, warn=False)
                self.assertEqual(resolved, "penthouse_spotlight", f"variant={variant}")
                self.assertFalse(was_fb, f"variant={variant} unexpectedly fell back")

            md = """# ทดสอบฉากหลัง
## Chapter 1: เพนต์เฮาส์ [bgm=warm_nostalgic]

SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=bg_penthouse_spotlight_16x9.jpg | speaker=narrator | chars=pete:neutral@left | props= | bgm=warm_nostalgic | sfx=none]
[narrator|narration|neutral] สปอตไลต์ส่องลงกลางเพนต์เฮาส์หรู
"""
            bible = sw.parse_script_markdown(md, manifest=manifest)
            self.assertEqual(bible["chapters"][0]["shots"][0]["bg"], "penthouse_spotlight")
            bg_entry = next(b for b in manifest["backgrounds"] if b["id"] == "penthouse_spotlight")
            self.assertTrue((asset_root / bg_entry["path"]).is_file())

    def test_custom_cast_resolves_hydrated_03_characters_sprites(self) -> None:
        from engine.cutout_drama import run_mode12 as rm12
        from engine.cutout_drama import story_writer as sw

        with tempfile.TemporaryDirectory() as td:
            asset_root = Path(td) / "cutout_drama"
            char_dir = asset_root / "03_characters"
            char_dir.mkdir(parents=True, exist_ok=True)
            custom_chars = [
                ("pond_student", "ปอนด์นักศึกษา", "male", "neutral"),
                ("pond_ceo", "ปอนด์ซีอีโอ", "male", "confident"),
                ("mint", "มิ้นท์", "female", "happy"),
                ("je_nuch", "เจ๊นุช", "female", "angry"),
                ("hia_krit", "เฮียกฤต", "male", "neutral"),
            ]
            # Write valid >1500 byte hydrated PNGs in 03_characters/m12_<char>_<emo>.png
            for cid, _name, _gender, emo in custom_chars:
                for e in {emo, "neutral"}:
                    (char_dir / f"m12_{cid}_{e}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 2048)

            cast_lines = "\n".join(
                f'> CAST: {{"id": "{cid}", "name": "{name}", "gender": "{gender}", "emotions": ["neutral", "{emo}"]}}'
                for cid, name, gender, emo in custom_chars
            )
            md = f"""# ทดสอบตัวละคร S02
{cast_lines}

## Chapter 1: เปิดตัว [bgm=warm_nostalgic]

SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=classroom_day | speaker=pond_student | chars=pond_student:neutral@left,pond_ceo:confident@right | props= | bgm=warm_nostalgic | sfx=none]
[pond_student|dialogue|neutral] ผมจะต้องเป็นมหาเศรษฐีให้ได้
[pond_ceo|dialogue|confident] ลุยเลยไอ้หนุ่ม

SHOT [id=ch01_s02 | template=two_shot_dialogue | bg=classroom_day | speaker=mint | chars=mint:happy@left,je_nuch:angry@right | props= | bgm=warm_nostalgic | sfx=none]
[mint|dialogue|happy] สู้ๆ นะปอนด์
[je_nuch|dialogue|angry] จ่ายค่าเช่ามาเดี๋ยวนี้

SHOT [id=ch01_s03 | template=two_shot_dialogue | bg=classroom_day | speaker=hia_krit | chars=hia_krit:neutral@center | props= | bgm=warm_nostalgic | sfx=none]
[hia_krit|dialogue|neutral] ของดีราคาถูกอยู่ที่นี่
"""
            manifest = {
                "backgrounds": [{"id": "classroom_day", "path": "backgrounds/classroom_day.jpg"}],
                "props": [],
                "characters": [
                    {"id": "ton", "name_th": "ต้น", "gender": "male", "emotions": {"neutral": {"path": "../sprites/m12/ton/neutral.png"}}},
                    {"id": "may", "name_th": "เมย์", "gender": "female", "emotions": {"neutral": {"path": "../sprites/m12/may/neutral.png"}}},
                ],
            }
            bible = sw.parse_script_markdown(md, manifest=manifest)
            rm12._ensure_missing_cast_sprites(bible, manifest, asset_root, upload_to_bank=False)

            chars_by_id = {c["id"]: c for c in manifest["characters"]}
            for cid, _name, _gender, emo in custom_chars:
                self.assertIn(cid, chars_by_id, f"Missing custom char {cid} in manifest")
                rel = chars_by_id[cid]["emotions"][emo]["path"]
                self.assertIn(f"m12_{cid}_{emo}.png", rel)
                self.assertNotIn("ton/neutral.png", rel)
                self.assertNotIn("may/neutral.png", rel)
                self.assertTrue((asset_root / rel).is_file())

    def test_mode12_qc_gate_allows_bgm_fadeout_tail_and_blocks_truncation(self) -> None:
        from scripts import qc_gate as qg

        with tempfile.TemporaryDirectory() as td:
            srt_ok = Path(td) / "ok.srt"
            srt_ok.write_text(
                "1\n00:00:00,300 --> 00:00:03,500\nบรรทัดแรก\n\n"
                "2\n00:02:58,000 --> 00:03:01,994\nบรรทัดสุดท้าย\n",
                encoding="utf-8",
            )
            meta_ok, issues_ok = qg.check_srt_audio_sync(
                srt_ok,
                video_duration=183.0,
                video_path=Path(td) / "fake.mp4",
                mode="12",
            )
            self.assertEqual(issues_ok, [])
            self.assertTrue(meta_ok.get("bgm_tail_mode"))

            # Still blocks genuinely truncated SRT (> 3.5s short)
            srt_short = Path(td) / "short.srt"
            srt_short.write_text(
                "1\n00:00:00,300 --> 00:00:03,500\nบรรทัดแรก\n\n"
                "2\n00:02:50,000 --> 00:02:55,000\nจบเร็วเกินไป\n",
                encoding="utf-8",
            )
            _, issues_short = qg.check_srt_audio_sync(
                srt_short,
                video_duration=183.0,
                mode="12",
            )
            self.assertTrue(any("จบก่อนเนื้อหาหลัก" in x for x in issues_short))


class TestMode12ForensicAuditUpgrades(unittest.TestCase):
    """Regression tests for S02_DAY01 forensic audit fixes & longform drama upgrades."""

    def test_multiline_speaker_blocks_and_table_separator_stripping(self) -> None:
        from engine.cutout_drama import audio_mixer as am12
        from engine.cutout_drama import scene_renderer as sr12
        from engine.cutout_drama import story_writer as sw

        manifest = sw.load_manifest()
        md = """# ข่าวด่วนพันล้าน
> CAST: {"id": "news_anchor", "name": "ผู้ประกาศข่าว", "gender": "female", "emotions": ["neutral"]}
> CAST: {"id": "pond_ceo", "name": "ปอนด์ซีอีโอ", "gender": "male", "emotions": ["smirk"]}

## Chapter 1: เปิดฉากข่าว [bgm=news_broadcast]

|---|---|---|
SHOT [id=ch01_s01 | template=prop_closeup | bg=classroom_day | speaker=news_anchor | chars=pond_ceo:smirk@center | props= | bgm=news_broadcast | sfx=news_intro_chime]
[news_anchor|dialogue|neutral]
ข่าวด่วนธุรกิจวันนี้ นักธุรกิจหนุ่มวัยยี่สิบสองปีปิดดีลพันล้านสำเร็จ
|---|---|---|
[pond_ceo|dialogue|smirk]
นี่แค่จุดเริ่มต้นเท่านั้นครับ
"""
        bible = sw.parse_script_markdown(md, manifest=manifest)
        shot = bible["chapters"][0]["shots"][0]
        self.assertEqual(shot["bgm"], "news_broadcast")
        self.assertEqual(shot["sfx"], "news_intro_chime")
        self.assertEqual(len(shot["lines"]), 2)
        self.assertEqual(shot["lines"][0]["speaker"], "news_anchor")
        self.assertEqual(shot["lines"][0]["type"], "dialogue")
        self.assertIn("ข่าวด่วนธุรกิจวันนี้", shot["lines"][0]["text"])
        self.assertNotIn("[news_anchor", shot["lines"][0]["text"])
        self.assertNotIn("---", shot["narration"])
        self.assertEqual(shot["lines"][1]["speaker"], "pond_ceo")
        self.assertEqual(shot["lines"][1]["emotion"], "smirk")

        # Defense-in-depth in audio_mixer and scene_renderer
        disp, tts = am12.split_mode12_display_and_tts("[news_anchor|dialogue|neutral] |---|---| ข่าวด่วนวันนี้")
        self.assertNotIn("[news_anchor", disp)
        self.assertNotIn("---", disp)
        self.assertNotIn("[news_anchor", tts)
        cap = sr12.derive_dynamic_prop_caption(
            {"props": ["luxury_necktie"], "narration": "[pond_ceo|dialogue|smirk] |---|---| ปิดดีลพันล้านสำเร็จ"}
        )
        self.assertNotIn("[pond_ceo", cap["subline"])
        self.assertNotIn("---", cap["subline"])

    def test_distinct_female_voices_and_voice_only_offscreen_cast(self) -> None:
        from engine.cutout_drama import audio_mixer as am12
        from engine.cutout_drama import run_mode12 as rm12

        # Register female & male S02 cast
        v_news = am12.register_dynamic_cast_voice("news_anchor", "female", name="ผู้ประกาศข่าว")
        v_nuch = am12.register_dynamic_cast_voice("je_nuch", "female", name="เจ๊นุช")
        v_mint = am12.register_dynamic_cast_voice("mint", "female", name="มิ้นท์")
        v_pond = am12.register_dynamic_cast_voice("pond_student", "male", name="ปอนด์")
        v_ceo = am12.register_dynamic_cast_voice("pond_ceo", "male", name="ปอนด์ซีอีโอ")
        v_krit = am12.register_dynamic_cast_voice("hia_krit", "male", name="เฮียกฤต")

        self.assertEqual(v_news["gender"], "female")
        self.assertEqual(v_nuch["gender"], "female")
        self.assertEqual(v_mint["gender"], "female")
        self.assertEqual(len({v_news["voice"], v_nuch["voice"], v_mint["voice"]}), 3)
        self.assertIn(v_news["voice"], ("Kore", "Leda", "Aoede"))
        self.assertEqual(v_pond["gender"], "male")
        self.assertEqual(v_ceo["gender"], "male")
        self.assertEqual(v_krit["gender"], "male")

        # Voice-only off-screen news_anchor (not in any shot's chars=) must NOT trigger sprite generation
        with tempfile.TemporaryDirectory() as td:
            asset_root = Path(td) / "cutout_drama"
            asset_root.mkdir(parents=True, exist_ok=True)
            manifest = {"characters": [], "backgrounds": [], "props": []}
            bible = {
                "cast": [
                    {"id": "news_anchor", "name": "ผู้ประกาศข่าว", "gender": "female", "emotions": ["neutral"]},
                ],
                "chapters": [
                    {
                        "chapter_id": 1,
                        "shots": [
                            {
                                "shot_id": "ch01_s01",
                                "characters": [],
                                "lines": [{"speaker": "news_anchor", "type": "dialogue", "emotion": "neutral", "text": "ข่าวด่วน"}],
                            }
                        ],
                    }
                ],
            }
            resolved = rm12._ensure_missing_cast_sprites(bible, manifest, asset_root, upload_to_bank=False)
            self.assertNotIn("news_anchor", resolved)
            self.assertFalse(any(c.get("id") == "news_anchor" for c in manifest["characters"]))

    def test_strict_exit_guard_blocks_exiting_upcoming_speaker_or_crowds(self) -> None:
        from engine.cutout_drama import visual_director as vd

        manifest = {
            "characters": [
                {"id": "pond_student", "name_th": "ปอนด์", "emotions": {"neutral": {"path": "a.png"}}},
                {"id": "je_nuch", "name_th": "เจ๊นุช", "emotions": {"neutral": {"path": "b.png"}, "angry": {"path": "c.png"}}},
            ],
            "props": [],
            "backgrounds": [{"id": "uni_foodshop_busy", "path": "backgrounds/uni_foodshop_busy.jpg"}],
        }
        bible = {
            "chapters": [
                {
                    "chapter_id": 1,
                    "title": "ร้านข้าว",
                    "shots": [
                        {
                            "shot_id": "ch01_s03",
                            "template": "two_shot_dialogue",
                            "bg": "uni_foodshop_busy",
                            "characters": [
                                {"id": "pond_student", "emotion": "neutral", "slot": "left"},
                                {"id": "je_nuch", "emotion": "neutral", "slot": "right"},
                            ],
                            "props": [],
                            "lines": [
                                {"speaker": "narrator", "type": "narration", "emotion": "neutral", "text": "ลูกค้าเดินออกจากร้านกันหมดเพราะรอนาน"},
                                {"speaker": "je_nuch", "type": "dialogue", "emotion": "angry", "text": "เห็นไหม ปอนด์ ลูกค้าหนีหมดแล้ว"},
                            ],
                        }
                    ],
                }
            ]
        }
        inventory = {
            "props": [],
            "characters": {
                "pond_student": {"name_th": "ปอนด์", "emotions": ["neutral"]},
                "je_nuch": {"name_th": "เจ๊นุช", "emotions": ["neutral", "angry"]},
            },
            "backgrounds": ["uni_foodshop_busy"],
        }
        plan = vd.build_offline_visual_plan(bible, inventory)
        beats = plan["shots"]["ch01_s03"]["beats"]
        # je_nuch MUST NOT be exited on line 0 because she speaks on line 1 (and line 0 only mentions customers leaving)
        self.assertEqual(beats[0]["character_events"], [])
        self.assertEqual(beats[0]["exited_chars"], [])
        # Per-beat camera_preset must be populated
        self.assertIn(beats[0]["camera_preset"], ("wide", "medium", "closeup_speaker", "two_shot", "pan_left", "pan_right", "dramatic_zoom"))

        # Even if LLM tries to exit je_nuch on line 0, _merge_llm_visual_plan MUST block it!
        fake_llm = {
            "shots": {
                "ch01_s03": {
                    "beats": [
                        {
                            "line_index": 0,
                            "character_events": [{"id": "je_nuch", "action": "exit", "direction": "right"}],
                            "camera_preset": "closeup_speaker",
                            "dynamic_bg": "uni_foodshop_busy",
                        }
                    ],
                }
            }
        }
        merged = vd.sanitize_visual_plan(fake_llm, bible, inventory)
        merged_b0 = merged["shots"]["ch01_s03"]["beats"][0]
        self.assertEqual(merged_b0["character_events"], [])
        self.assertEqual(merged_b0["exited_chars"], [])
        self.assertEqual(merged_b0["camera_preset"], "closeup_speaker")
        self.assertEqual(merged_b0["dynamic_bg"], "uni_foodshop_busy")

    def test_bgm_and_news_sfx_resolution(self) -> None:
        from engine.cutout_drama import BGM_MOODS, SFX_CUES
        from engine.cutout_drama import audio_mixer as am12

        for mood in (
            "news_broadcast",
            "grand_documentary",
            "comedy_quirky",
            "tension_light",
            "busy_street",
            "warm_acoustic",
            "negotiation_pulse",
            "upbeat_hustle",
            "cliffhanger_sting",
            "emotional_triumph",
            "corporate_epic",
        ):
            self.assertIn(mood, BGM_MOODS)
            self.assertIn(mood, am12.BGM_MOOD_POOL)

        for cue in (
            "news_intro_chime",
            "camera_shutter",
            "phone_ping",
            "shop_bell",
            "page_flip",
            "pen_sign",
            "cash_register",
            "footsteps",
            "slam_impact",
        ):
            self.assertIn(cue, SFX_CUES)
            wav_p = Path("assets/audio/sfx") / f"{cue}.wav"
            self.assertTrue(wav_p.is_file() and wav_p.stat().st_size > 1000, f"Missing SFX WAV: {wav_p}")
            samples = am12.synthesize_sfx(cue)
            self.assertGreater(len(samples), 1000)

    def test_cf_flux_signature_and_template_non_exam_guards(self) -> None:
        import inspect
        import sys as _sys

        _sc = str(Path(__file__).resolve().parents[1] / "scripts")
        if _sc not in _sys.path:
            _sys.path.insert(0, _sc)
        import shared_media_core as smc

        sig = inspect.signature(smc.generate_cf_flux_only)
        self.assertIn("target_size", sig.parameters)
        self.assertIn("width", sig.parameters)
        self.assertIn("height", sig.parameters)

        # Verify template.html contains non-exam generic-report card, prop_closeup side char, solo-center prop shift, & camera_preset
        tpl_html = (Path(__file__).resolve().parents[1] / "engine" / "cutout_drama" / "template.html").read_text(encoding="utf-8")
        self.assertIn("generic-report", tpl_html)
        self.assertIn("layer-fg-mask", tpl_html)
        self.assertIn("fgMaskMap", tpl_html)
        self.assertIn("#prop-badge-side", tpl_html)
        self.assertIn("display: none !important;", tpl_html)
        self.assertIn("camera_preset", tpl_html)
        self.assertIn("dynamic_bg", tpl_html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
