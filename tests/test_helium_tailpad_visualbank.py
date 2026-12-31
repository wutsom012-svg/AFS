# -*- coding: utf-8 -*-
"""
Unit tests for:
1. Standardized `gemini-4-helium` -> `gemini-2.5-flash` -> `gemini-3.1-flash-lite` primary LLM ordering
   across shared core, Mode 12 story_writer, and active mode scripts (while keeping TTS & Vision QC untouched).
2. Mode 07 `+0.6s` final tail padding (timeline, master audio tail pad, and final plain subtitle cue hold).
3. `AFS_Visual_Bank/02_backgrounds` ingestion via `list_visual_bank_images` -> `drive_asset_bank` -> Mode 07
   without triggering Missing Asset Queue false alarms.
"""
from __future__ import annotations

import inspect
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import asset_scene_director as asd  # noqa: E402
import auto_gen_next_ep as m09  # noqa: E402
import auto_highlight_cutter as ahc  # noqa: E402
import auto_seo_pack as seo  # noqa: E402
import dharma_drive_sync as dds  # noqa: E402
import drive_asset_bank as dab  # noqa: E402
import gemini_client as gc  # noqa: E402
import physics_hydrogen_render as m08  # noqa: E402
import qc_gate as qg  # noqa: E402
import shared_media_core as smc  # noqa: E402
import thai_mv_director as m11  # noqa: E402
from engine.cutout_drama import story_writer as sw12  # noqa: E402

EXPECTED_PRIMARY_CHAIN = ("gemini-4-helium", "gemini-2.5-flash", "gemini-3.1-flash-lite")


def _fake_resp(status: int, payload: dict | None = None) -> mock.MagicMock:
    r = mock.MagicMock()
    r.status_code = status
    r.json.return_value = payload or {}
    r.text = json.dumps(payload or {})
    return r


