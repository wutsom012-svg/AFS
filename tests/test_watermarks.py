# -*- coding: utf-8 -*-
"""Regression suite for central channel watermark system (`assets/watermarks/`) & Mode 08 DVD PNG bounce."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import physics_hydrogen_render as phr  # noqa: E402
import production_delivery as pd  # noqa: E402
import shared_media_core as smc  # noqa: E402

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _make_padded_logo_png(path: Path, size=(320, 200), box=(90, 60, 230, 140), color=(255, 220, 90, 255)) -> Path:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    dr.rounded_rectangle(box, radius=18, fill=color, outline=(255, 255, 255, 255), width=4)
    im.save(path, format="PNG")
    return path


def _make_solid_mp4(path: Path, width: int, height: int, dur: float = 1.0, color: str = "0x243447") -> Path:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={width}x{height}:d={dur}:r=24",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}:sample_rate=48000",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            str(path),
        ],
        check=True,
    )
    return path


class TestCentralWatermarks(unittest.TestCase):
    def test_config_json_covers_all_modes_01_to_12_and_92_with_broadcast_pngs(self) -> None:
        cfg_path = ROOT / "assets" / "watermarks" / "config.json"
        readme_path = ROOT / "assets" / "watermarks" / "README.md"
        self.assertTrue(cfg_path.is_file())
        self.assertTrue(readme_path.is_file())

        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        expected_modes = {"01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12", "92"}
        self.assertEqual(set(cfg.keys()), expected_modes)

        # 5-channel handle alignment (Mode 04 untouched)
        self.assertEqual(cfg["01"]["handle"], "@lukthammaetob")
        self.assertEqual(cfg["01"]["logo"], "01.png")
        self.assertAlmostEqual(cfg["01"]["opacity"], 0.72, places=2)
        self.assertEqual(cfg["01"]["scale_width"], 260)

        for mc in ("02", "06", "10", "92"):
            self.assertEqual(cfg[mc]["handle"], "@suttadailyth")
            self.assertAlmostEqual(cfg[mc]["opacity"], 0.72, places=2)

        self.assertEqual(cfg["03"]["handle"], "@khalaprawat")
        self.assertEqual(cfg["03"]["logo"], "03.png")
        self.assertEqual(cfg["03"]["scale_width"], 260)

        self.assertEqual(cfg["04"]["handle"], "")
        self.assertAlmostEqual(cfg["04"]["opacity"], 0.22, places=2)

        for mc in ("05", "07", "09", "12"):
            self.assertEqual(cfg[mc]["handle"], "@mititamnan")
            self.assertEqual(cfg[mc]["logo"], f"{mc}.png")
            self.assertAlmostEqual(cfg[mc]["opacity"], 0.72, places=2)
        self.assertEqual(cfg["05"]["style"], "top_right")
        self.assertEqual(cfg["05"]["scale_width"], 240)
        self.assertEqual(cfg["12"]["scale_width"], 260)

        self.assertEqual(cfg["08"]["handle"], "@wureqphysics")
        self.assertEqual(cfg["08"]["logo"], "08.png")
        self.assertEqual(cfg["08"]["style"], "dvd_bounce")
        self.assertEqual(cfg["08"]["speed_px_s"], 96)
        self.assertEqual(cfg["08"]["scale_width"], 220)
        self.assertAlmostEqual(cfg["08"]["opacity"], 0.45, places=2)

        self.assertEqual(cfg["11"]["handle"], "@wureqphysics")
        self.assertEqual(cfg["11"]["logo"], "11.png")
        self.assertEqual(cfg["11"]["style"], "top_left")
        self.assertAlmostEqual(cfg["11"]["opacity"], 0.72, places=2)
        self.assertEqual(cfg["11"]["scale_width"], 240)

        # No dark pill_bg boxes anywhere in config.json
        for m in expected_modes:
            self.assertFalse(cfg[m].get("pill_bg"), f"Mode {m} should not use a dark pill_bg box")
            loaded = smc.load_watermark_config(m)
            self.assertEqual(loaded["mode"], m)
            self.assertTrue(loaded["shadow"])

        # All 11 active broadcast PNG wordmarks exist on disk, 512px wide, transparent corners
        for active_mc in ("01", "02", "03", "05", "06", "07", "08", "09", "10", "11", "12"):
            png_p = ROOT / "assets" / "watermarks" / f"{active_mc}.png"
            self.assertTrue(png_p.is_file(), f"Missing broadcast PNG {png_p}")
            with Image.open(png_p) as im:
                self.assertEqual(im.mode, "RGBA")
                self.assertEqual(im.width, 512)
                for cx, cy in ((0, 0), (im.width - 1, 0), (0, im.height - 1), (im.width - 1, im.height - 1)):
                    self.assertEqual(im.getpixel((cx, cy))[3], 0, f"{png_p.name} corner not transparent")

    def test_prepare_trimmed_watermark_png_auto_trims_shadow_and_opacity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            raw_png = _make_padded_logo_png(td_p / "padded.png", size=(400, 300), box=(120, 100, 260, 170))

            import numpy as np

            # Without shadow: exact auto-trimmed aspect ratio & target width
            no_sh = smc.prepare_trimmed_watermark_png(
                raw_png, target_width=140, opacity=0.25, shadow=False, out_path=td_p / "no_sh.png"
            )
            with Image.open(no_sh) as im_no_sh:
                self.assertEqual(im_no_sh.mode, "RGBA")
                self.assertEqual(im_no_sh.width, 140)
                # Original non-transparent box is 141x71 (~2:1), NOT 400x300 (4:3)
                self.assertLessEqual(im_no_sh.height, 80)
                max_alpha = int(np.asarray(im_no_sh)[:, :, 3].max())
                self.assertGreaterEqual(max_alpha, 55)
                self.assertLessEqual(max_alpha, 72)

            # With soft shadow: canvas expands subtly for blur halo and includes dark shadow pixels
            with_sh = smc.prepare_trimmed_watermark_png(
                raw_png, target_width=140, opacity=0.25, shadow=True, out_path=td_p / "with_sh.png"
            )
            with Image.open(with_sh) as im_sh:
                self.assertEqual(im_sh.mode, "RGBA")
                self.assertGreater(im_sh.width, 140)
                self.assertGreater(im_sh.height, im_no_sh.height)
                arr = np.asarray(im_sh)
                dark_shadow_mask = (arr[:, :, 3] > 0) & (arr[:, :, 0] < 30) & (arr[:, :, 1] < 30) & (arr[:, :, 2] < 30)
                self.assertGreater(int(dark_shadow_mask.sum()), 50)

    def test_safe_zone_coordinates_9x16_and_16x9(self) -> None:
        self.assertEqual(smc.resolve_watermark_safe_coords("top_left", "9:16", is_text=False), ("44", "215"))
        self.assertEqual(smc.resolve_watermark_safe_coords("top_left", "9:16", is_text=True), ("44", "215"))
        self.assertEqual(smc.resolve_watermark_safe_coords("top_right", "9:16", is_text=False), ("W-w-44", "215"))
        self.assertEqual(smc.resolve_watermark_safe_coords("top_right", "9:16", is_text=True), ("w-tw-44", "215"))
        self.assertEqual(smc.resolve_watermark_safe_coords("top_right", "16:9", is_text=False), ("W-w-48", "40"))
        self.assertEqual(smc.resolve_watermark_safe_coords("top_right", "16:9", is_text=True), ("w-tw-48", "40"))

        for mo in ("zoom_in", "zoom_out", "pan_left", "pan_right"):
            kb = smc.build_smooth_ken_burns_filter(mo, num_frames=120, width=1280, height=720, fps=24)
            self.assertTrue(kb.startswith("scale=3840:-1:flags=bicubic,zoompan="))
            self.assertNotIn("sin(", kb)
            self.assertNotIn("cos(", kb)

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg required for real watermark overlay test")
    def test_apply_mode_watermark_png_text_fallback_and_noop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            wm_dir = td_p / "watermarks"
            wm_dir.mkdir()
            shutil.copy2(ROOT / "assets" / "watermarks" / "config.json", wm_dir / "config.json")

            mp4_9x16 = _make_solid_mp4(td_p / "in_9x16.mp4", 540, 960, dur=1.0)
            mp4_16x9 = _make_solid_mp4(td_p / "in_16x9.mp4", 640, 360, dur=1.0)

            # 1) Missing 05.png -> borderless text fallback (@mititamnan) at 9:16 top_right safe zone (w-tw-44, y=215)
            out_txt = td_p / "out_05_txt.mp4"
            res_txt = smc.apply_mode_watermark(mp4_9x16, out_txt, "05", watermarks_dir=wm_dir)
            self.assertTrue(res_txt["applied"])
            self.assertEqual(res_txt["kind"], "text_fallback")
            self.assertEqual(res_txt["fontsize"], 34)
            self.assertEqual((res_txt["x"], res_txt["y"]), ("w-tw-44", "215"))
            self.assertTrue(out_txt.is_file() and out_txt.stat().st_size > 1000)

            # 2) Drop 05.png -> Mode 05 switches automatically to PNG logo overlay at W-w-44, y=215
            _make_padded_logo_png(wm_dir / "05.png")
            out_png = td_p / "out_05_png.mp4"
            res_png = smc.apply_mode_watermark(mp4_9x16, out_png, "05", watermarks_dir=wm_dir)
            self.assertTrue(res_png["applied"])
            self.assertEqual(res_png["kind"], "png")
            self.assertEqual((res_png["x"], res_png["y"]), ("W-w-44", "215"))
            self.assertTrue(out_png.is_file() and out_png.stat().st_size > 1000)

            # 3) 16:9 mode 02 with 02.png -> top_right safe zone x=W-w-48, y=40
            _make_padded_logo_png(wm_dir / "02.png")
            out_16 = td_p / "out_02_16x9.mp4"
            res_16 = smc.apply_mode_watermark(mp4_16x9, out_16, "02", watermarks_dir=wm_dir)
            self.assertTrue(res_16["applied"])
            self.assertEqual(res_16["kind"], "png")
            self.assertEqual((res_16["x"], res_16["y"]), ("W-w-48", "40"))

            # 4) Mode 04 without 04.png and empty handle -> clean no-op
            out_noop = td_p / "out_04_noop.mp4"
            res_noop = smc.apply_mode_watermark(mp4_9x16, out_noop, "04", watermarks_dir=wm_dir)
            self.assertFalse(res_noop["applied"])
            self.assertEqual(res_noop["skipped_reason"], "no_logo_or_handle")
            self.assertTrue(out_noop.is_file())

    def test_anti_double_watermark_guard_for_engine_native_modes_08_11_and_12(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            dummy_mp4 = td_p / "clip.mp4"
            dummy_mp4.write_bytes(b"MP4DATA")

            for native_mode in ("08", "11", "12"):
                res_smc = smc.apply_mode_watermark(dummy_mp4, td_p / f"out_{native_mode}.mp4", native_mode)
                self.assertFalse(res_smc["applied"])
                self.assertEqual(res_smc["skipped_reason"], "engine_native_watermark")

            for native_mode in ("08", "11"):
                res_pd = pd.apply_branding_to_video(
                    dummy_mp4,
                    mode_code=native_mode,
                    episode_id=f"EP{native_mode}",
                    aspect_ratio="9:16",
                )
                self.assertEqual(res_pd["branding_type"], "watermark")
                self.assertFalse(res_pd["applied"])
                self.assertEqual(res_pd["skipped_reason"], "engine_native_watermark")

            # Explicit watermark_already_applied=True also prevents double watermarking for FFmpeg modes
            res_flag = pd.apply_branding_to_video(
                dummy_mp4,
                mode_code="09",
                episode_id="EP09",
                aspect_ratio="9:16",
                watermark_already_applied=True,
            )
            self.assertFalse(res_flag["applied"])
            self.assertEqual(res_flag["skipped_reason"], "engine_native_watermark")

    def test_mode08_loads_trimmed_08_png_and_bounces_dvd_style(self) -> None:
        if phr.sync_playwright is None:
            self.skipTest("playwright required for Mode 08 Canvas2D PNG watermark test")

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            wm_dir = td_p / "watermarks"
            wm_dir.mkdir()
            shutil.copy2(ROOT / "assets" / "watermarks" / "config.json", wm_dir / "config.json")

            # Fallback when 08.png is absent
            fb_payload = phr.load_mode08_watermark_payload(watermarks_dir=wm_dir)
            self.assertFalse(fb_payload["has_logo"])
            self.assertEqual(fb_payload["handle"], "@wureqphysics")
            self.assertAlmostEqual(fb_payload["opacity"], 0.45, places=2)
            self.assertEqual(fb_payload["scale_width"], 220)
            self.assertEqual(fb_payload["speed_px_s"], 96.0)

            # Drop 08.png -> payload includes auto-trimmed PNG data URI
            _make_padded_logo_png(wm_dir / "08.png", size=(360, 220), box=(80, 60, 280, 160))
            png_payload = phr.load_mode08_watermark_payload(watermarks_dir=wm_dir)
            self.assertTrue(png_payload["has_logo"])
            self.assertTrue(png_payload["logo_data_uri"].startswith("data:image/png;base64,"))
            self.assertGreater(png_payload["logo_width"], 0)
            self.assertGreater(png_payload["logo_height"], 0)

            html_file = ROOT / "engine" / "physics_arcade" / "index.html"
            with phr.sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
                page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
                page.goto(html_file.resolve().as_uri(), wait_until="load")
                boot = page.evaluate(
                    "(cfg) => window.initArcade(cfg)",
                    {
                        "mode": "escaping_rings_timer",
                        "seed": 42001,
                        "width": 1080,
                        "height": 1920,
                        "fps": 30,
                        "params": {},
                        "watermark": png_payload,
                    },
                )
                self.assertTrue(boot["ok"])
                loaded = page.evaluate("() => window.waitWatermarkReady()")
                self.assertTrue(loaded)
                st0 = page.evaluate("() => window.getWatermarkState()")
                self.assertTrue(st0["hasLogo"])
                self.assertTrue(st0["logoLoaded"])
                self.assertEqual(st0["kind"], "png")
                self.assertEqual(st0["w"], 220)
                self.assertAlmostEqual(st0["opacity"], 0.45, places=2)
                self.assertAlmostEqual(st0["speed"], 96.0, places=0)
                for _ in range(90):
                    page.evaluate("(d) => window.stepFrame(d)", 1.0 / 30.0)
                st1 = page.evaluate("() => window.getWatermarkState()")
                self.assertNotEqual((st0["x"], st0["y"]), (st1["x"], st1["y"]))
                jpg = page.evaluate("() => window.captureFrame(0.85)")
                self.assertTrue(jpg.startswith("data:image/jpeg;base64,"))
                browser.close()


if __name__ == "__main__":
    unittest.main()
