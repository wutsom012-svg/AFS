# -*- coding: utf-8 -*-
"""Unit tests for wiring modes 01, 05, 07, 08, and 92 into the production pipeline (100% mocked)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import asset_scene_director as asd  # noqa: E402
import auto_compile_longform as acl  # noqa: E402
import deliver_dharma_clip as ddc  # noqa: E402
import patch_episode_line as pel  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate as qg  # noqa: E402
import segment_cache as sc  # noqa: E402
import ton_freestyle_talk_engine as tft  # noqa: E402


def _mock_proc(returncode: int = 0, stdout: str = "", stderr: str = ""):
    p = mock.MagicMock()
    p.returncode = returncode
    p.stdout = stdout
    p.stderr = stderr
    return p


class TestPipelineModesWiring(unittest.TestCase):
    def test_segment_cache_and_patch_modes_extended(self) -> None:
        self.assertEqual(sc.normalize_mode_code("PSYCH_COMEDY_2D"), "05")
        self.assertEqual(sc.normalize_mode_code("TON_FREESTYLE_TALK"), "05")
        self.assertEqual(sc.normalize_mode_code("SHADIAN_2D"), "07")
        self.assertEqual(sc.normalize_mode_code("SHADIAN_ASSET_DIRECTOR"), "07")
        self.assertEqual(sc.normalize_mode_code("ARCADE_ASMR"), "08")
        self.assertEqual(sc.normalize_mode_code("AUTO_COMPILATION"), "92")
        for m in ("01", "02", "03", "05", "07", "09", "92"):
            self.assertIn(m, pel.SUPPORTED_PATCH_MODES)
            self.assertIn(m, pel.MODE_STORY_MAP)

    def test_tts_normalizer_wired_for_05_and_07(self) -> None:
        # Mode 05 keeps PRONUNCIATION_MAP AND runs thai_tts_normalizer
        norm_05 = tft.normalize_freestyle_tts("CRRU ทว่าสำคัญมาก ในยุคพุทธกาล??")
        self.assertIn("ซี-อาร์-อาร์-ยู", norm_05)
        self.assertIn("ทะว่า", norm_05)
        self.assertIn("พุด-ทะ-กาน", norm_05)
        self.assertNotIn("??", norm_05)

        # Mode 07 fallback TTS normalizes Thai before invoking Gemini/Edge TTS
        captured = {}

        def fake_gem(txt, _voice, out_wav):
            import math
            import wave
            import numpy as np

            captured["text"] = txt
            sr = 24000
            t = np.linspace(0.0, 2.0, sr * 2, dtype=np.float32)
            pcm = (np.sin(2.0 * math.pi * 220.0 * t) * 0.25 * 32767.0).astype("<i2")
            with wave.open(str(out_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm.tobytes())
            return True

        with tempfile.TemporaryDirectory() as td:
            out_mp3 = Path(td) / "s01.mp3"
            with (
                mock.patch("shared_media_core.gemini_tts_with_cooldown", side_effect=fake_gem),
                mock.patch(
                    "shared_media_core.postprocess_tts_to_wav",
                    side_effect=lambda src, dst, **_k: Path(dst).write_bytes(Path(src).read_bytes()),
                ),
                mock.patch(
                    "asset_scene_director.subprocess.run",
                    side_effect=lambda cmd, **_k: (Path(cmd[-1]).write_bytes(b"\x02" * 2500), _mock_proc(0))[1],
                ),
            ):
                ok = asd._fallback_scene_tts_mp3("ทว่าเรื่องนี้เกิดในพุทธกาล", out_mp3, gender="MALE")
        self.assertTrue(ok)
        self.assertIn("ทะว่า", captured["text"])
        self.assertIn("พุด-ทะ-กาน", captured["text"])

    def test_production_suite_modes_01_05_07_08_92_and_zero_drone_branding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mp4 = td_p / "main.mp4"
            srt = td_p / "main.srt"
            mp4.write_bytes(b"MAIN-MP4")
            srt.write_text("1\n00:00:00,000 --> 00:00:05,000\nสวัสดี\n", encoding="utf-8")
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
                sp.write_bytes(b"SHORT")
                return {"skipped": False, "output_path": sp, "mode": mode}

            clean_env = {"GEMINI_IMAGE_PAID_KEY": "", "PAID_IMAGE_API_KEY": "", "GEMINI_API_KEYS": "", "ENABLE_PRODUCTION_SUITE": ""}
            with (
                mock.patch.dict(os.environ, clean_env, clear=False),
                mock.patch("production_delivery.apply_branding_to_video", return_value={"branding_type": "intro_outro", "applied": True}) as m_brand,
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.0, "bgm_used": False}),
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok),
                mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", side_effect=fake_thumb),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", side_effect=fake_seo),
                mock.patch("production_delivery.auto_highlight_cutter.cut_highlight_short", side_effect=fake_hl) as m_hl,
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 180)),
            ):
                # Mode 01 (16:9): enabled by default, skips _SHORT.mp4 by default under MODE_DELIVERY_PROFILES
                b01 = pd.run_delivery_production_suite(mp4, mode="01", episode_id="BOOK01", aspect_ratio="16:9", srt_path=srt, output_dir=td_p / "o01")
                self.assertTrue(b01["enabled"])
                self.assertEqual(b01["short_mp4_path"], "")
                self.assertTrue(b01["thumb_path"].endswith("BOOK01_thumb.jpg"))
                m_hl.assert_not_called()
                m_brand.assert_called_once()

                # Opt-in ENABLE_HIGHLIGHT_CUTTER=true still cuts _SHORT.mp4 for Mode 01
                with mock.patch.dict(os.environ, {"ENABLE_HIGHLIGHT_CUTTER": "true"}, clear=False):
                    b01_opt = pd.run_delivery_production_suite(mp4, mode="01", episode_id="BOOK01O", aspect_ratio="16:9", srt_path=srt, output_dir=td_p / "o01o")
                self.assertTrue(b01_opt["short_mp4_path"].endswith("BOOK01O_SHORT.mp4"))
                m_hl.assert_called_once()

                # Mode 92 (16:9): enabled by default, NO _SHORT.mp4
                m_hl.reset_mock()
                b92 = pd.run_delivery_production_suite(mp4, mode="92", episode_id="COMP01", aspect_ratio="16:9", srt_path=srt, output_dir=td_p / "o92")
                self.assertTrue(b92["enabled"])
                self.assertEqual(b92["short_mp4_path"], "")
                m_hl.assert_not_called()

            # Modes 05, 07 (FFmpeg shortform, even if 16:9 reported): central watermark ONLY, never static intro/outro
            for sc_mode in ("05", "07"):
                with (
                    mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 60)),
                    mock.patch(
                        "production_delivery.shared_media_core.apply_mode_watermark",
                        side_effect=lambda v, o, m, **_k: (Path(o).write_bytes(b"wm"), {"applied": True, "kind": "text_fallback", "mode": m, "output_path": str(o)})[1],
                    ) as m_wm,
                    mock.patch("production_delivery.auto_thumbnail_engine.build_intro_card") as m_intro,
                ):
                    info = pd.apply_branding_to_video(mp4, mode_code=sc_mode, episode_id=f"EP{sc_mode}", aspect_ratio="16:9")
                self.assertEqual(info["branding_type"], "watermark")
                self.assertTrue(info["applied"])
                m_wm.assert_called_once()
                m_intro.assert_not_called()

            # Modes 08, 11 (Canvas/SVG engine-native watermark): skip FFmpeg overlay to prevent double watermarking
            for native_mode in ("08", "11"):
                with (
                    mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1080, 1920, 45)),
                    mock.patch("production_delivery.shared_media_core.apply_mode_watermark") as m_wm_skip,
                    mock.patch("production_delivery.auto_thumbnail_engine.build_intro_card") as m_intro,
                ):
                    info = pd.apply_branding_to_video(mp4, mode_code=native_mode, episode_id=f"EP{native_mode}", aspect_ratio="9:16")
                self.assertEqual(info["branding_type"], "watermark")
                self.assertFalse(info["applied"])
                self.assertEqual(info.get("skipped_reason"), "engine_native_watermark")
                m_wm_skip.assert_not_called()
                m_intro.assert_not_called()

            # Mode 92 (16:9) with no real BGM caps outro duration at <= 2.5s (QC-silence safeguard, Zero-Drone)
            with (
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 300)),
                mock.patch("production_delivery.auto_thumbnail_engine.resolve_cover_image", return_value=(None, "fallback_gradient")),
                mock.patch("production_delivery.auto_thumbnail_engine.find_channel_logo", return_value=None),
                mock.patch("production_delivery.audio_mastering.resolve_local_bgm", return_value=None),
                mock.patch("production_delivery.auto_thumbnail_engine.build_intro_card", side_effect=lambda _c, out, **_k: (Path(out).write_bytes(b"i"), Path(out))[1]),
                mock.patch("production_delivery.auto_thumbnail_engine.build_outro_card", side_effect=lambda out, **_k: (Path(out).write_bytes(b"o"), Path(out))[1]) as m_outro,
                mock.patch("production_delivery.subprocess.run", side_effect=lambda cmd, **_k: (Path(cmd[-1]).write_bytes(b"branded"), _mock_proc(0))[1]),
            ):
                b_info = pd.apply_branding_to_video(mp4, mode_code="92", episode_id="COMP01", aspect_ratio="16:9", srt_path=srt)
            self.assertEqual(b_info["branding_type"], "intro_outro")
            self.assertFalse(b_info["bgm_used"])
            self.assertLessEqual(m_outro.call_args.kwargs["duration"], 2.5)

    def test_deliver_dharma_clip_runs_prod_suite_for_05_and_07(self) -> None:
        self.assertEqual(ddc._infer_mode_code({"story_mode": "TON_FREESTYLE_TALK"}, "TON_FREESTYLE_TALK"), "05")
        self.assertEqual(ddc._infer_mode_code({"story_mode": "SHADIAN_ASSET_DIRECTOR"}, "SHADIAN_ASSET_DIRECTOR"), "07")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            hf_dir = td_p / "_hf_project"
            hf_dir.mkdir()
            mp4 = td_p / "PSYCH01.mp4"
            mp4.write_bytes(b"MP4")
            (hf_dir / "meta.json").write_text(
                json.dumps(
                    {
                        "episode_code": "PSYCH01",
                        "story_mode": "TON_FREESTYLE_TALK",
                        "mode_code": "05",
                        "aspect_ratio": "9:16",
                        "title": "จิตวิทยาเช้า",
                        "final_mp4": str(mp4),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            fake_bundle = {
                "enabled": True,
                "thumb_path": str(td_p / "t.jpg"),
                "caption_path": str(td_p / "c.txt"),
                "short_mp4_path": "",
                "qc_passed": True,
                "qc_issues": [],
            }
            with (
                mock.patch.object(ddc, "REPO_ROOT", td_p),
                mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "123"}, clear=False),
                mock.patch("deliver_dharma_clip.fetch_sheet_control_settings", return_value={"upload_drive_mode": "MP4_AND_IMAGES", "send_telegram": False}),
                mock.patch("deliver_dharma_clip.subprocess.run", return_value=_mock_proc(0, "audio\n")),
                mock.patch("deliver_dharma_clip.upload_mp4_to_drive", return_value="https://drive/ok"),
                mock.patch("deliver_dharma_clip.send_telegram_video", return_value=True) as m_tg,
                mock.patch("production_delivery.run_delivery_production_suite", return_value=fake_bundle) as m_suite,
                mock.patch("production_delivery.deliver_companions_to_drive") as m_cdrive,
                mock.patch("production_delivery.deliver_companions_to_telegram") as m_ctg,
            ):
                ddc.main()
            m_suite.assert_called_once()
            self.assertEqual(m_suite.call_args.kwargs["mode"], "05")
            m_tg.assert_called_once()
            m_cdrive.assert_called_once()
            m_ctg.assert_called_once()

    def test_auto_compile_longform_invokes_mode_92_post_prod(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            indir = td_p / "in"
            outdir = td_p / "out"
            indir.mkdir()
            hist_p = td_p / "hist.json"
            (indir / "ep_01.mp4").write_bytes(b"1")
            (indir / "ep_02.mp4").write_bytes(b"2")
            prof = {"vcodec": "h264", "width": 1280, "height": 720, "fps": 24.0, "acodec": "aac", "sample_rate": "44100", "duration": 10.0}
            with (
                mock.patch("auto_compile_longform.probe_stream_profile", return_value=prof),
                mock.patch("auto_compile_longform.subprocess.run", return_value=_mock_proc(0)),
                mock.patch("auto_compile_longform.save_compilation_segment_cache", return_value=td_p / "_segment_cache") as m_sc,
                mock.patch("production_delivery.run_delivery_production_suite", return_value={"enabled": True}) as m_pd,
                mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "true", "DHARMA_GAS_URL": ""}, clear=False),
            ):
                rc = acl.main(
                    [
                        "--input-dir", str(indir),
                        "--out-dir", str(outdir),
                        "--history", str(hist_p),
                        "--min-clips", "2",
                        "--max-clips", "5",
                        "--title", "Weekly Mix",
                    ]
                )
            self.assertEqual(rc, 0)
            m_sc.assert_called_once()
            m_pd.assert_called_once()
            self.assertEqual(m_pd.call_args.kwargs["mode"], "92")
            self.assertTrue(m_pd.call_args.kwargs["already_has_bgm"])

            with (
                mock.patch("auto_compile_longform.probe_stream_profile", return_value=prof),
                mock.patch("auto_compile_longform.subprocess.run", return_value=_mock_proc(0)),
                mock.patch("production_delivery.run_delivery_production_suite") as m_pd_off,
                mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "false"}, clear=False),
            ):
                rc_off = acl.main(
                    [
                        "--input-dir", str(indir),
                        "--out-dir", str(outdir),
                        "--history", str(td_p / "hist2.json"),
                        "--min-clips", "2",
                    ]
                )
            self.assertEqual(rc_off, 0)
            m_pd_off.assert_not_called()

    def test_workflows_01_05_07_08_92_95_wired_and_valid_yaml(self) -> None:
        wf_dir = ROOT / ".github" / "workflows"
        for fname in (
            "audiobook_factory.yml",
            "psych_comedy_2d.yml",
            "shadian_2d_story.yml",
            "arcade_asmr_factory.yml",
            "auto_compilation.yml",
        ):
            p = wf_dir / fname
            txt = p.read_text(encoding="utf-8")
            yaml.safe_load(txt)
            self.assertIn("retention-days: 14", txt, fname)
            self.assertIn("_segment_cache/", txt, fname)

        wf08 = (wf_dir / "arcade_asmr_factory.yml").read_text(encoding="utf-8")
        self.assertEqual(wf08.count("production_delivery.py"), 3)
        self.assertNotIn("thai_tts_normalizer", wf08)

        wf95_txt = (wf_dir / "95_line_patch.yml").read_text(encoding="utf-8")
        self.assertIn("retention-days: 14", wf95_txt)
        self.assertIn("_patch_out/segment_cache/", wf95_txt)
        wf95 = yaml.safe_load(wf95_txt)
        opts95 = wf95[True]["workflow_dispatch"]["inputs"]["mode"]["options"]
        for m in ("05", "07", "92"):
            self.assertIn(m, opts95)


if __name__ == "__main__":
    unittest.main()
