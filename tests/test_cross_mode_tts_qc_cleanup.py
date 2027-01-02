# -*- coding: utf-8 -*-
"""Verification tests for cross-mode TTS/QC cleanup, watermarks, BGM dedup, and workflow safety."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audio_mastering as am  # noqa: E402
import auto_gen_next_ep as agne  # noqa: E402


class TestCrossModeTtsQcCleanup(unittest.TestCase):
    def test_mode09_uses_shared_audio_filter_wav_health_and_no_gtts_fallback(self) -> None:
        src = (SCRIPTS / "render_from_sheet.py").read_text(encoding="utf-8")
        self.assertIn("build_thai_tts_audio_filter", src)
        self.assertIn("_analyze_wav_health", src)
        self.assertNotIn("silenceremove=start_periods=1", src)
        self.assertNotIn("_v123_gtts.mp3", src)
        self.assertNotIn("from gtts import gTTS", src)

    def test_mode10_and_05_06_audio_filter_and_wav_health_wired(self) -> None:
        dh_src = (SCRIPTS / "dharma_hybrid_engine.py").read_text(encoding="utf-8")
        self.assertIn("build_thai_tts_audio_filter", dh_src)
        self.assertNotIn("silenceremove=start_periods=1:start_silence=0.04:start_threshold=-46dB", dh_src)

        p60_src = (SCRIPTS / "dharma_pure_60s_engine.py").read_text(encoding="utf-8")
        self.assertIn("build_thai_tts_audio_filter", p60_src)
        self.assertIn("_analyze_wav_health", p60_src)

        hf_src = (SCRIPTS / "dharma_hyperframes_engine.py").read_text(encoding="utf-8")
        self.assertIn("def _synthesize_and_verify_scene_voice(", hf_src)
        self.assertIn("build_thai_tts_audio_filter", hf_src)
        self.assertIn("_analyze_wav_health", hf_src)
        self.assertIn("Noto Sans Thai", hf_src)
        self.assertIn("Garuda", hf_src)
        self.assertIn("Loma", hf_src)

    def test_mode10_and_mode12_workflows_have_qc_gate_and_paid_lock(self) -> None:
        ds_raw = (ROOT / ".github" / "workflows" / "dharma_studio.yml").read_text(encoding="utf-8")
        ds = yaml.safe_load(ds_raw)
        self.assertIsInstance(ds, dict)
        qc_idx = ds_raw.find("scripts/qc_gate.py")
        deliv_idx = ds_raw.find("scripts/deliver_dharma_clip.py")
        self.assertGreater(qc_idx, 0)
        self.assertGreater(deliv_idx, qc_idx)

        m12_raw = (ROOT / ".github" / "workflows" / "12_cutout_longform_drama.yml").read_text(encoding="utf-8")
        m12 = yaml.safe_load(m12_raw)
        self.assertIsInstance(m12, dict)
        self.assertIn("scripts/qc_gate.py", m12_raw)
        self.assertEqual(m12["jobs"]["cutout_longform_drama"]["env"]["USE_PAID_IMAGE"], "false")

    def test_mode04_watermark_png_exists_and_transparent(self) -> None:
        wm04 = ROOT / "assets" / "watermarks" / "04.png"
        self.assertTrue(wm04.is_file(), "assets/watermarks/04.png is missing")
        with Image.open(wm04) as im:
            self.assertEqual(im.mode, "RGBA")
            self.assertEqual(im.width, 512)
            for cx, cy in ((0, 0), (im.width - 1, 0), (0, im.height - 1), (im.width - 1, im.height - 1)):
                self.assertEqual(im.getpixel((cx, cy))[3], 0)

    def test_dead_scripts_removed(self) -> None:
        for dead in (
            "generate_characters_png.py",
            "generate_watermark_wordmarks.py",
            "openverse_harvester.py",
            "sync_sheets.py",
            "sync_workflow_dropdowns.py",
        ):
            self.assertFalse((SCRIPTS / dead).exists(), f"Dead script still present: {dead}")

    def test_auto_gen_next_ep_no_gemini_25_pro_and_uses_free_cascade(self) -> None:
        src = (SCRIPTS / "auto_gen_next_ep.py").read_text(encoding="utf-8")
        self.assertNotIn("gemini-2.5-pro", src)
        order = agne._get_time_aware_models("gemini-4-helium", for_judge=False)
        self.assertEqual(
            order,
            ["gemini-4-helium", "gemini-2.5-flash", "gemini-3.1-flash-lite"],
        )

    def test_bgm_deduplicated_and_mode12_backgrounds_jpg(self) -> None:
        dup_dir = ROOT / "assets" / "audio" / "bgm"
        self.assertFalse(dup_dir.exists() and any(dup_dir.glob("*.mp3")))
        for mood in (
            "dharma_calm",
            "mystery_history",
            "tense_clock",
            "drama_tense",
            "study_focus",
            "emotional_piano",
            "warm_nostalgic",
            "comedy_light",
            "boss_theme",
        ):
            p = am.resolve_audio_kit_bgm(mood)
            self.assertIsNotNone(p, f"Canonical BGM unresolved for {mood}")
            assert p is not None
            self.assertTrue(p.is_file())
            self.assertIn("assets/bgm/", p.as_posix())

        bg_dir = ROOT / "assets" / "cutout_drama" / "backgrounds"
        self.assertEqual(list(bg_dir.glob("*.png")), [])
        jpgs = sorted(bg_dir.glob("*.jpg"))
        self.assertEqual(len(jpgs), 7)

        manifest = json.loads((ROOT / "assets" / "cutout_drama" / "manifest.json").read_text(encoding="utf-8"))
        for b in manifest["backgrounds"]:
            self.assertTrue(b["path"].endswith(".jpg"), f"Manifest BG still not jpg: {b}")
            self.assertTrue((ROOT / "assets" / "cutout_drama" / b["path"]).is_file())

    def test_highlight_cutter_uses_transparent_cinema_typography(self) -> None:
        src = (SCRIPTS / "auto_highlight_cutter.py").read_text(encoding="utf-8")
        self.assertNotIn("box=1:boxcolor=black@0.65:boxborderw=18", src)
        self.assertNotIn("box=1:boxcolor=black@0.75:boxborderw=18", src)
        self.assertIn(
            "borderw=4:bordercolor=black@0.85:shadowx=2:shadowy=2:shadowcolor=black@0.75",
            src,
        )

    def test_workflows_no_raw_inputs_in_run_blocks(self) -> None:
        for wf_name in (
            "95_line_patch.yml",
            "audiobook_factory.yml",
            "dharma_studio.yml",
            "tripitaka_series.yml",
        ):
            doc = yaml.safe_load((ROOT / ".github" / "workflows" / wf_name).read_text(encoding="utf-8"))
            self.assertIsInstance(doc, dict)
            for job_name, job in (doc.get("jobs") or {}).items():
                for step in job.get("steps") or []:
                    run_cmd = str(step.get("run") or "")
                    self.assertNotIn(
                        "inputs.",
                        run_cmd,
                        f"Raw inputs.* in run block of {wf_name} ({job_name} / {step.get('name')})",
                    )


if __name__ == "__main__":
    unittest.main()
