# -*- coding: utf-8 -*-
"""Unit tests for patch_episode_line.py, 95_line_patch.yml, and production_delivery.py (100% mocked)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import patch_episode_line as pel  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate as qg  # noqa: E402
import segment_cache as sc  # noqa: E402
import send_to_telegram as stg  # noqa: E402


def _write_wav(path: Path, duration_sec: float = 1.0, sr: int = 8000, tag: bytes = b"\x01\x00") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, int(round(duration_sec * sr)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(tag * n_frames)
    return path


def _mock_proc(returncode: int = 0, stdout: str = "", stderr: str = ""):
    p = mock.MagicMock()
    p.returncode = returncode
    p.stdout = stdout
    p.stderr = stderr
    return p


class TestPatchEpisodeLine(unittest.TestCase):
    def _build_5_line_cache(self, base_dir: Path) -> Path:
        src = base_dir / "src"
        src.mkdir(parents=True, exist_ok=True)
        segs = []
        cursor = 0.0
        for i in range(1, 6):
            wav_p = _write_wav(src / f"s{i}.wav", 2.0, tag=bytes([i, 0]))
            img_p = src / f"img_{i}.jpg"
            img_p.write_bytes(f"IMAGE-BYTES-{i}".encode("utf-8"))
            st = round(cursor, 3)
            en = round(cursor + 2.0, 3)
            segs.append(
                {
                    "line_id": i,
                    "text_display": f"ประโยคเดิมที่ {i}",
                    "text_tts": f"ประโยคเดิมที่ {i}",
                    "audio_path": str(wav_p),
                    "scene_image_path": str(img_p),
                    "start_sec": st,
                    "end_sec": en,
                }
            )
            cursor = en + (0.25 if i < 5 else 0.0)
        cache_dir = base_dir / "cache"
        sc.save_segment_cache(
            cache_dir,
            mode="02",
            episode_id="EP01",
            title="ตอนทดสอบ",
            aspect_ratio="16:9",
            width=1280,
            height=720,
            segments=segs,
        )
        return cache_dir

    def test_parse_line_patch_spec_valid_and_invalid(self) -> None:
        self.assertEqual(
            pel.parse_line_patch_spec("3, 7", "บรรทัดสาม || บรรทัดเจ็ด"),
            [(3, "บรรทัดสาม"), (7, "บรรทัดเจ็ด")],
        )
        for bad_nums, bad_txts in (
            ("", "ข้อความ"),
            ("1,2", "ข้อความเดียว"),
            ("1,1", "ก||ข"),
            ("0", "ก"),
            ("abc", "ก"),
            ("1,2", "ก||  "),
        ):
            with self.assertRaises(ValueError):
                pel.parse_line_patch_spec(bad_nums, bad_txts)

    def test_surgical_patch_only_touches_target_lines_and_delivers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cache_dir = self._build_5_line_cache(td_p)
            out_dir = td_p / "out"

            orig_audio = {i: (cache_dir / "audio" / f"seg_{i:03d}.wav").read_bytes() for i in (1, 3, 5)}
            orig_imgs = {i: (cache_dir / "images" / f"scene_{i:03d}.jpg").read_bytes() for i in range(1, 6)}

            tts_calls = []

            def fake_tts(text_tts, out_wav, **_kwargs):
                tts_calls.append((Path(out_wav).name, text_tts))
                dur = 3.5 if "seg_002" in str(out_wav) else 1.2
                _write_wav(Path(out_wav), dur, tag=b"\x09\x00")
                return dur

            def fake_remux(cmd, **_kwargs):
                out_file = Path(cmd[-1])
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_bytes(b"FAKE-MP4-DATA")
                return _mock_proc(0)

            def fake_master(inp, out, **_kwargs):
                Path(out).write_bytes(Path(inp).read_bytes())
                return {"output_path": Path(out), "bgm_used": False, "target_lufs": -14.0, "true_peak_db": -1.5}

            qc_ok = qg.QCResult(
                passed=True,
                issues=[],
                metrics={"duration_sec": 11.7, "max_silence_sec": 0.2, "srt_cue_count": 5, "max_volume_db": -1.5},
                telegram_summary="✅ QC PASS | EP01_PATCHED",
            )

            with (
                mock.patch("patch_episode_line.shared_media_core.concat_wav_files") as m_concat,
                mock.patch("patch_episode_line.subprocess.run", side_effect=fake_remux) as m_sub,
                mock.patch("patch_episode_line.audio_mastering.normalize_and_duck_audio", side_effect=fake_master) as m_master,
                mock.patch("patch_episode_line.qc_gate.run_qc_gate", return_value=qc_ok) as m_qc,
                mock.patch("patch_episode_line.dharma_drive_sync.upload_mp4_to_drive", return_value="https://drive/ok") as m_drive,
                mock.patch("patch_episode_line.shared_media_core.send_telegram_video", return_value=True) as m_tg,
                mock.patch.dict(os.environ, {"TG_YOUTUBE_BOT_TOKEN": "tok", "TG_YOUTUBE_CHAT_ID": "123"}, clear=False),
            ):
                m_concat.side_effect = lambda _wavs, out_w, **_kw: _write_wav(Path(out_w), 11.7)
                report = pel.patch_episode(
                    mode="02",
                    episode_id="EP01",
                    cache_path=cache_dir,
                    line_numbers="2,4",
                    new_texts="พุทธกาลทว่าสำคัญ||อริยสัจคือความจริง",
                    output_dir=out_dir,
                    tts_fn=fake_tts,
                )

            self.assertTrue(report["qc_passed"])
            self.assertTrue(report["delivered"])
            self.assertEqual([name for name, _ in tts_calls], ["seg_002.wav", "seg_004.wav"])
            # Normalized pronunciation passed into TTS, raw Thai kept for display
            self.assertIn("ทะว่า", tts_calls[0][1])

            refreshed = Path(report["cache_dir"])
            for i in (1, 3, 5):
                self.assertEqual((refreshed / "audio" / f"seg_{i:03d}.wav").read_bytes(), orig_audio[i])
            for i in range(1, 6):
                self.assertEqual((refreshed / "images" / f"scene_{i:03d}.jpg").read_bytes(), orig_imgs[i])

            manifest, _ = sc.load_segment_cache(refreshed)
            segs = manifest["segments"]
            # Line 1 untouched
            self.assertEqual((segs[0]["start_sec"], segs[0]["end_sec"]), (0.0, 2.0))
            # Line 2 duration changed 2.0 -> 3.5; raw display preserved
            self.assertEqual(segs[1]["text_display"], "พุทธกาลทว่าสำคัญ")
            self.assertEqual((segs[1]["start_sec"], segs[1]["end_sec"]), (2.25, 5.75))
            # Line 3 shifted by +1.5s while keeping 2.0s duration and 0.25s gaps
            self.assertEqual((segs[2]["start_sec"], segs[2]["end_sec"]), (6.0, 8.0))
            # Line 4 duration changed 2.0 -> 1.2
            self.assertEqual((segs[3]["start_sec"], segs[3]["end_sec"]), (8.25, 9.45))
            # Line 5 shifted cleanly (net delta +0.7s)
            self.assertEqual((segs[4]["start_sec"], segs[4]["end_sec"]), (9.7, 11.7))

            srt_txt = Path(report["patched_srt"]).read_text(encoding="utf-8")
            srt_meta, srt_issues = qg.validate_srt_content(srt_txt)
            self.assertEqual(srt_issues, [])
            self.assertEqual(srt_meta["cue_count"], 5)
            self.assertIn("พุทธกาลทว่าสำคัญ", srt_txt)
            self.assertNotIn("พุด-ทะ-กาน", srt_txt)

            # Verify subtitle burn, -14 LUFS mastering, QC, Drive & Telegram
            ffmpeg_cmd = m_sub.call_args.args[0]
            self.assertIn("subtitles=", ffmpeg_cmd[ffmpeg_cmd.index("-vf") + 1])
            m_master.assert_called_once()
            m_qc.assert_called_once()
            m_drive.assert_called_once()
            m_tg.assert_called_once()

    def test_missing_line_id_fails_before_tts_and_qc_fail_blocks_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cache_dir = self._build_5_line_cache(td_p)
            manifest, _ = sc.load_segment_cache(cache_dir)
            tts_mock = mock.MagicMock()
            with self.assertRaises(ValueError):
                pel.apply_line_patches(manifest, cache_dir, [(99, "ไม่มีบรรทัดนี้")], tts_fn=tts_mock)
            tts_mock.assert_not_called()

            qc_bad = qg.QCResult(passed=False, issues=["เสียงพีคเกินกำหนด"], telegram_summary="❌ QC FAILED")
            with (
                mock.patch("patch_episode_line.shared_media_core.concat_wav_files", side_effect=lambda _w, o, **_k: _write_wav(Path(o), 1.0)),
                mock.patch("patch_episode_line.subprocess.run", side_effect=lambda c, **_k: (Path(c[-1]).write_bytes(b"mp4"), _mock_proc(0))[1]),
                mock.patch("patch_episode_line.audio_mastering.normalize_and_duck_audio", side_effect=lambda i, o, **_k: (Path(o).write_bytes(Path(i).read_bytes()), {"bgm_used": False, "target_lufs": -14.0})[1]),
                mock.patch("patch_episode_line.qc_gate.run_qc_gate", return_value=qc_bad),
                mock.patch("patch_episode_line.qc_gate.send_qc_telegram_alert") as m_alert,
                mock.patch("patch_episode_line.dharma_drive_sync.upload_mp4_to_drive") as m_drive,
                mock.patch("patch_episode_line.shared_media_core.send_telegram_video") as m_tg,
                mock.patch.dict(os.environ, {"TG_YOUTUBE_BOT_TOKEN": "tok", "TG_YOUTUBE_CHAT_ID": "123"}, clear=False),
            ):
                rep = pel.patch_episode(
                    mode="02",
                    episode_id="EP01",
                    cache_path=cache_dir,
                    line_numbers="1",
                    new_texts="ข้อความใหม่",
                    output_dir=td_p / "out_qc_fail",
                    tts_fn=lambda _t, out_w, **_k: (_write_wav(Path(out_w), 1.0), 1.0)[1],
                )
            self.assertFalse(rep["qc_passed"])
            self.assertFalse(rep["delivered"])
            m_drive.assert_not_called()
            m_tg.assert_not_called()
            m_alert.assert_called_once()


class TestWorkflow95AndProductionDelivery(unittest.TestCase):
    def test_workflow_95_and_segment_cache_retention(self) -> None:
        wf_dir = ROOT / ".github" / "workflows"
        wf95_path = wf_dir / "95_line_patch.yml"
        self.assertTrue(wf95_path.is_file())
        doc95 = yaml.safe_load(wf95_path.read_text(encoding="utf-8"))
        self.assertTrue(str(doc95["name"]).startswith("95 "))
        inputs = doc95[True]["workflow_dispatch"]["inputs"]
        for key in ("mode", "episode_id", "artifact_run_id", "line_numbers", "new_texts"):
            self.assertIn(key, inputs)
        self.assertEqual(inputs["mode"]["options"], ["01", "02", "03", "05", "07", "09", "92"])
        self.assertIn("retention-days: 14", wf95_path.read_text(encoding="utf-8"))

        for fname in ("audiobook_factory.yml", "tripitaka_series.yml", "history_longform.yml", "auto_anime_factory.yml"):
            txt = (wf_dir / fname).read_text(encoding="utf-8")
            self.assertIn("retention-days: 14", txt, fname)
            self.assertIn("_segment_cache/", txt, fname)

    def test_production_suite_modes_02_03_09_and_graceful_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            empty_covers = td_p / "empty_covers"
            empty_covers.mkdir()
            mp4 = td_p / "ep.mp4"
            srt = td_p / "ep.srt"
            mp4.write_bytes(b"MAIN-MP4")
            srt.write_text("1\n00:00:00,000 --> 00:00:04,000\nสวัสดี\n", encoding="utf-8")

            qc_ok = qg.QCResult(passed=True, issues=[], metrics={"duration_sec": 120.0}, telegram_summary="✅ QC PASS")

            def fake_thumb(_m, ep, _h, out_d, **_kw):
                p = Path(out_d) / f"{ep}_thumb.jpg"
                p.write_bytes(b"JPG")
                return {"thumb_path": p, "cover_source": "fallback_gradient"}

            def fake_seo(ep, _t, out_d, **_kw):
                cp = Path(out_d) / f"{ep}_caption.txt"
                mp = Path(out_d) / f"{ep}_meta.json"
                cp.write_text("cap", encoding="utf-8")
                mp.write_text("{}", encoding="utf-8")
                return {"caption_path": cp, "meta_path": mp, "used_fallback": True}

            def fake_hl(_v, _s, out_d, *, episode, mode, **_kw):
                sp = Path(out_d) / f"{episode}_SHORT.mp4"
                sp.write_bytes(b"SHORT-MP4")
                return {"skipped": False, "output_path": sp, "mode": mode}

            clean_env = {"GEMINI_IMAGE_PAID_KEY": "", "PAID_IMAGE_API_KEY": "", "GEMINI_API_KEYS": "", "ENABLE_PRODUCTION_SUITE": "true"}
            with (
                mock.patch.dict(os.environ, clean_env, clear=False),
                mock.patch("production_delivery.apply_branding_to_video", return_value={"branding_type": "intro_outro", "applied": True}) as m_brand,
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.0, "bgm_used": False}) as m_master,
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok) as m_qc,
                mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", side_effect=fake_thumb),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", side_effect=fake_seo),
                mock.patch("production_delivery.auto_highlight_cutter.cut_highlight_short", side_effect=fake_hl) as m_hl,
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 120)),
            ):
                # Mode 03 (16:9): thumbnail ON, _SHORT.mp4 OFF by default
                b03 = pd.run_delivery_production_suite(mp4, mode="03", episode_id="HIST01", aspect_ratio="16:9", srt_path=srt, output_dir=td_p / "o03", covers_dir=empty_covers, already_has_bgm=True)
                self.assertTrue(b03["enabled"])
                self.assertEqual(b03["short_mp4_path"], "")
                self.assertTrue(b03["thumb_path"].endswith("HIST01_thumb.jpg"))
                self.assertEqual(m_master.call_args.kwargs["auto_pick_bgm"], False)
                m_brand.assert_called_once()
                m_qc.assert_called_once()
                m_hl.assert_not_called()

                # Mode 02 (16:9): _SHORT.mp4 OFF by default, opt-in ON works
                b02 = pd.run_delivery_production_suite(mp4, mode="02", episode_id="UD1", aspect_ratio="16:9", srt_path=srt, output_dir=td_p / "o02", covers_dir=empty_covers)
                self.assertEqual(b02["short_mp4_path"], "")
                with mock.patch.dict(os.environ, {"ENABLE_HIGHLIGHT_CUTTER": "true"}, clear=False):
                    b02_opt = pd.run_delivery_production_suite(mp4, mode="02", episode_id="UD1O", aspect_ratio="16:9", srt_path=srt, output_dir=td_p / "o02o", covers_dir=empty_covers)
                self.assertTrue(b02_opt["short_mp4_path"].endswith("UD1O_SHORT.mp4"))
                m_hl.assert_called_once()

                # Mode 09 (Shortform profile): thumb OFF and _SHORT.mp4 OFF by default
                m_hl.reset_mock()
                b09_l = pd.run_delivery_production_suite(mp4, mode="09", episode_id="EP09L", aspect_ratio="16:9", srt_path=srt, output_dir=td_p / "o09l", covers_dir=empty_covers)
                self.assertEqual(b09_l["thumb_path"], "")
                self.assertEqual(b09_l["short_mp4_path"], "")
                m_hl.assert_not_called()

            # Mode 02 & 09 (9:16 short): highlight cutter SKIPPED
            with (
                mock.patch.dict(os.environ, clean_env, clear=False),
                mock.patch("production_delivery.apply_branding_to_video", return_value={"branding_type": "watermark", "applied": False}),
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.0, "bgm_used": False}),
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok),
                mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", side_effect=fake_thumb),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", side_effect=fake_seo),
                mock.patch("production_delivery.auto_highlight_cutter.cut_highlight_short", side_effect=fake_hl) as m_hl_s,
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1080, 1920, 55)),
            ):
                b02_s = pd.run_delivery_production_suite(mp4, mode="02", episode_id="UD1S", aspect_ratio="9:16", srt_path=srt, output_dir=td_p / "o02s", covers_dir=empty_covers)
                self.assertEqual(b02_s["short_mp4_path"], "")
                b09_s = pd.run_delivery_production_suite(mp4, mode="09", episode_id="EP09S", aspect_ratio="9:16", srt_path=srt, output_dir=td_p / "o09s", covers_dir=empty_covers)
                self.assertEqual(b09_s["short_mp4_path"], "")
                m_hl_s.assert_not_called()

            # Opt-out flag disables suite
            with mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "false"}, clear=False):
                b_off = pd.run_delivery_production_suite(mp4, mode="03", episode_id="HIST01", output_dir=td_p / "off")
                self.assertFalse(b_off["enabled"])

    def test_branding_outro_silence_safeguard_and_watermark_9x16(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mp4 = td_p / "main.mp4"
            srt = td_p / "main.srt"
            mp4.write_bytes(b"MAIN")
            srt.write_text("1\n00:00:00,000 --> 00:00:03,000\nสวัสดี\n", encoding="utf-8")

            # No real BGM -> outro capped at 2.5s (<= 3.0s)
            with (
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 60)),
                mock.patch("production_delivery.auto_thumbnail_engine.resolve_cover_image", return_value=(None, "fallback_gradient")),
                mock.patch("production_delivery.auto_thumbnail_engine.find_channel_logo", return_value=None),
                mock.patch("production_delivery.audio_mastering.resolve_local_bgm", return_value=None),
                mock.patch("production_delivery.auto_thumbnail_engine.build_intro_card", side_effect=lambda _c, out, **_k: (Path(out).write_bytes(b"i"), Path(out))[1]),
                mock.patch("production_delivery.auto_thumbnail_engine.build_outro_card", side_effect=lambda out, **_k: (Path(out).write_bytes(b"o"), Path(out))[1]) as m_outro,
                mock.patch("production_delivery.subprocess.run", side_effect=lambda cmd, **_k: (Path(cmd[-1]).write_bytes(b"branded"), _mock_proc(0))[1]),
            ):
                info = pd.apply_branding_to_video(mp4, mode_code="03", episode_id="H1", aspect_ratio="16:9", srt_path=srt)
            self.assertEqual(info["branding_type"], "intro_outro")
            self.assertTrue(info["applied"])
            self.assertLessEqual(m_outro.call_args.kwargs["duration"], 2.5)
            # SRT shifted by +2.0s intro duration
            self.assertIn("00:00:02,000 --> 00:00:05,000", srt.read_text(encoding="utf-8"))

            # 9:16 uses central watermark, not intro/outro
            with (
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1080, 1920, 45)),
                mock.patch(
                    "production_delivery.shared_media_core.apply_mode_watermark",
                    side_effect=lambda v, o, m, **_k: (Path(o).write_bytes(b"wm"), {"applied": True, "kind": "text_fallback", "mode": m, "output_path": str(o)})[1],
                ) as m_wm,
                mock.patch("production_delivery.auto_thumbnail_engine.build_intro_card") as m_intro,
            ):
                wm_info = pd.apply_branding_to_video(mp4, mode_code="09", episode_id="E9", aspect_ratio="9:16")
            self.assertEqual(wm_info["branding_type"], "watermark")
            self.assertTrue(wm_info["applied"])
            m_wm.assert_called_once()
            m_intro.assert_not_called()

    def test_companion_delivery_and_find_latest_mp4_skips_short(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            thumb = td_p / "EP01_thumb.jpg"
            cap = td_p / "EP01_caption.txt"
            short_mp4 = td_p / "EP01_SHORT.mp4"
            thumb.write_bytes(b"JPG")
            cap.write_text("caption", encoding="utf-8")
            short_mp4.write_bytes(b"SHORT")
            bundle = {"thumb_path": str(thumb), "caption_path": str(cap), "short_mp4_path": str(short_mp4)}

            with mock.patch("production_delivery.dharma_drive_sync.upload_companion_file_to_drive", side_effect=RuntimeError("boom")):
                dr = pd.deliver_companions_to_drive("EP01", bundle, story_mode="HISTORY_LONGFORM")
            self.assertEqual(dr, {"thumb_path": "", "caption_path": "", "short_mp4_path": ""})

            with (
                mock.patch("production_delivery.shared_media_core.send_telegram_photo", return_value=True) as m_ph,
                mock.patch("production_delivery.shared_media_core.send_telegram_document", return_value=True) as m_doc,
                mock.patch("production_delivery.shared_media_core.send_telegram_video", return_value=True) as m_vid,
            ):
                tr = pd.deliver_companions_to_telegram("EP01", bundle, bot_token="tok", chat_id="123")
            self.assertEqual(tr, {"thumb_path": True, "caption_path": True, "short_mp4_path": True})
            m_ph.assert_called_once()
            m_doc.assert_called_once()
            m_vid.assert_called_once()

            # Verify send_to_telegram.find_latest_mp4 ignores *_SHORT.mp4 and _delivery_out/
            main_mp4 = td_p / "EP01_final.mp4"
            main_mp4.write_bytes(b"x" * 50_000)
            sh_copy = td_p / "EP01_SHORT.mp4"
            sh_copy.write_bytes(b"y" * 50_000)
            d_out = td_p / "_delivery_out"
            d_out.mkdir()
            (d_out / "other.mp4").write_bytes(b"z" * 50_000)
            os.utime(main_mp4, (1_900_000_000, 1_900_000_000))
            os.utime(sh_copy, (1_900_000_500, 1_900_000_500))
            os.utime(d_out / "other.mp4", (1_900_000_600, 1_900_000_600))
            orig_cwd = Path.cwd()
            try:
                os.chdir(td_p)
                with mock.patch("send_to_telegram.time.time", return_value=1_900_000_700):
                    found = stg.find_latest_mp4()
            finally:
                os.chdir(orig_cwd)
            self.assertIsNotNone(found)
            self.assertEqual(found.name, "EP01_final.mp4")


if __name__ == "__main__":
    unittest.main()
