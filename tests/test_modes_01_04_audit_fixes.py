# -*- coding: utf-8 -*-
"""Regression tests for Modes 01-04 audit fixes (QC aspect override, Mode 04 Vision QC/zero-LLM/cache, workflow & watermark hygiene)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audiobook_qc_agent as qc_ag  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate  # noqa: E402
import tripitaka_84000_engine as t84  # noqa: E402
import tripitaka_audiobook_engine as ab  # noqa: E402


class TestModes01To04AuditFixes(unittest.TestCase):
    def test_production_delivery_qc_respects_9x16_override_for_modes_01_and_02(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mp4 = td_p / "short_9x16.mp4"
            srt = td_p / "short_9x16.srt"
            mp4.write_bytes(b"FAKE_MP4")
            srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nทดสอบ\n", encoding="utf-8")

            qc_ok = qc_gate.QCResult(passed=True, issues=[], metrics={}, telegram_summary="OK")
            for mc in ("01", "02"):
                with (
                    mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "true", "ENABLE_QC_GATE": "true"}, clear=False),
                    mock.patch("production_delivery.apply_branding_to_video", return_value={"branding_type": "watermark", "applied": True, "intro_duration": 0.0, "outro_duration": 0.0}),
                    mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.5, "bgm_used": False}),
                    mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", return_value={"caption_path": "", "meta_path": "", "used_fallback": True}),
                    mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", return_value={"thumb_path": "", "cover_source": "none"}),
                    mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1080, 1920, 58)),
                    mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok) as m_qc,
                ):
                    pd.run_delivery_production_suite(
                        mp4,
                        mode=mc,
                        episode_id=f"TEST_{mc}_9X16",
                        aspect_ratio="9:16",
                        srt_path=srt,
                        output_dir=td_p / f"out_{mc}",
                    )
                    m_qc.assert_called_once()
                    kw = m_qc.call_args.kwargs
                    self.assertEqual(kw["expected_aspect_ratio"], "9:16")
                    self.assertEqual(kw["expected_width"], 1080)
                    self.assertEqual(kw["expected_height"], 1920)

            # Standard 16:9 longform remains 1280x720
            with (
                mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "true", "ENABLE_QC_GATE": "true"}, clear=False),
                mock.patch("production_delivery.apply_branding_to_video", return_value={"branding_type": "intro_outro", "applied": True, "intro_duration": 2.0, "outro_duration": 3.0}),
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.5, "bgm_used": False}),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", return_value={"caption_path": "", "meta_path": "", "used_fallback": True}),
                mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", return_value={"thumb_path": "", "cover_source": "none"}),
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 600)),
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok) as m_qc_16,
            ):
                pd.run_delivery_production_suite(
                    mp4,
                    mode="01",
                    episode_id="TEST_01_16X9",
                    aspect_ratio="16:9",
                    srt_path=srt,
                    output_dir=td_p / "out_01_16",
                )
                kw16 = m_qc_16.call_args.kwargs
                self.assertEqual(kw16["expected_aspect_ratio"], "16:9")
                self.assertEqual(kw16["expected_width"], 1280)
                self.assertEqual(kw16["expected_height"], 720)

    def test_vision_qc_mode04_english_dialogue_uses_watercolor_gouache_not_oil_pastel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "shot_01.jpg"
            Image.new("RGB", (320, 180), (180, 200, 190)).save(img_p, format="JPEG")

            captured_en: list[str] = []
            captured_m01: list[str] = []

            def fake_rot(**kwargs):
                txt = kwargs["parts"][0]["text"]
                if "English dialogue" in txt:
                    captured_en.append(txt)
                else:
                    captured_m01.append(txt)
                return "", {"ok": True, "value": [], "model": "mock"}

            with mock.patch.object(qc_ag, "generate_content_with_rotation", side_effect=fake_rot):
                qc_ag._vision_inspect_grid(
                    [(1, img_p)],
                    {1: "Ordering coffee at a calm neighborhood cafe"},
                    is_book=False,
                    is_landscape=True,
                    keys=["AIzaFakeKey"],
                    dead_pairs=set(),
                    batch_idx=0,
                    is_luktham_nature=False,
                    qc_profile="ENGLISH_DIALOGUE",
                )
                qc_ag._vision_inspect_grid(
                    [(1, img_p)],
                    {1: "ลูกถามแม่เรื่องการปล่อยวาง"},
                    is_book=True,
                    is_landscape=True,
                    keys=["AIzaFakeKey"],
                    dead_pairs=set(),
                    batch_idx=0,
                    is_luktham_nature=True,
                    qc_profile="",
                )

            self.assertEqual(len(captured_en), 1)
            en_prompt = captured_en[0].lower()
            self.assertIn("watercolor and gouache", en_prompt)
            self.assertIn("zero humans & zero animals", en_prompt)
            self.assertNotIn("oil pastel", en_prompt)

            self.assertEqual(len(captured_m01), 1)
            m01_prompt = captured_m01[0].lower()
            self.assertIn("oil pastel", m01_prompt)
            self.assertIn("zero humans & zero animals", m01_prompt)

    def test_zero_llm_visual_planner_supports_mode04_dual_en_ab(self) -> None:
        with mock.patch.dict(os.environ, {"SOURCE_MODE": "DUAL_EN_AB"}, clear=False):
            prompts = ab._plan_visual_prompts_zero_llm(3, is_landscape=True, is_luktham_nature=False)
        self.assertEqual(len(prompts), 3)
        for p in prompts:
            low = p.lower()
            self.assertIn("editorial watercolor and gouache", low)
            self.assertIn("no text, no watermark, no letters", low)
            self.assertNotIn("bodh gaya", low)
            self.assertNotIn("sanchi", low)

    def test_mode04_segment_cache_enabled_in_engine(self) -> None:
        src = (SCRIPTS / "tripitaka_audiobook_engine.py").read_text(encoding="utf-8")
        self.assertIn('if _mode_code in ("01", "02", "03", "04"):', src)

    def test_mode02_ensure_rich_shots_ends_with_full_no_text_guard(self) -> None:
        scenes = [{"id": 1, "shots": ["ancient Indian Bodhi grove at twilight"]}]
        out = t84._ensure_rich_shots_per_scene(scenes, target_shots=3)
        self.assertEqual(len(out[0]["shots"]), 3)
        for augmented in out[0]["shots"][1:]:
            self.assertTrue(augmented.endswith(", no text, no watermark, no letters"))

    def test_modes_01_to_04_workflows_and_watermarks_clean(self) -> None:
        wf_map = {
            "01": "audiobook_factory.yml",
            "02": "tripitaka_series.yml",
            "03": "history_longform.yml",
            "04": "english_dialogue_ab.yml",
        }
        stale_bgm_ref = "/".join(("assets", "audio", "bgm")) + "/"
        for code, fname in wf_map.items():
            wf_path = ROOT / ".github" / "workflows" / fname
            raw = wf_path.read_text(encoding="utf-8")
            self.assertNotIn(stale_bgm_ref, raw, f"Broken BGM ref in {fname}")
            doc = yaml.safe_load(raw)
            self.assertIsInstance(doc, dict)
            on_block = doc.get("on") or doc.get(True) or {}
            inputs = ((on_block.get("workflow_dispatch") or {}).get("inputs") or {})
            self.assertIn("use_paid_image", inputs, f"{fname} missing use_paid_image")
            self.assertIs(inputs["use_paid_image"].get("default"), False, f"{fname} use_paid_image must default false")

            jobs = doc.get("jobs") or {}
            self.assertEqual(len(jobs), 1)
            job = next(iter(jobs.values()))
            self.assertEqual(str((job.get("env") or {}).get("MODE_CODE")), code, f"{fname} missing job-level MODE_CODE={code}")
            self.assertIn("google-genai", raw, f"{fname} missing google-genai dependency")
            self.assertIn("fontconfig", raw, f"{fname} missing fontconfig dependency")

            wm = ROOT / "assets" / "watermarks" / f"{code}.png"
            self.assertTrue(wm.is_file() and wm.stat().st_size > 1000)
            with Image.open(wm) as im:
                self.assertEqual(im.format, "PNG")
                self.assertEqual(im.mode, "RGBA")


if __name__ == "__main__":
    unittest.main()
