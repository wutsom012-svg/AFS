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

        # 2. Verify all 7 1920x1080 backgrounds (including street_day)
        expected_bgs = {
            "classroom_day",
            "bedroom_desk_night",
            "exam_hall",
            "school_corridor_sunset",
            "library_tutor",
            "home_dining",
            "street_day",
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
        self.assertLessEqual(len(inputs), 25, f"Workflow inputs must be <= 25, got {len(inputs)}")
        self.assertIn("only_shots", inputs)
        self.assertIn("batch_eps", inputs)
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
        self.assertEqual(am12.GEMINI_TTS_MODEL, "gemini-3.8-flash-lite-tts")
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

        # Build synthetic 24kHz L16 PCM payload (1.2s male 120Hz sine wave) -> must decode & resample cleanly to 48kHz
        sr_in = 24000
        t_arr = np.linspace(0.0, 1.2, int(sr_in * 1.2), dtype=np.float32)
        pcm_bytes = (np.sin(2.0 * np.pi * 120.0 * t_arr) * 16000.0).astype("<i2").tobytes()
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
            self.assertEqual(eng, "gemini_tts:gemini-3.8-flash-lite-tts")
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
            "computeReactionPop",
            "computeOrganicBreathing",
            "resolveActiveSpeakerState",
            "computeSmoothFocusCamera",
        ):
            self.assertIn(token, tpl, f"Missing living 2.5D cinema feature {token} in template.html")
        # Stiff continuous talking bob must be removed
        self.assertNotIn("localT * 11.2", tpl, "Stiff continuous up-down talkBob should be replaced with organic breathing + 0.18s reaction pop")

    def test_strict_narrator_vs_dialogue_separation(self) -> None:
        from engine.cutout_drama import audio_mixer as am12
        from engine.cutout_drama.story_writer import (
            enforce_narrator_speaker_rule,
            looks_like_narration,
        )

        manifest = load_manifest()

        # Exact requested voice mapping
        self.assertEqual(am12.GEMINI_VOICE_CAST["narrator"]["voice"], "Puck")
        self.assertEqual(am12.GEMINI_VOICE_CAST["pete"]["voice"], "Puck")
        self.assertEqual(am12.GEMINI_VOICE_CAST["may"]["voice"], "Aoede")
        self.assertEqual(am12.GEMINI_VOICE_CAST["ton"]["voice"], "Fenrir")
        self.assertEqual(am12.GEMINI_VOICE_CAST["kru_somchai"]["voice"], "Charon")
        self.assertEqual(am12.GEMINI_VOICE_CAST["mom"]["voice"], "Leda")

        # (a) Narration lines MUST NEVER be assigned to non-narrator voices
        bad_narration_cases = [
            {"speaker": "may", "type": "narration", "text": "เมย์มองโจทย์ที่ผมทำเสร็จในสองนาที", "emotion": "shock"},
            {"speaker": "may", "type": "dialogue", "text": "เมย์มองโจทย์ที่ผมทำเสร็จในสองนาที แล้วถามเสียงหลงว่านายไปซุ่มอ่านมาจากไหน", "emotion": "shock"},
            {"speaker": "ton", "type": "dialogue", "text": "ผมสะดุ้งตื่นกลางห้องเรียน ม.6", "emotion": "shock"},
            {"speaker": "kru_somchai", "type": "narration", "text": "ทั้งห้องเริ่มฮึดตามกันหมด", "emotion": "proud"},
            {"speaker": "mom", "type": "dialogue", "text": "แม่เปิดประตูห้องเบาๆ พร้อมแก้วนมอุ่น", "emotion": "worried"},
        ]
        for bad_line in bad_narration_cases:
            fixed = enforce_narrator_speaker_rule(bad_line)
            self.assertEqual(fixed["speaker"], "narrator", f"Expected narrator for {bad_line}")
            self.assertEqual(fixed["type"], "narration", f"Expected narration type for {bad_line}")
            spk, voice = am12.resolve_line_speaker_and_voice(bad_line["speaker"], line_type="narration")
            self.assertEqual((spk, voice), ("narrator", "Puck"))

        # Validation rejects narration assigned to non-narrator
        invalid_shot = {
            "shot_id": "ch01_bad_narr",
            "template": "two_shot_dialogue",
            "bg": "library_tutor",
            "speaker": "may",
            "characters": [{"id": "pete", "emotion": "neutral", "slot": "left"}, {"id": "may", "emotion": "shock", "slot": "right"}],
            "props": [],
            "bgm": "study_focus",
            "sfx": "none",
            "lines": [
                {"speaker": "may", "type": "narration", "text": "เมย์มองโจทย์ที่ผมทำเสร็จ", "emotion": "shock"},
            ],
            "narration": "เมย์มองโจทย์ที่ผมทำเสร็จ",
        }
        errs = validate_shot(invalid_shot, manifest)
        self.assertTrue(any("narrator" in e for e in errs), f"Expected narrator validation error, got {errs}")

        # Actual spoken dialogue keeps character speaker & voice
        may_dialogue = enforce_narrator_speaker_rule(
            {"speaker": "may", "type": "dialogue", "text": "นายไปซุ่มอ่านมาจากไหน!?", "emotion": "shock"}
        )
        self.assertEqual(may_dialogue["speaker"], "may")
        self.assertEqual(may_dialogue["type"], "dialogue")
        self.assertFalse(looks_like_narration(may_dialogue["text"], "may"))
        self.assertEqual(am12.resolve_line_speaker_and_voice("may", line_type="dialogue"), ("may", "Aoede"))

        # Every generated script (1-min smoke & 25-min full) strictly separates narrator vs dialogue
        for mins in (1, 25):
            bible = generate_story_bible(topic=DEFAULT_TOPIC, target_minutes=mins, use_llm=False)
            dialogue_speakers = set()
            for ch in bible["chapters"]:
                for sh in ch["shots"]:
                    self.assertTrue(sh.get("lines"), f"Shot {sh['shot_id']} missing lines list")
                    for ln in sh["lines"]:
                        if ln["type"] == "narration":
                            self.assertEqual(ln["speaker"], "narrator")
                        else:
                            self.assertNotEqual(ln["speaker"], "narrator")
                            dialogue_speakers.add(ln["speaker"])
            self.assertIn("pete", dialogue_speakers)
            self.assertIn("may", dialogue_speakers)

        # Brisk pacing prompt check (clean 8-12 word style hint, zero bloated Voice lock essay)
        prompt = am12.build_gemini_tts_prompt(
            "เดี๋ยวนะพีท นายไปซุ่มอ่านโจทย์ข้อนี้มาจากไหน",
            speaker="may",
            mood="study_focus",
            emotion="shock",
            line_type="dialogue",
        )
        self.assertIn("brisk", prompt.lower())
        self.assertNotIn("Voice lock:", prompt)
        self.assertLessEqual(len(prompt.split(":\n", 1)[0].split()), 12)
        self.assertNotIn("subtle suspenseful pauses", prompt)
        self.assertNotIn("gentle breathing pauses", prompt)

    def test_multiline_shot_audio_and_active_speaker_timeline(self) -> None:
        import base64
        import numpy as np
        from engine.cutout_drama import audio_mixer as am12
        from engine.cutout_drama.scene_renderer import (
            _collect_chapter_asset_urls,
            prepare_stage_chapter_payload,
        )

        manifest = load_manifest()
        chapter = {
            "chapter_id": 2,
            "title": "บทที่ 2 เดิมพันห้องติวกับตัวท็อป",
            "bgm": "study_focus",
            "shots": [
                {
                    "shot_id": "ch02_s01",
                    "template": "two_shot_dialogue",
                    "bg": "library_tutor",
                    "speaker": "narrator",
                    "characters": [
                        {"id": "pete", "emotion": "smirk", "slot": "left"},
                        {"id": "may", "emotion": "shock", "slot": "right"},
                    ],
                    "props": ["stack_books"],
                    "bgm": "study_focus",
                    "sfx": "pen_write",
                    "lines": [
                        {"speaker": "narrator", "type": "narration", "text": "เมย์จ้องกระดาษทดที่ผมเพิ่งเขียนเสร็จจนตาค้าง", "emotion": "neutral"},
                        {"speaker": "may", "type": "dialogue", "text": "เดี๋ยวนะพีท นายไปซุ่มอ่านมาจากไหน", "emotion": "shock"},
                        {"speaker": "pete", "type": "dialogue", "text": "แค่จับทางข้อสอบได้นิดหน่อย ลองดูบรรทัดที่สามสิ", "emotion": "smirk"},
                        {"speaker": "may", "type": "dialogue", "text": "บ้าไปแล้ว นี่มันวิธีคิดระดับค่ายโอลิมปิกเลยนะ", "emotion": "serious"},
                    ],
                    "narration": "เมย์จ้องกระดาษทดที่ผมเพิ่งเขียนเสร็จจนตาค้าง เดี๋ยวนะพีท นายไปซุ่มอ่านมาจากไหน",
                }
            ],
        }

        sr_in = 24000
        t_arr = np.linspace(0.0, 1.0, sr_in, dtype=np.float32)
        b64_male = base64.b64encode(
            (np.sin(2.0 * np.pi * 120.0 * t_arr) * 16000.0).astype("<i2").tobytes()
        ).decode("ascii")
        b64_female = base64.b64encode(
            (np.sin(2.0 * np.pi * 220.0 * t_arr) * 16000.0).astype("<i2").tobytes()
        ).decode("ascii")

        requested_voices: list[str] = []

        class _FakeResp:
            status_code = 200

            def __init__(self, b64_data: str):
                self._b64_data = b64_data

            def json(self):
                return {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "audio/L16;rate=24000",
                                            "data": self._b64_data,
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                }

        def fake_post(url, json=None, timeout=None):
            voice_name = json["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"]
            requested_voices.append(voice_name)
            return _FakeResp(b64_female if voice_name in ("Aoede", "Leda") else b64_male)

        am12._KEY_COOLDOWN_UNTIL.clear()
        am12._KEY_RR_INDEX = 0
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ, {"GEMINI_API_KEYS": "KEY_TEST_1", "GEMINI_API_KEY": ""}, clear=False
        ), mock.patch.object(am12.requests, "post", side_effect=fake_post):
            tl = am12.mix_chapter_audio(chapter, work_dir=Path(td), allow_offline_fallback=False, voice_mode="PER_LINE")

        self.assertEqual(requested_voices, ["Puck", "Aoede", "Puck", "Aoede"])
        timed_shot = tl["shots"][0]
        self.assertEqual(len(timed_shot["lines"]), 4)
        self.assertEqual(len(timed_shot["speaker_cues"]), 4)

        # Verify natural drama turn-taking gaps (0.15s–0.32s)
        lines = timed_shot["lines"]
        for prev_ln, next_ln in zip(lines, lines[1:]):
            gap = round(next_ln["start_sec"] - prev_ln["end_sec"], 3)
            self.assertGreaterEqual(gap, 0.15, f"Turn gap too short: {gap}s")
            self.assertLessEqual(gap, 0.32, f"Turn gap too long: {gap}s")

        # Verify exact active_speaker + emotion cues & subtitle alignment
        self.assertEqual(
            [(c["active_speaker"], c["type"], c["emotion"]) for c in timed_shot["speaker_cues"]],
            [
                ("narrator", "narration", "neutral"),
                ("may", "dialogue", "shock"),
                ("pete", "dialogue", "smirk"),
                ("may", "dialogue", "serious"),
            ],
        )
        self.assertGreaterEqual(len(timed_shot["subtitles"]), 4)
        self.assertEqual(timed_shot["subtitles"][0]["active_speaker"], "narrator")
        self.assertEqual(timed_shot["subtitles"][-1]["active_speaker"], "may")

        # Verify scene_renderer preloads mid-shot emotion sprite (`sprites/m12/may/serious.png`)
        stage_payload = prepare_stage_chapter_payload(tl)
        urls = _collect_chapter_asset_urls(stage_payload, manifest, "file:///assets")
        self.assertTrue(any(u.endswith("sprites/m12/may/serious.png") for u in urls))
        self.assertTrue(any(u.endswith("sprites/m12/may/shock.png") for u in urls))

    def test_drive_gas_v76_upload_payload_and_delivery(self) -> None:
        import base64
        from engine.cutout_drama.delivery import (
            DRIVE_SUBFOLDER_DEFAULT,
            build_gas_upload_payload,
            deliver_mode12_outputs,
        )

        self.assertEqual(DRIVE_SUBFOLDER_DEFAULT, "12_ละครยาว_25D")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mp4 = tmp / "mode12_demo.mp4"
            thumb = tmp / "mode12_demo_thumb.jpg"
            chapters_txt = tmp / "mode12_demo_chapters.txt"
            script_md = tmp / "script.md"

            mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
            thumb.write_bytes(b"\xff\xd8\xff\xe0" + b"1" * 64)
            chapters_txt.write_text("00:00 บทที่ 1\n00:25 บทที่ 2\n", encoding="utf-8")
            script_md.write_text("# Demo\n", encoding="utf-8")

            # Verify exact GAS V7.6 organizer payloads
            vid_payload = build_gas_upload_payload(mp4, subfolder=DRIVE_SUBFOLDER_DEFAULT, mime_type="video/mp4")
            self.assertEqual(vid_payload["action"], "upload_episode_video")
            self.assertEqual(vid_payload["subfolder"], "12_ละครยาว_25D")
            self.assertEqual(vid_payload["filename"], "mode12_demo.mp4")
            self.assertEqual(base64.b64decode(vid_payload["base64"]), mp4.read_bytes())
            self.assertTrue(vid_payload["replace_existing"])

            thumb_payload = build_gas_upload_payload(thumb, subfolder=DRIVE_SUBFOLDER_DEFAULT, mime_type="image/jpeg")
            self.assertEqual(thumb_payload["action"], "upload_episode_image")
            self.assertEqual(thumb_payload["subfolder"], "12_ละครยาว_25D")
            self.assertEqual(thumb_payload["episode_code"], "")
            self.assertEqual(thumb_payload["mime_type"], "image/jpeg")
            self.assertEqual(thumb_payload["filename"], "mode12_demo_thumb.jpg")

            chap_payload = build_gas_upload_payload(
                chapters_txt, subfolder=DRIVE_SUBFOLDER_DEFAULT, mime_type="text/plain; charset=utf-8"
            )
            self.assertEqual(chap_payload["action"], "upload_episode_image")
            self.assertEqual(chap_payload["subfolder"], "12_ละครยาว_25D")
            self.assertEqual(chap_payload["mime_type"], "text/plain; charset=utf-8")
            self.assertEqual(chap_payload["filename"], "mode12_demo_chapters.txt")

            # Verify deliver_mode12_outputs posts MP4, _thumb.jpg, _chapters.txt, and script.md to DHARMA_GAS_URL
            posted: list[dict] = []

            class _FakeGasResp:
                status_code = 200
                headers = {"content-type": "application/json"}

                def __init__(self, fname: str):
                    self._fname = fname

                def json(self):
                    return {"ok": True, "file_url": f"https://drive.google.com/file/d/{self._fname}/view"}

            def fake_post(url, json=None, timeout=None, **kwargs):
                if "gas.example" in url:
                    posted.append(json)
                    return _FakeGasResp(json["filename"])
                raise AssertionError(f"Unexpected URL {url}")

            summary = {
                "title": "ย้อนเวลา 30 วัน พิชิต TGAT/TPAT & A-Level",
                "mode": "auto_full",
                "duration_sec": 45.0,
                "final_mp4": str(mp4),
                "thumbnail_jpg": str(thumb),
                "chapters_txt": str(chapters_txt),
                "script_md": str(script_md),
            }
            with mock.patch.dict(
                os.environ,
                {
                    "DHARMA_GAS_URL": "https://gas.example/exec",
                    "TELEGRAM_ROUTES_JSON": "",
                    "TG_YOUTUBE_BOT_TOKEN": "",
                    "TELEGRAM_BOT_TOKEN": "",
                },
                clear=False,
            ), mock.patch("requests.post", side_effect=fake_post):
                res = deliver_mode12_outputs(summary, drive_subfolder=DRIVE_SUBFOLDER_DEFAULT)

            self.assertEqual(
                [(p["action"], p["filename"], p["subfolder"]) for p in posted],
                [
                    ("archive_drive_file", "mode12_30_tgat_tpat_a_level.mp4", "12_ละครยาว_25D"),
                    ("upload_episode_video", "mode12_demo.mp4", "12_ละครยาว_25D"),
                    ("upload_episode_image", "mode12_demo_thumb.jpg", "12_ละครยาว_25D"),
                    ("upload_episode_image", "mode12_demo_chapters.txt", "12_ละครยาว_25D"),
                    ("upload_episode_image", "script.md", "12_ละครยาว_25D"),
                ],
            )
            self.assertIn("mode12_demo.mp4", res["drive_links"]["video"])
            self.assertIn("mode12_demo_thumb.jpg", res["drive_links"]["thumbnail"])
            self.assertIn("mode12_demo_chapters.txt", res["drive_links"]["chapters_txt"])


if __name__ == "__main__":
    unittest.main()
