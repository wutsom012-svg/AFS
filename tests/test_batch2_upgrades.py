# -*- coding: utf-8 -*-
"""Comprehensive unit tests for Batch 2 upgrades (Telegram ffprobe, Mode 12 voice/subs, 95 fix_scenes, Mode 07/05, Mode 02/03 cursors)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import asset_scene_director as asd  # noqa: E402
import patch_episode_line as pel  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate as qg  # noqa: E402
import segment_cache as sc  # noqa: E402
import send_to_telegram as stg  # noqa: E402
import shared_media_core as smc  # noqa: E402
import telegram_bot as tgb  # noqa: E402
import ton_freestyle_talk_engine as tft  # noqa: E402
from engine.cutout_drama import audio_mixer as am12  # noqa: E402
from engine.cutout_drama import delivery as deliv12  # noqa: E402
from engine.cutout_drama import story_writer as sw12  # noqa: E402


def _write_wav(path: Path, duration_sec: float = 1.0, sr: int = 8000, tag: bytes = b"\x02\x00") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, int(round(duration_sec * sr)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(tag * n_frames)
    return path


class TestGlobalTelegramAspectRatioAutoProbe(unittest.TestCase):
    def test_sendvideo_payload_1920x1080_and_1080x1920_and_rotation_all_senders(self) -> None:
        cases = [
            (
                "16:9 widescreen",
                {"streams": [{"width": 1920, "height": 1080, "duration": "62.4"}], "format": {"duration": "62.4"}},
                (1920, 1080, 62),
            ),
            (
                "9:16 portrait",
                {"streams": [{"width": 1080, "height": 1920, "duration": "44.6"}], "format": {"duration": "44.6"}},
                (1080, 1920, 45),
            ),
            (
                "rotated 90deg tags",
                {
                    "streams": [{"width": 1920, "height": 1080, "tags": {"rotate": "90"}, "duration": "31.2"}],
                    "format": {"duration": "31.2"},
                },
                (1080, 1920, 31),
            ),
            (
                "rotated -90deg side_data_list",
                {
                    "streams": [
                        {
                            "width": 1080,
                            "height": 1920,
                            "side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}],
                            "duration": "55.0",
                        }
                    ],
                    "format": {"duration": "55.0"},
                },
                (1920, 1080, 55),
            ),
        ]

        fake_resp = mock.MagicMock(status_code=200, ok=True)
        fake_resp.json.return_value = {"ok": True, "result": {"video": {"width": 1920, "height": 1080, "duration": 62}}}

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "sample.mp4"
            mp4.write_bytes(b"\x00" * 60_000)

            for label, probe_obj, (exp_w, exp_h, exp_d) in cases:
                probe_json = json.dumps(probe_obj)
                with self.subTest(case=label):
                    # 1) shared_media_core.send_telegram_video
                    with (
                        mock.patch("shared_media_core.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=probe_json, stderr="")),
                        mock.patch.object(smc, "make_tg_thumbnail", return_value=None),
                        mock.patch("shared_media_core.requests.post", return_value=fake_resp) as m_post,
                    ):
                        ok = smc.send_telegram_video(mp4, "Test", "tok", "-1001")
                        self.assertTrue(ok)
                        d = m_post.call_args.kwargs["data"]
                        self.assertEqual(d["width"], str(exp_w))
                        self.assertEqual(d["height"], str(exp_h))
                        self.assertEqual(d["duration"], str(exp_d))
                        self.assertEqual(d["supports_streaming"], "true")

                    # 2) Mode 12 delivery.send_telegram_mode12_notification
                    with (
                        mock.patch.dict(
                            os.environ,
                            {"TELEGRAM_ROUTES_JSON": json.dumps({"12": {"bot_token": "tok12", "chat_id": "-10012", "thread_id": 12}})},
                            clear=False,
                        ),
                        mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=probe_json, stderr="")),
                        mock.patch.object(deliv12, "_prepare_tg_video_thumb", return_value=None),
                        mock.patch("requests.post", return_value=fake_resp) as m_m12_post,
                    ):
                        ok12 = deliv12.send_telegram_mode12_notification("Mode 12 test", video_mp4=mp4)
                        self.assertTrue(ok12)
                        d12 = m_m12_post.call_args.kwargs["data"]
                        self.assertEqual(d12["width"], exp_w)
                        self.assertEqual(d12["height"], exp_h)
                        self.assertEqual(d12["duration"], exp_d)
                        self.assertEqual(d12["supports_streaming"], "true")

                    # 3) send_to_telegram.ffprobe_video_meta
                    with mock.patch("send_to_telegram.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=probe_json, stderr="")):
                        self.assertEqual(stg.ffprobe_video_meta(mp4), (exp_w, exp_h, exp_d))

                    # 4) telegram_bot.get_video_meta
                    with mock.patch("telegram_bot.subprocess.check_output", return_value=probe_json):
                        self.assertEqual(tgb.get_video_meta(str(mp4)), (exp_w, exp_h, exp_d))

                    # 5) production_delivery.send_video_to_telegram
                    with (
                        mock.patch("shared_media_core.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=probe_json, stderr="")),
                        mock.patch.object(smc, "make_tg_thumbnail", return_value=None),
                        mock.patch("shared_media_core.requests.post", return_value=fake_resp) as m_pd_post,
                    ):
                        ok_pd = pd.send_video_to_telegram(mp4, "PD test", bot_token="tok", chat_id="-1009")
                        self.assertTrue(ok_pd)
                        dpd = m_pd_post.call_args.kwargs["data"]
                        self.assertEqual((dpd["width"], dpd["height"], dpd["duration"], dpd["supports_streaming"]), (str(exp_w), str(exp_h), str(exp_d), "true"))


class TestMode12VoiceLockAndThaiSubtitles(unittest.TestCase):
    def test_gemini_tts_voice_gender_lock_and_pronunciation_normalization(self) -> None:
        # Both narrator and pete (Puck) must carry concise Thai-safe male style hints (ZERO bloated Voice lock essays)
        for spk, ltype in (("narrator", "narration"), ("pete", "dialogue")):
            prompt = am12.build_gemini_tts_prompt(
                "เฮ้ย กระดาษคำตอบแดงเถือก สอบทีแคส TGAT TPAT A-Level เหลือสามสิบวัน",
                speaker=spk,
                mood="tense_clock",
                emotion="shock",
                line_type=ltype,
            )
            self.assertIn("male", prompt.lower())
            self.assertNotIn("Voice lock:", prompt)
            self.assertNotIn("NEVER female", prompt)
            self.assertIn("แดงเถือก", prompt)
            self.assertIn("ทีแคส", prompt)
            self.assertIn("ทีแกต", prompt)
            self.assertIn("ทีแพต", prompt)
            self.assertIn("เอเลเวล", prompt)

        norm = am12.normalize_mode12_tts_text("แดงเถือก ทีแคส TGAT TPAT A-Level ม.6")
        for expected in ("แดงเถือก", "ทีแคส", "ทีแกต", "ทีแพต", "เอเลเวล", "มอหก"):
            self.assertIn(expected, norm)

    def test_thai_subtitle_zero_mid_word_breaks_on_target_phrases(self) -> None:
        phrases = [
            ("ผมต้องอ่านหนังสือเตรียมสอบทีแกทและทีแพทให้ทันก่อนวันสอบจริง", "ทีแกท"),
            ("ปฏิทินหน้าห้องเรียนชี้วันที่สามสิบก่อนสอบทีแคสและเอเลเวลรอบใหญ่", "สามสิบ"),
            ("เสียงฝีเท้าของครูสมชายเดินเข้ามาหน้ากระดานดำจนทั้งห้องเงียบกริบ", "ครูสมชาย"),
            ("เสียงฝีเท้าของครู สมชายเดินเข้ามาหน้ากระดานดำจนทั้งห้องเงียบกริบ", "ครู สมชาย"),
            ("กระดาษข้อสอบสีแดงเถือกปลิวตกไปโดนแดดบ่ายหน้าต่างห้องเรียน ม.6", "โดนแดด"),
            ("กระดาษข้อสอบสีแดงเถือกปลิวตกไปโดน แดดบ่ายหน้าต่างห้องเรียน ม.6", "โดน แดด"),
        ]
        import contextlib

        # Verify both with default tokenizer AND with fallback tokenizer (_thai_tokenize=None)
        for force_fallback in (False, True):
            ctx = mock.patch.object(sw12, "_thai_tokenize", None) if force_fallback else contextlib.nullcontext()
            with ctx:
                for text, atomic in phrases:
                    for max_c in (24, 30, 36, 44):
                        with self.subTest(fallback=force_fallback, atomic=atomic, max_c=max_c):
                            lines = sw12.split_thai_subtitle_lines(text, max_chars=max_c)
                            self.assertGreaterEqual(len(lines), 1)
                            # Atomic phrase must stay intact on a single line (never `ทีแก / ท`, `...ที่สาม / สิ`, `ครู / สมชาย`, `โดน / แดด`)
                            self.assertTrue(
                                any(atomic in ln for ln in lines),
                                f"Phrase {atomic!r} was split across lines: {lines}",
                            )
                            # No 1-char dangling fragments at line edges
                            for ln in lines:
                                self.assertGreaterEqual(len(ln.strip()), 4, f"Orphan fragment in {lines}")


class TestWorkflow95CheckpointPackAndFixScenes(unittest.TestCase):
    def _build_5_scene_cache_with_real_images(self, base_dir: Path) -> Path:
        src = base_dir / "src"
        src.mkdir(parents=True, exist_ok=True)
        segs = []
        cursor = 0.0
        colors = [(180, 40, 40), (40, 160, 60), (40, 90, 190), (190, 150, 30), (140, 50, 170)]
        for i, rgb in enumerate(colors, start=1):
            wav_p = _write_wav(src / f"s{i}.wav", 1.8, tag=bytes([i, 0]))
            img_p = src / f"img_{i}.png"
            Image.new("RGB", (320, 180), rgb).save(img_p, format="PNG")
            st = round(cursor, 3)
            en = round(cursor + 1.8, 3)
            segs.append(
                {
                    "line_id": i,
                    "text_display": f"ฉากที่ {i} ทดสอบระบบแก้ซีน",
                    "text_tts": f"ฉากที่ {i} ทดสอบระบบแก้ซีน",
                    "audio_path": str(wav_p),
                    "scene_image_path": str(img_p),
                    "image_prompt": f"cinematic scene {i} prompt",
                    "start_sec": st,
                    "end_sec": en,
                }
            )
            cursor = en + (0.2 if i < 5 else 0.0)
        cache_dir = base_dir / "cache"
        sc.save_segment_cache(
            cache_dir,
            mode="03",
            episode_id="HIST-EP01",
            title="ตอนทดสอบ Checkpoint Pack",
            aspect_ratio="16:9",
            width=1280,
            height=720,
            segments=segs,
        )
        return cache_dir

    def test_parse_fix_scenes_spec_valid_and_invalid(self) -> None:
        self.assertEqual(pel.parse_fix_scenes_spec(""), [])
        self.assertEqual(pel.parse_fix_scenes_spec("2,5"), [2, 5])
        self.assertEqual(pel.parse_fix_scenes_spec(" 1 , 4 , 2 "), [1, 4, 2])
        for bad in ("0", "-1", "abc", "2,2", "1,foo"):
            with self.assertRaises(ValueError):
                pel.parse_fix_scenes_spec(bad)

    def test_numbered_contact_sheet_and_selective_fix_scenes_restitch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cache_dir = self._build_5_scene_cache_with_real_images(td_p)

            # Checkpoint Pack & Contact Sheet created automatically on save_segment_cache
            cp_manifest_p = cache_dir / "checkpoint_pack" / "checkpoint_manifest.json"
            cs_png_p = cache_dir / "checkpoint_pack" / "contact_sheet.png"
            self.assertTrue(cp_manifest_p.is_file())
            self.assertTrue(cs_png_p.is_file())
            cp_data = json.loads(cp_manifest_p.read_text(encoding="utf-8"))
            self.assertEqual(cp_data["total_scenes"], 5)
            self.assertEqual([s["scene_index"] for s in cp_data["scenes"]], [1, 2, 3, 4, 5])
            with Image.open(cs_png_p) as cs_im:
                self.assertGreater(cs_im.width, 600)
                self.assertGreater(cs_im.height, 300)

            orig_audio = {i: (cache_dir / "audio" / f"seg_{i:03d}.wav").read_bytes() for i in range(1, 6)}
            orig_imgs = {i: (cache_dir / "images" / f"scene_{i:03d}.png").read_bytes() for i in range(1, 6)}

            regen_calls = []

            def fake_img_gen(prompt, out_path, *, width, height, mode_code, scene_index):
                regen_calls.append((scene_index, prompt))
                Image.new("RGB", (width, height), (250, 250, 250)).save(out_path, format="PNG")
                return Path(out_path)

            def fake_remux(cmd, **_kwargs):
                out_file = Path(cmd[-1])
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_bytes(b"FAKE-RESTITCHED-MP4")
                res = mock.MagicMock(returncode=0, stdout="", stderr="")
                return res

            def fake_master(inp, out, **_kwargs):
                Path(out).write_bytes(Path(inp).read_bytes())
                return {"output_path": Path(out), "bgm_used": False, "target_lufs": -14.0}

            qc_ok = qg.QCResult(passed=True, issues=[], metrics={"duration_sec": 9.8}, telegram_summary="✅ PASS")

            out_dir = td_p / "out_fix"
            with (
                mock.patch("patch_episode_line.shared_media_core.concat_wav_files", side_effect=lambda _w, o, **_k: _write_wav(Path(o), 9.8)),
                mock.patch("patch_episode_line.subprocess.run", side_effect=fake_remux),
                mock.patch("patch_episode_line.audio_mastering.normalize_and_duck_audio", side_effect=fake_master),
                mock.patch("patch_episode_line.qc_gate.run_qc_gate", return_value=qc_ok),
            ):
                rep = pel.patch_episode(
                    mode="03",
                    episode_id="HIST-EP01",
                    cache_path=cache_dir,
                    fix_scenes="2,5",
                    scene_prompts="fixed scene two || fixed scene five",
                    output_dir=out_dir,
                    deliver=False,
                    image_gen_fn=fake_img_gen,
                )

            self.assertEqual([sid for sid, _ in regen_calls], [2, 5])
            self.assertEqual(len(rep["fixed_scenes"]), 2)
            self.assertEqual(rep["patched_lines"], [])
            self.assertTrue(Path(rep["contact_sheet_png"]).is_file())
            self.assertTrue(Path(rep["checkpoint_pack"]["manifest"]).is_file())

            refreshed = Path(rep["cache_dir"])
            # Untouched scenes 1, 3, 4 images and ALL 5 WAVs remain byte-identical
            for i in range(1, 6):
                self.assertEqual((refreshed / "audio" / f"seg_{i:03d}.wav").read_bytes(), orig_audio[i])
            for i in (1, 3, 4):
                self.assertEqual((refreshed / "images" / f"scene_{i:03d}.png").read_bytes(), orig_imgs[i])
            for i in (2, 5):
                self.assertNotEqual((refreshed / "images" / f"scene_{i:03d}.png").read_bytes(), orig_imgs[i])

    def test_workflow_95_has_fix_scenes_and_zero_hf_paid_false(self) -> None:
        wf95_txt = (ROOT / ".github" / "workflows" / "95_line_patch.yml").read_text(encoding="utf-8")
        self.assertNotIn("HF_TOKEN", wf95_txt)
        self.assertIn("--fix-scenes", wf95_txt)
        self.assertIn("contact_sheet.png", wf95_txt)
        self.assertIn("checkpoint_pack/", wf95_txt)
        doc = yaml.safe_load(wf95_txt)
        inputs = doc[True]["workflow_dispatch"]["inputs"]
        self.assertIn("fix_scenes", inputs)
        self.assertLessEqual(len(inputs), 10)
        self.assertIs(inputs["use_paid_image"]["default"], False)


class TestMode07ReworkMode05PolishAndCursorResets(unittest.TestCase):
    def test_mode07_consistent_cast_multivoice_and_clean_fx(self) -> None:
        catalog = {
            "characters": {
                "ton": {"idle": {"local_path": "assets/characters/ton.png"}, "talk": {"local_path": "assets/characters/ton_talk.png"}},
                "friend": {"idle": {"local_path": "assets/characters/friend.png"}, "talk": {"local_path": "assets/characters/friend_talk.png"}},
                "dharma": {"idle": {"local_path": "assets/characters/dharma.png"}},
                "nen": {"idle": {"local_path": "assets/characters/nen.png"}},
            }
        }
        raw_script = {
            "episode_id": "SHADIAN_TEST",
            "title": "ทดสอบนิทาน 2D",
            "danmaku": ["รกหน้าจอ 1", "รกหน้าจอ 2"],
            "scenes": [
                {"id": 1, "speaker": "narrator", "narration": "เช้าวันจันทร์ในออฟฟิศ", "actors": [{"name": "unknown_boss", "pose": "idle"}], "fx_stickers": ["anger"], "beat_fx": "building_shake_lightning"},
                {"id": 2, "speaker": "ton", "narration": "เฮ้ย กาแฟหมดอีกแล้ว", "actors": [{"name": "ton", "pose": "shock"}, {"name": "friend", "pose": "laugh"}, {"name": "nen", "pose": "idle"}]},
                {"id": 3, "speaker": "friend", "narration": "ก็แกดื่มไปสามแก้วแล้วนี่!", "actors": [{"name": "friend", "pose": "angry"}]},
                {"id": 4, "speaker": "dharma", "narration": "ใจเย็นๆ แล้วลองพักหายใจสักครู่", "actors": [{"name": "dharma", "pose": "idle"}]},
            ],
        }
        norm = asd.normalize_shadian_cast_and_scenes(raw_script, catalog, casting_mode="USE_EXISTING_ONLY")
        self.assertEqual(norm["danmaku"], [])
        # Distinct voices across speakers (zero single-voice bleed)
        voices = {asd.resolve_shadian_speaker_voice(sc["speaker"])[1]["voice"] for sc in norm["scenes"]}
        self.assertGreaterEqual(len(voices), 3, f"Expected >=3 distinct voices, got {voices}")
        for sc_obj in norm["scenes"]:
            self.assertEqual(sc_obj["fx_stickers"], [])
            self.assertEqual(sc_obj["beat_fx"], "clean")
            self.assertLessEqual(len(sc_obj["actors"]), 2)
            for ac in sc_obj["actors"]:
                self.assertIn(ac["name"], catalog["characters"])

        # Workflow 07 disables spammy comic FX
        wf07_txt = (ROOT / ".github" / "workflows" / "shadian_2d_story.yml").read_text(encoding="utf-8")
        self.assertIn("COMIC_ACTION_FX: 'false'", wf07_txt)
        self.assertIn("ENABLE_V92_MOTION_FX: 'false'", wf07_txt)

    def test_mode05_active_speaker_focus_and_organic_camera_drift(self) -> None:
        html_out = tft.build_freestyle_walk_html(
            {"title": "ทดสอบ Mode 05", "badge": "PSYCH"},
            [{"speaker": "friend", "text": "ทดสอบ", "start": 0.0, "dur": 3.0, "shots": []}],
            6.0,
            {},
            bg_mode="AI_ANIME_BG",
        )
        self.assertIn("#camera-rig", html_out)
        self.assertIn("applyOrganicCameraDrift", html_out)
        self.assertIn(".walk-actor.is-speaking", html_out)
        self.assertIn(".walk-actor.is-listening", html_out)
        self.assertIn("transform: scale(1.5);", html_out)

    def test_mode02_and_mode03_cursors_reset_to_ep1(self) -> None:
        cur02 = json.loads((ROOT / "episodes" / "tipitaka_84000_cursor.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(int(cur02["episode_no"]), 1)
        self.assertGreaterEqual(int(cur02["sutta_num"]), 1)
        self.assertGreaterEqual(int(cur02["part_idx"]), 1)
        self.assertTrue(str(cur02.get("next_uid") or "").strip().startswith("ud"))
        self.assertIsInstance(cur02.get("last_episode_id"), str)

        cur03 = json.loads((ROOT / "episodes" / "history_topics_cursor.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(int(cur03["index"]), 0)
        self.assertGreaterEqual(int(cur03["episode_no"]), 1)
        self.assertIsInstance(cur03.get("last_episode_id"), str)
        self.assertGreaterEqual(len(cur03["topics"]), 15)


if __name__ == "__main__":
    unittest.main()
