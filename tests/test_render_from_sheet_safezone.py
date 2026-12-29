# -*- coding: utf-8 -*-
"""Offline unit tests for Mode 09 9:16 Safe Zone and zero-black-dip scene transitions."""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

if "tts_pipeline" not in sys.modules:
    _fake_tts = types.ModuleType("tts_pipeline")
    _fake_tts.generate_scene_audios = lambda *_a, **_kw: []
    _orig_cwd = os.getcwd()
    try:
        with tempfile.TemporaryDirectory() as _td:
            os.chdir(_td)
            with mock.patch.dict(sys.modules, {"tts_pipeline": _fake_tts}):
                import render_from_sheet as rfs  # noqa: E402
    finally:
        os.chdir(_orig_cwd)
else:
    import render_from_sheet as rfs  # noqa: E402


def _sample_scenes_and_timings():
    scenes = [
        {"narration": "คลื่นโซนิกปะทะเข้าเต็มแรง แต่กิเลนน้อยยังคงยืนหยัดรับมือได้อยู่", "highlight": "กิเลนน้อย", "image_file": "s1.jpg"},
        {"narration": "บอลสายฟ้าพุ่งทะลวงอากาศเข้าใส่เป้าหมายด้วยความเร็วสูง", "highlight": "บอลสายฟ้า", "image_file": "s2.jpg"},
        {"narration": "เงาดำลึกลับบางอย่างกำลังจับจ้องมาที่เขาจากมุมมืด", "highlight": "เงาดำ", "image_file": "s3.jpg"},
    ]
    timings = [
        {"start": 0.0, "duration": 4.0, "audio_duration": 3.8, "audio_file": "a1.wav"},
        {"start": 4.0, "duration": 4.5, "audio_duration": 4.3, "audio_file": "a2.wav"},
        {"start": 8.5, "duration": 4.0, "audio_duration": 3.8, "audio_file": "a3.wav"},
    ]
    return scenes, timings


class TestRenderFromSheetSafeZone(unittest.TestCase):
    def test_portrait_9x16_safe_zone_and_clamps(self) -> None:
        scenes, timings = _sample_scenes_and_timings()
        aggressive_bp = dict(rfs.DEFAULT_BLUEPRINT, sub_y_pct=88, sub_size=60)
        with mock.patch.object(rfs, "ASPECT_RATIO", "9:16"), mock.patch.object(rfs, "SHOW_SUBTITLES", True):
            html_out = rfs.build_v27_cf_html("EP42", "EP.42", "ทดสอบ", scenes, timings, aggressive_bp)

        self.assertIn("left: 64px; right: 168px;", html_out)
        self.assertIn("font-size: 42px;", html_out)
        self.assertIn("top: 71.0%;", html_out)
        self.assertIn("line-height: 1.42;", html_out)
        self.assertEqual(rfs.DEFAULT_BLUEPRINT["sub_y_pct"], 70)
        self.assertEqual(rfs.DEFAULT_BLUEPRINT["sub_size"], 42)

    def test_landscape_16x9_keeps_symmetric_margins(self) -> None:
        scenes, timings = _sample_scenes_and_timings()
        bp = dict(rfs.DEFAULT_BLUEPRINT, sub_y_pct=84, sub_size=50)
        with mock.patch.object(rfs, "ASPECT_RATIO", "16:9"), mock.patch.object(rfs, "SHOW_SUBTITLES", True):
            html_out = rfs.build_v27_cf_html("EP42", "EP.42", "ทดสอบ", scenes, timings, bp)

        self.assertIn("left: 50px; right: 50px;", html_out)
        self.assertIn("font-size: 50px;", html_out)
        self.assertIn("top: 84.0%;", html_out)

    def test_zero_black_dip_scene_and_subtitle_transitions(self) -> None:
        scenes, timings = _sample_scenes_and_timings()
        with mock.patch.object(rfs, "ASPECT_RATIO", "9:16"), mock.patch.object(rfs, "SHOW_SUBTITLES", True):
            html_out = rfs.build_v27_cf_html("EP42", "EP.42", "ทดสอบ", scenes, timings, dict(rfs.DEFAULT_BLUEPRINT))

        # Non-last scenes must NOT fade out to black; they hide via tl.set after cut overlap
        self.assertNotIn('tl.to("#inner_1", { autoAlpha: 0', html_out)
        self.assertNotIn('tl.to("#inner_2", { autoAlpha: 0', html_out)
        self.assertNotIn('tl.to("#inner_3", { autoAlpha: 0', html_out)
        self.assertIn('tl.set("#inner_1", { autoAlpha: 0 }, 4.16);', html_out)
        self.assertIn('tl.set("#inner_2", { autoAlpha: 0 }, 8.66);', html_out)
        self.assertNotIn('tl.set("#inner_3"', html_out)

        # Subtitles must NOT fade out early; non-last subtitles clear right at cut boundary
        self.assertNotIn('tl.to("#subin_1", { autoAlpha: 0', html_out)
        self.assertNotIn('tl.to("#subin_2", { autoAlpha: 0', html_out)
        self.assertNotIn('tl.to("#subin_3", { autoAlpha: 0', html_out)
        self.assertIn('tl.set("#subin_1", { autoAlpha: 0 }, 4.0);', html_out)
        self.assertIn('tl.set("#subin_2", { autoAlpha: 0 }, 8.5);', html_out)
        self.assertNotIn('tl.set("#subin_3"', html_out)


if __name__ == "__main__":
    unittest.main()
