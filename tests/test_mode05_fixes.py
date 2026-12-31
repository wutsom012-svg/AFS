# -*- coding: utf-8 -*-
"""Offline unit tests for Mode 05 1080x1920 scaling and raw scene_images discovery."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import production_delivery as pd  # noqa: E402
import ton_freestyle_talk_engine as tft  # noqa: E402


class TestMode05Fixes(unittest.TestCase):
    def test_mode05_resolution_and_html_scale(self) -> None:
        self.assertEqual(tft.HF_W, 1080)
        self.assertEqual(tft.HF_H, 1920)
        html_out = tft.build_freestyle_walk_html(
            {"title": "ทดสอบจิตวิทยา", "badge": "PSYCH"},
            [],
            10.0,
            {},
            bg_mode="AI_ANIME_BG",
        )
        self.assertIn('content="width=1080, height=1920, initial-scale=1.0"', html_out)
        self.assertIn("width: 1080px; height: 1920px; overflow: hidden;", html_out)
        self.assertIn("transform: scale(1.5);", html_out)
        self.assertIn('data-width="1080" data-height="1920"', html_out)

    def test_discover_clean_raw_scene_images_explicit_and_cache_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            img = td_p / "bg_01.jpg"
            Image.new("RGB", (64, 64), (100, 120, 140)).save(img, format="JPEG")
            found = pd._discover_clean_raw_scene_images([img])
            self.assertEqual(found, [img])

            fake_repo = td_p / "repo"
            cache_imgs = fake_repo / "_segment_cache" / "images"
            cache_imgs.mkdir(parents=True)
            cached = cache_imgs / "scene_001.jpg"
            Image.new("RGB", (64, 64), (90, 110, 130)).save(cached, format="JPEG")
            vid = fake_repo / "clip.mp4"
            vid.write_bytes(b"mp4")
            with mock.patch.object(pd, "REPO_ROOT", fake_repo):
                found_fb = pd._discover_clean_raw_scene_images(None, video_path=vid)
            self.assertEqual(found_fb, [cached])

    def test_karaoke_sync_safe_zone_and_paging(self) -> None:
        js_path = ROOT / "engine" / "karaoke_sync.js"
        js_txt = js_path.read_text(encoding="utf-8")
        self.assertIn("left:56px;right:164px;bottom:22%", js_txt)
        self.assertIn("function buildWordPages(", js_txt)
        self.assertIn("buildWordPages(rawWords, 44)", js_txt)
        self.assertIn("font-size:38px;", js_txt)
        self.assertIn("font-size:36px;", js_txt)

    def test_mode05_srt_end_excludes_tts_pad_tail(self) -> None:
        src = (SCRIPTS / "ton_freestyle_talk_engine.py").read_text(encoding="utf-8")
        self.assertIn('"end_sec": round(st + max(0.05, du - 0.20), 3)', src)


if __name__ == "__main__":
    unittest.main()