class TestHeliumPrimaryOrderingAndLocks(unittest.TestCase):
    def test_central_and_mode_constants_use_helium_first_chain(self) -> None:
        self.assertEqual(gc.PRIMARY_TEXT_MODELS, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(gc.DEFAULT_TEXT_MODELS, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(gc.TIER_STORY_SCRIPT, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(gc.TIER_PROMPT_BATCH, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(smc.PRIMARY_TEXT_MODELS, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(sw12.STORY_WRITER_GEMINI_MODELS, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(m11.DIRECTOR_GEMINI_MODELS, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(seo.SEO_GEMINI_MODEL, "gemini-4-helium")
        self.assertEqual(seo.SEO_GEMINI_MODELS, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(ahc.HIGHLIGHT_GEMINI_MODEL, "gemini-4-helium")
        self.assertEqual(ahc.HIGHLIGHT_GEMINI_MODELS, EXPECTED_PRIMARY_CHAIN)
        self.assertEqual(m09._get_time_aware_models("gemini-4-helium", for_judge=True), list(EXPECTED_PRIMARY_CHAIN))
        self.assertEqual(m09._get_time_aware_models("gemini-4-helium", for_judge=False), list(EXPECTED_PRIMARY_CHAIN))

    def test_tts_and_vision_qc_models_untouched(self) -> None:
        sig = inspect.signature(smc.gemini_tts_with_cooldown)
        tts_models = sig.parameters["models"].default
        self.assertEqual(tts_models[0], "gemini-3.8-flash-lite-tts")
        self.assertEqual(qg.VISUAL_QC_MODEL, "gemini-2.5-flash")
        self.assertEqual(
            gc.TIER_VISION_QC,
            ("gemini-4-helium", "gemini-3.8-flash", "gemini-3.1-flash-lite", "gemini-2.5-flash"),
        )

    def test_active_mode_scripts_and_workflows_helium_first_and_secrets_wired(self) -> None:
        # Mode 08 & 09 workflows use gemini-4-helium (not gemini-4-hydrogen)
        for wf_name in ("arcade_asmr_factory.yml", "auto_anime_factory.yml"):
            raw = (ROOT / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
            self.assertIn("GEMINI_MODEL: gemini-4-helium", raw)
            self.assertNotIn("GEMINI_MODEL: gemini-4-hydrogen", raw)

        # Every image-generating workflow has NVIDIA_API_KEY + CF_ACCOUNTS and zero HF_TOKEN
        for wf_name in (
            "tripitaka_series.yml",
            "history_longform.yml",
            "psych_comedy_2d.yml",
            "dharma_friends_2d.yml",
            "shadian_2d_story.yml",
            "auto_anime_factory.yml",
            "dharma_studio.yml",
            "11_thai_mv_shorts.yml",
            "12_cutout_longform_drama.yml",
            "95_line_patch.yml",
            "96_system_health_check.yml",
        ):
            raw = (ROOT / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
            self.assertIn("NVIDIA_API_KEY: ${{ secrets.NVIDIA_API_KEY }}", raw, f"Missing NVIDIA_API_KEY in {wf_name}")
            self.assertIn("CF_ACCOUNTS: ${{ secrets.CF_ACCOUNTS }}", raw, f"Missing CF_ACCOUNTS in {wf_name}")
            self.assertNotIn("HF_TOKEN", raw, f"Forbidden HF_TOKEN in {wf_name}")
            yaml.safe_load(raw)

        # Mode 08 call_hydrogen_json tries gemini-4-helium first
        m08_src = (SCRIPTS_DIR / "physics_hydrogen_render.py").read_text(encoding="utf-8")
        self.assertIn('["gemini-4-helium", "gemini-2.5-flash", "gemini-3.1-flash-lite"]', m08_src)
        # Mode 05, 07, 10 engines use standardized helium-first fallback chain
        for script_name in (
            "ton_freestyle_talk_engine.py",
            "dharma_pure_60s_engine.py",
            "asset_scene_director.py",
        ):
            txt = (SCRIPTS_DIR / script_name).read_text(encoding="utf-8")
            self.assertIn('("gemini-4-helium", "gemini-2.5-flash", "gemini-3.1-flash-lite")', txt, script_name)

    def test_mode12_story_writer_tries_helium_first_and_falls_back_on_404_429_timeout(self) -> None:
        manifest = sw12.load_manifest()
        valid_chapters = {
            "chapters": [
                {
                    "chapter_id": 1,
                    "title": "บททดสอบ",
                    "bgm": "tense_clock",
                    "shots": [
                        {
                            "shot_id": "ch01_s01",
                            "template": "eyelid_wakeup",
                            "bg": "classroom_day",
                            "characters": [{"id": "pete", "emotion": "shock", "slot": "center"}],
                            "props": [],
                            "bgm": "tense_clock",
                            "sfx": "school_bell",
                            "lines": [
                                {"speaker": "narrator", "type": "narration", "text": "เสียงกริ่งดังขึ้นกลางห้องสอบ", "emotion": "shock"},
                                {"speaker": "pete", "type": "dialogue", "text": "เฮ้ย นี่เราย้อนเวลากลับมาเหรอ", "emotion": "shock"},
                            ],
                        }
                    ],
                }
            ]
        }
        ok_body = {"candidates": [{"content": {"parts": [{"text": json.dumps(valid_chapters, ensure_ascii=False)}]}}]}

        called_urls: list[str] = []

        def fake_post(url: str, **_kw):
            called_urls.append(url)
            if "gemini-4-helium" in url:
                return _fake_resp(404, {"error": "not found"})
            if "gemini-2.5-flash" in url:
                return _fake_resp(429, {"error": "quota"})
            if "gemini-3.1-flash-lite" in url:
                return _fake_resp(200, ok_body)
            return _fake_resp(500)

        with (
            mock.patch.dict(os.environ, {"GEMINI_API_KEYS": "AIzaKey1,AIzaKey2"}, clear=False),
            mock.patch("requests.post", side_effect=fake_post),
        ):
            chapters = sw12._try_gemini_generate_chapters("ทดสอบย้อนเวลา", 5, manifest)

        self.assertIsNotNone(chapters)
        self.assertEqual(len(chapters or []), 1)
        # First call MUST be gemini-4-helium, then 404 breaks immediately to gemini-2.5-flash,
        # then 429 on both keys rotates cleanly to gemini-3.1-flash-lite
        self.assertIn("gemini-4-helium", called_urls[0])
        self.assertIn("gemini-2.5-flash", called_urls[1])
        self.assertIn("gemini-3.1-flash-lite", called_urls[-1])


class TestMode07TailPadding(unittest.TestCase):
    def test_final_tail_pad_constant_and_subtitle_cue_hold(self) -> None:
        self.assertAlmostEqual(asd.FINAL_TAIL_PAD_SEC, 0.6, places=2)
        timings = [
            {"id": 1, "start": 0.0, "end": 4.0, "narration": "ประโยคแรกสั้นๆ"},
            {
                "id": 2,
                "start": 4.18,
                "speech_end": 9.18,
                "end": 9.78,
                "narration": "ประโยคสุดท้ายยาวหน่อยเพื่อให้แบ่งเป็นสองหน้าชัดเจนและยังแสดงค้างจนจบคลิปพอดีเลยนะเพื่อน",
            },
        ]
        cues = asd.build_plain_subtitle_cues(timings, max_chars=48)
        self.assertGreaterEqual(len(cues), 3)
        # Final subtitle cue MUST stay visible all the way through the +0.6s tail padding (9.78s)
        self.assertAlmostEqual(cues[-1]["end"], 9.78, places=2)
        # Intermediate cue boundary for scene 2 is anchored to speech_end (9.18s), not pushed past speech_end
        self.assertLess(cues[-2]["end"], 9.18)

    def test_build_shadian_html_and_meta_applies_tail_padding_and_preserves_last_cue(self) -> None:
        script = {
            "episode_id": "SHADIAN_TAIL_TEST",
            "title": "ทดสอบหางเสียง",
            "scenes": [
                {
                    "id": 1,
                    "speaker": "narrator",
                    "bg": "bg_cafe_day.jpg",
                    "actors": [{"name": "ton", "pose": "idle", "slot": "center_mid"}],
                    "narration": "ต้นเดินเข้าร้านกาแฟตอนเช้า",
                },
                {
                    "id": 2,
                    "speaker": "ton",
                    "bg": "bg_cafe_day.jpg",
                    "actors": [{"name": "ton", "pose": "talk", "slot": "center_mid"}],
                    "narration": "วันนี้ต้องไม่โดนตัดคำท้ายเด็ดขาดนะ",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            out_dir = td_p / "_hf_project"
            bg_file = td_p / "bg_cafe_day.jpg"
            bg_file.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 3000)
            sprite_file = td_p / "ton.png"
            sprite_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 3000)

            catalog = {
                "characters": {
                    "ton": {
                        "idle": {"name": "ton.png", "stem": "ton", "local_path": str(sprite_file), "domain": "dharma"},
                    }
                },
                "backgrounds": [
                    {
                        "name": "bg_cafe_day.jpg",
                        "stem": "bg_cafe_day",
                        "tags": ["cafe", "day"],
                        "local_path": str(bg_file),
                        "source": "repo",
                    }
                ],
                "props": [],
                "comic_fx": [],
            }

            concat_calls: list[dict] = []

            def fake_synth(txt: str, out_mp3: Path, speaker: str = "narrator"):
                out_mp3.parent.mkdir(parents=True, exist_ok=True)
                out_mp3.write_bytes(b"ID3" + b"\x00" * 3000)
                return True, "gemini:Puck"

            def fake_concat(audio_paths, master_mp3: Path, gap_sec: float = 0.18, tail_pad_sec: float = 0.0):
                concat_calls.append({"gap_sec": gap_sec, "tail_pad_sec": tail_pad_sec, "count": len(audio_paths)})
                master_mp3.write_bytes(b"ID3" + b"\x00" * 4000)
                return True

            def fake_probe(p: Path) -> float:
                if p.name == "episode_voice_master.mp3":
                    return 6.78  # 3.0 + 0.18 + 3.0 + 0.60
                return 3.0

            def fake_master_wav(o_dir: Path, _a_dir: Path, total_dur: float, bgm_vol: float = 0.14) -> Path:
                mw = o_dir / "master_audio.wav"
                mw.write_bytes(b"RIFF" + b"\x00" * 1000)
                return mw

            with (
                mock.patch.object(asd, "_synthesize_scene_voice_mp3", side_effect=fake_synth),
                mock.patch.object(asd, "_concat_scene_mp3s_with_gaps", side_effect=fake_concat),
                mock.patch.object(asd, "_build_master_audio_wav", side_effect=fake_master_wav),
                mock.patch.object(asd, "_log_shadian_to_sheet"),
                mock.patch("single_shot_tts._probe_duration", side_effect=fake_probe),
                mock.patch("beat_analyzer.pick_and_lock_episode_bgm"),
            ):
                html_p = asd.build_shadian_html_and_meta(script, catalog, out_dir)

            self.assertEqual(len(concat_calls), 1)
            self.assertAlmostEqual(concat_calls[0]["tail_pad_sec"], 0.6, places=2)

            meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
            # 3.0 + 0.18 + 3.0 = 6.18 speech + 0.60 tail = 6.78
            self.assertAlmostEqual(meta["total_duration"], 6.78, places=2)
            self.assertAlmostEqual(meta["scenes"][-1]["end"], 6.78, places=2)
            self.assertAlmostEqual(meta["scenes"][-1]["speech_end"], 6.18, places=2)

            html_txt = html_p.read_text(encoding="utf-8")
            self.assertIn("Math.max(cue.end, totalDur) + 0.05", html_txt)
            self.assertIn('data-duration="6.78"', html_txt)
            # SRT last cue must anchor to speech_end (6.18s) so STRICT_QC_GATE SRT drift stays within +-200ms
            srt_p = Path(meta["srt_path"])
            self.assertTrue(srt_p.is_file())
            self.assertIn("--> 00:00:06,180", srt_p.read_text(encoding="utf-8"))


class TestVisualBank02BackgroundsIngestion(unittest.TestCase):
    def test_list_visual_bank_images_and_catalog_ingestion_and_resolution(self) -> None:
        sample_files = [
            {"id": "fid_cafe", "name": "bg_cafe_day.jpg", "size": 240000, "mime_type": "image/jpeg", "updated_at": "2026-12-31T10:00:00Z"},
            {"id": "fid_class", "name": "bg_classroom_day.jpg", "size": 210000, "mime_type": "image/jpeg", "updated_at": "2026-12-31T10:00:00Z"},
            {"id": "fid_bed", "name": "bg_bedroom_night.jpg", "size": 195000, "mime_type": "image/jpeg", "updated_at": "2026-12-31T10:00:00Z"},
            {"id": "fid_temple", "name": "bg_temple_morning.png", "size": 310000, "mime_type": "image/png", "updated_at": "2026-12-31T10:00:00Z"},
            {"id": "fid_street", "name": "bg_street_day.jpg", "size": 220000, "mime_type": "image/jpeg", "updated_at": "2026-12-31T10:00:00Z"},
            {"id": "fid_txt", "name": "README.txt", "size": 120, "mime_type": "text/plain", "updated_at": "2026-12-31T10:00:00Z"},
        ]

        def fake_post(url: str, json: dict | None = None, **_kw):
            self.assertEqual(json.get("action"), "list_visual_bank_images")
            self.assertEqual(json.get("mode"), "02_backgrounds")
            return _fake_resp(200, {"ok": True, "mode": "02_backgrounds", "files": sample_files})

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cat_out = td_p / "asset_catalog.json"
            cache_dir = td_p / "_asset_cache"

            with (
                mock.patch.dict(os.environ, {"DHARMA_GAS_URL": "https://script.google.com/macros/s/FAKE/exec"}, clear=False),
                mock.patch.object(dds.requests, "post", side_effect=fake_post),
            ):
                listed = dds.list_visual_bank_images("02_backgrounds")
                self.assertEqual(len(listed), 5)
                self.assertNotIn("README.txt", [x["name"] for x in listed])

                catalog = dab.build_asset_catalog(repo_root=td_p, out_path=cat_out)

            bg_names = {b["name"] for b in catalog["backgrounds"]}
            self.assertEqual(
                bg_names,
                {
                    "bg_cafe_day.jpg",
                    "bg_classroom_day.jpg",
                    "bg_bedroom_night.jpg",
                    "bg_temple_morning.png",
                    "bg_street_day.jpg",
                },
            )
            for b in catalog["backgrounds"]:
                self.assertEqual(b["source"], "gas_visual_bank")
                self.assertTrue(b["drive_rel_path"].startswith("AFS_Visual_Bank/02_backgrounds/"))

            # Resolve via download_visual_bank_image without needing GoogleDriveClient OAuth token
            def fake_dl(fid: str, dest: Path) -> bool:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 3000)
                return True

            with mock.patch.object(dds, "download_visual_bank_image", side_effect=fake_dl) as dl_mock:
                resolved = dab.resolve_asset_to_local(
                    "bg_cafe_day.jpg",
                    catalog,
                    category="backgrounds",
                    repo_root=td_p,
                    cache_dir=cache_dir,
                )
            self.assertIsNotNone(resolved)
            self.assertTrue(resolved.is_file())
            dl_mock.assert_called_once()

    def test_mode07_uses_02_backgrounds_without_missing_asset_false_alarm(self) -> None:
        script = {
            "episode_id": "SHADIAN_BG_BANK_TEST",
            "title": "ทดสอบคลังฉากหลัง",
            "scenes": [
                {
                    "id": 1,
                    "speaker": "ton",
                    "bg": "bg_classroom_day.jpg",
                    "bg_save_name": "bg_classroom_day.jpg",
                    "actors": [{"name": "ton", "pose": "idle", "slot": "center_mid"}],
                    "narration": "วันนี้มาเรียนห้องเรียนสว่างๆ กันครับ",
                },
                {
                    "id": 2,
                    "speaker": "ton",
                    "bg": "NEW",
                    "bg_save_name": "bg_street_day.jpg",
                    "bg_prompt": "sunny street daytime",
                    "actors": [{"name": "ton", "pose": "idle", "slot": "center_mid"}],
                    "narration": "เดินออกถนนตอนกลางวันอากาศดีมาก",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            out_dir = td_p / "_hf_project"
            sprite_file = td_p / "ton.png"
            sprite_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 3000)

            catalog = {
                "characters": {
                    "ton": {
                        "idle": {"name": "ton.png", "stem": "ton", "local_path": str(sprite_file), "domain": "dharma"},
                    }
                },
                "backgrounds": [
                    {
                        "name": "bg_classroom_day.jpg",
                        "stem": "bg_classroom_day",
                        "tags": ["classroom", "day"],
                        "local_path": "",
                        "drive_id": "fid_class_01",
                        "source": "gas_visual_bank",
                    },
                    {
                        "name": "bg_street_day.jpg",
                        "stem": "bg_street_day",
                        "tags": ["street", "day"],
                        "local_path": "",
                        "drive_id": "fid_street_01",
                        "source": "gas_visual_bank",
                    },
                ],
                "props": [],
                "comic_fx": [],
            }

            def fake_synth(txt: str, out_mp3: Path, speaker: str = "narrator"):
                out_mp3.parent.mkdir(parents=True, exist_ok=True)
                out_mp3.write_bytes(b"ID3" + b"\x00" * 3000)
                return True, "gemini:Fenrir"

            def fake_concat(audio_paths, master_mp3: Path, gap_sec: float = 0.18, tail_pad_sec: float = 0.0):
                master_mp3.write_bytes(b"ID3" + b"\x00" * 4000)
                return True

            def fake_dl(fid: str, dest: Path) -> bool:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 3000)
                return True

            def fake_master_wav(o_dir: Path, _a_dir: Path, total_dur: float, bgm_vol: float = 0.14) -> Path:
                mw = o_dir / "master_audio.wav"
                mw.write_bytes(b"RIFF" + b"\x00" * 1000)
                return mw

            with (
                mock.patch.object(dab, "DEFAULT_CACHE_DIR", td_p / "_asset_cache"),
                mock.patch.object(asd, "_synthesize_scene_voice_mp3", side_effect=fake_synth),
                mock.patch.object(asd, "_concat_scene_mp3s_with_gaps", side_effect=fake_concat),
                mock.patch.object(asd, "_build_master_audio_wav", side_effect=fake_master_wav),
                mock.patch.object(asd, "_log_shadian_to_sheet"),
                mock.patch.object(asd, "_generate_empty_bg_with_flux") as flux_mock,
                mock.patch.object(dds, "download_visual_bank_image", side_effect=fake_dl),
                mock.patch("missing_assets_queue.record_and_notify_missing_assets") as maq_mock,
                mock.patch("single_shot_tts._probe_duration", return_value=3.0),
                mock.patch("beat_analyzer.pick_and_lock_episode_bgm"),
            ):
                asd.build_shadian_html_and_meta(script, catalog, out_dir)

            # Both scenes resolved directly from AFS_Visual_Bank/02_backgrounds -> ZERO FLUX calls & ZERO false missing alarms!
            flux_mock.assert_not_called()
            maq_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
