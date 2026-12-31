"""Unit tests for Mode 12 (`12_cutout_longform_drama`)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml
from PIL import Image

from engine.cutout_drama import DEFAULT_MANIFEST_PATH, REPO_ROOT, SHOT_TEMPLATES
from engine.cutout_drama.delivery import resolve_telegram_route
from engine.cutout_drama.scene_renderer import (
    build_youtube_chapters,
    format_youtube_timestamp,
    plan_chapter_concat,
)
from engine.cutout_drama.story_writer import (
    DEFAULT_TOPIC,
    generate_story_bible,
    load_manifest,
    parse_script_markdown,
    split_thai_subtitle_lines,
    story_bible_to_markdown,
    validate_shot,
    validate_story_bible,
)

ASSET_ROOT = DEFAULT_MANIFEST_PATH.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "12_cutout_longform_drama.yml"


class TestCutoutDramaMode12(unittest.TestCase):
    def test_manifest_integrity_and_asset_budgets(self) -> None:
        self.assertTrue(DEFAULT_MANIFEST_PATH.exists(), "manifest.json must exist")
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)

        self.assertEqual(set(manifest["shot_templates"]), set(SHOT_TEMPLATES))

        # 1. Verify all 5 characters and 22 emotions
        expected_chars = {
            "pete": {"neutral", "determined", "shock", "smirk", "tired", "happy", "back"},
            "may": {"neutral", "happy", "shock", "serious", "smirk"},
            "ton": {"neutral", "laugh", "shock", "tired"},
            "kru_somchai": {"neutral", "stern", "proud"},
            "mom": {"neutral", "worried", "happy"},
        }
        actual_chars = {c["id"]: c for c in manifest["characters"]}
        self.assertEqual(set(actual_chars.keys()), set(expected_chars.keys()))

        total_sprites = 0
        for cid, emos in expected_chars.items():
            c_obj = actual_chars[cid]
            self.assertEqual(set(c_obj["emotions"].keys()), emos)
            for emo, info in c_obj["emotions"].items():
                p = ASSET_ROOT / info["path"]
                self.assertTrue(p.exists(), f"Missing character sprite {p}")
                self.assertLessEqual(
                    p.stat().st_size,
                    250 * 1024,
                    f"{p.name} exceeds 250 KB ({p.stat().st_size} bytes)",
                )
                with Image.open(p) as im:
                    self.assertIn(im.mode, ("RGBA", "P"), f"{p} must support transparency")
                    rgba = im.convert("RGBA")
                    self.assertEqual(
                        rgba.getpixel((0, 0))[3],
                        0,
                        f"{p} top-left corner should be transparent",
                    )
                total_sprites += 1
        self.assertEqual(total_sprites, 22)

        # 2. Verify all 6 1920x1080 backgrounds
        expected_bgs = {
            "classroom_day",
            "bedroom_desk_night",
            "exam_hall",
            "school_corridor_sunset",
            "library_tutor",
            "home_dining",
        }
        actual_bgs = {b["id"]: b for b in manifest["backgrounds"]}
        self.assertEqual(set(actual_bgs.keys()), expected_bgs)
        for bg_id, b_obj in actual_bgs.items():
            p = ASSET_ROOT / b_obj["path"]
            self.assertTrue(p.exists(), f"Missing background {p}")
            with Image.open(p) as im:
                self.assertEqual(
                    im.size,
                    (1920, 1080),
                    f"Background {bg_id} must be 1920x1080, got {im.size}",
                )

        # 3. Verify all 8 transparent graphic props
        expected_props = {
            "countdown_calendar",
            "exam_score_sheet",
            "hanging_id_tag",
            "coffee_cup",
            "stack_books",
            "alarm_clock",
            "smartphone_tcas",
            "pencil_highlighter",
        }
        actual_props = {pr["id"]: pr for pr in manifest["props"]}
        self.assertEqual(set(actual_props.keys()), expected_props)
        for prop_id, pr_obj in actual_props.items():
            p = ASSET_ROOT / pr_obj["path"]
            self.assertTrue(p.exists(), f"Missing prop {p}")
            self.assertLessEqual(p.stat().st_size, 250 * 1024, f"{p.name} exceeds 250 KB")
            with Image.open(p) as im:
                rgba = im.convert("RGBA")
                self.assertEqual(
                    rgba.getpixel((0, 0))[3],
                    0,
                    f"Prop {prop_id} must have transparent background",
                )

    def test_shot_template_json_validation(self) -> None:
        manifest = load_manifest()

        good_shot = {
            "shot_id": "ch01_s01",
            "template": "spotlight_monologue",
            "bg": "classroom_day",
            "speaker": "pete",
            "characters": [{"id": "pete", "emotion": "determined", "slot": "center"}],
            "props": ["countdown_calendar"],
            "bgm": "tense_clock",
            "sfx": "heartbeat",
            "narration": "ผมพร้อมแล้วสำหรับสามสิบวันต่อจากนี้",
        }
        self.assertEqual(validate_shot(good_shot, manifest), [])

        bad_shot = {
            "shot_id": "ch01_bad",
            "template": "nonexistent_template",
            "bg": "mars_surface",
            "speaker": "pete",
            "characters": [{"id": "pete", "emotion": "angry_laser", "slot": "center"}],
            "props": ["lightsaber"],
            "bgm": "dubstep",
            "sfx": "explosion",
            "narration": "",
        }
        errs = validate_shot(bad_shot, manifest)
        self.assertGreaterEqual(len(errs), 6)

    def test_story_writer_and_markdown_roundtrip(self) -> None:
        manifest = load_manifest()

        # Compact 1-minute smoke story covers ALL 7 templates
        smoke_bible = generate_story_bible(topic=DEFAULT_TOPIC, target_minutes=1, use_llm=False)
        self.assertEqual(validate_story_bible(smoke_bible, manifest), [])
        used_templates = {sh["template"] for ch in smoke_bible["chapters"] for sh in ch["shots"]}
        self.assertEqual(used_templates, set(SHOT_TEMPLATES))

        # Round-trip script.md export -> parse
        md_text = story_bible_to_markdown(smoke_bible)
        parsed = parse_script_markdown(md_text, manifest=manifest)
        self.assertEqual(validate_story_bible(parsed, manifest), [])
        self.assertEqual(parsed["total_chapters"], smoke_bible["total_chapters"])
        self.assertEqual(parsed["total_shots"], smoke_bible["total_shots"])
        self.assertEqual(parsed["chapters"][0]["shots"][1]["hanging_tag"]["badge"], "DAY 30")
        self.assertEqual(len(parsed["chapters"][0]["shots"][3]["slam_papers"]), 3)

        # Longform 25-minute story hits target 8,000-13,500 Thai char range
        long_bible = generate_story_bible(topic=DEFAULT_TOPIC, target_minutes=25, use_llm=False)
        self.assertEqual(validate_story_bible(long_bible, manifest), [])
        self.assertGreaterEqual(long_bible["total_thai_chars"], 8000)
        self.assertLessEqual(long_bible["total_thai_chars"], 13500)

    def test_thai_subtitle_splitter_respects_line_limit(self) -> None:
        text = "ผมสะดุ้งตื่นกลางห้องเรียน ม.6 แสงแดดบ่ายส่องผ่านหน้าต่างเหมือนวันเก่าเป๊ะเลยครับ"
        lines = split_thai_subtitle_lines(text, max_chars=44)
        self.assertGreaterEqual(len(lines), 2)
        self.assertTrue(all(len(ln) <= 50 for ln in lines))

    def test_chapter_concat_planner_and_youtube_timestamps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            ch1 = tmp_path / "ch01.mp4"
            ch2 = tmp_path / "ch02.mp4"
            final_mp4 = tmp_path / "final.mp4"
            concat_txt = tmp_path / "chapters_concat.txt"

            plan = plan_chapter_concat([ch1, ch2], final_mp4, concat_txt)
            self.assertEqual(plan["chapter_count"], 2)
            self.assertIn("file '", plan["concat_list_content"])
            cmd = plan["ffmpeg_cmd"]
            self.assertIn("-f", cmd)
            self.assertIn("concat", cmd)
            self.assertIn("-c", cmd)
            self.assertIn("copy", cmd)

            yt = build_youtube_chapters(
                [
                    {"chapter_id": 1, "title": "บทที่ 1", "duration_sec": 21.4},
                    {"chapter_id": 2, "title": "บทที่ 2", "duration_sec": 65.2},
                    {"chapter_id": 3, "title": "บทที่ 3", "duration_sec": 3550.0},
                ]
            )
            self.assertEqual(yt[0]["timestamp"], "00:00")
            self.assertEqual(yt[1]["timestamp"], "00:21")
            self.assertEqual(yt[2]["timestamp"], "01:27")
            self.assertEqual(format_youtube_timestamp(3665), "1:01:05")

    def test_workflow_yaml_constraints(self) -> None:
        self.assertTrue(WORKFLOW_PATH.exists())
        raw = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertNotIn("HF_TOKEN", raw, "Workflow must contain ZERO HF_TOKEN")
        self.assertIn("12_ละครยาว_25D", raw)
        self.assertIn("TELEGRAM_ROUTES_JSON", raw)

        data = yaml.safe_load(raw)
        # PyYAML parses top-level `on` as boolean True in YAML 1.1
        on_block = data.get("on") or data.get(True)
        inputs = on_block["workflow_dispatch"]["inputs"]
        self.assertLessEqual(len(inputs), 10, f"Workflow inputs must be <= 10, got {len(inputs)}")
        self.assertIs(inputs["use_paid_image"]["default"], False)

        job_env = data["jobs"]["cutout_longform_drama"]["env"]
        self.assertEqual(str(job_env["USE_PAID_IMAGE"]).lower(), "false")

    def test_telegram_topic12_route_resolution(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "TELEGRAM_ROUTES_JSON": json.dumps(
                    {"12": {"bot_token": "tok12", "chat_id": "-1001234", "thread_id": 12}}
                )
            },
            clear=False,
        ):
            token, chat_id, thread_id = resolve_telegram_route("12")
            self.assertEqual((token, chat_id, thread_id), ("tok12", "-1001234", 12))

    def test_lhoplay_thumbnail_headline_and_template_contract(self) -> None:
        from engine.cutout_drama.scene_renderer import TEMPLATE_PATH, derive_thumbnail_headline

        hl, kicker = derive_thumbnail_headline(DEFAULT_TOPIC)
        self.assertEqual(hl, "30 วันก่อนสอบ")
        self.assertTrue(kicker)

        hl2, kicker2 = derive_thumbnail_headline("ความลับห้องสอบ ม.6 ที่ไม่มีใครกล้าบอก")
        self.assertLessEqual(len(hl2), 20)
        self.assertTrue(kicker2)

        tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertIn("เต็มเรื่อง", tpl)
        self.assertIn("hero_secondary", tpl)
        self.assertIn("CutoutThaiHeavy", tpl)

    def test_drama_and_comedy_bgm_library_and_drama_first_fallback(self) -> None:
        from engine.cutout_drama import audio_mixer as am12

        drama_dir = REPO_ROOT / "assets" / "bgm" / "drama"
        comedy_dir = REPO_ROOT / "assets" / "bgm" / "comedy"
        drama_mp3s = sorted(drama_dir.glob("*.mp3"))
        comedy_mp3s = sorted(comedy_dir.glob("*.mp3"))
        self.assertGreaterEqual(len(drama_mp3s), 2, "Expected >=2 tracks in assets/bgm/drama/")
        self.assertGreaterEqual(len(comedy_mp3s), 2, "Expected >=2 tracks in assets/bgm/comedy/")
        for p in drama_mp3s + comedy_mp3s:
            self.assertGreater(p.stat().st_size, 50_000, f"Track too small: {p}")
            self.assertLessEqual(p.stat().st_size, 2 * 1024 * 1024, f"Track not compact: {p}")

        for mood in ("warm_nostalgic", "emotional_piano", "study_focus", "tense_clock"):
            picked = am12.resolve_bgm_path(mood)
            self.assertIsNotNone(picked)
            self.assertEqual(picked.parent.name, "drama", f"Expected drama BGM for {mood}, got {picked}")

        # Verify clean fallback to assets/bgm/dharma/ when drama/ is absent
        with tempfile.TemporaryDirectory() as td:
            fake_root = Path(td)
            dh = fake_root / "assets" / "bgm" / "dharma"
            dh.mkdir(parents=True)
            fallback_track = dh / "bgm_dharma_03_Calm_Sketch_for_Piano.mp3"
            fallback_track.write_bytes(b"ID3" + b"\x00" * 20_000)
            with mock.patch.object(am12, "REPO_ROOT", fake_root):
                picked_fb = am12.resolve_bgm_path("warm_nostalgic")
                self.assertEqual(picked_fb, fallback_track)

    def test_gemini_tts_primary_key_rotation_48khz_and_edge_fallback(self) -> None:
        import base64
        import numpy as np
        from engine.cutout_drama import audio_mixer as am12

        self.assertEqual(am12.SAMPLE_RATE, 48000)
        self.assertEqual(am12.GEMINI_TTS_MODEL, "gemini-2.5-flash-preview-tts")
        # Distinct voices for male lead/friend/teacher vs female lead/mom
        self.assertNotEqual(am12.GEMINI_VOICE_CAST["pete"]["voice"], am12.GEMINI_VOICE_CAST["may"]["voice"])
        self.assertNotEqual(am12.GEMINI_VOICE_CAST["pete"]["voice"], am12.GEMINI_VOICE_CAST["ton"]["voice"])
        self.assertNotEqual(am12.GEMINI_VOICE_CAST["may"]["voice"], am12.GEMINI_VOICE_CAST["mom"]["voice"])

        prompt = am12.build_gemini_tts_prompt(
            "สามสิบวันต่อจากนี้ ผมจะไม่ยอมแพ้อีกแล้ว",
            speaker="pete",
            mood="tense_clock",
            emotion="shock",
            template="spotlight_monologue",
        )
        self.assertIn("Thai", prompt)
        self.assertIn("สามสิบวันต่อจากนี้", prompt)

        # Build synthetic 24kHz L16 PCM payload (1.2s sine wave) -> must decode & resample cleanly to 48kHz
        sr_in = 24000
        t_arr = np.linspace(0.0, 1.2, int(sr_in * 1.2), dtype=np.float32)
        pcm_bytes = (np.sin(2.0 * np.pi * 220.0 * t_arr) * 16000.0).astype("<i2").tobytes()
        b64_pcm = base64.b64encode(pcm_bytes).decode("ascii")

        calls: list[str] = []

        class _FakeResp:
            def __init__(self, code: int, body: dict | None = None):
                self.status_code = code
                self._body = body or {}

            def json(self):
                return self._body

        def fake_post(url, json=None, timeout=None):
            calls.append(url)
            if "KEY_ONE" in url:
                return _FakeResp(429)
            return _FakeResp(
                200,
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "audio/L16;rate=24000",
                                            "data": b64_pcm,
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                },
            )

        am12._KEY_COOLDOWN_UNTIL.clear()
        am12._KEY_RR_INDEX = 0
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ, {"GEMINI_API_KEYS": "KEY_ONE,KEY_TWO", "GEMINI_API_KEY": ""}, clear=False
        ), mock.patch.object(am12.requests, "post", side_effect=fake_post):
            out_wav = Path(td) / "shot01.wav"
            samples, dur, eng = am12.synthesize_shot_voice(
                "ผมพร้อมแล้วสำหรับสามสิบวันต่อจากนี้",
                speaker="pete",
                out_wav=out_wav,
                mood="warm_nostalgic",
                emotion="determined",
            )
            self.assertEqual(eng, "gemini_tts:gemini-2.5-flash-preview-tts")
            self.assertGreater(dur, 0.8)
            self.assertTrue(out_wav.is_file())
            self.assertGreaterEqual(len(calls), 2)
            self.assertIn("KEY_ONE", calls[0])
            self.assertIn("KEY_TWO", calls[1])

    def test_living_25d_cinema_template_features(self) -> None:
        from engine.cutout_drama.scene_renderer import TEMPLATE_PATH

        tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
        for token in (
            "camera-rig",
            "layer-fg-desk",
            "bg-sunbeams",
            "bg-lamp-glow",
            "fg-bokeh",
            "anime-focus-lines",
            "calendar-x-svg",
            "computePuppetWalk",
            "applyForegroundDesk",
            "applyLivingAtmosphereAndMood",
        ):
            self.assertIn(token, tpl, f"Missing living 2.5D cinema feature {token} in template.html")


if __name__ == "__main__":
    unittest.main()
