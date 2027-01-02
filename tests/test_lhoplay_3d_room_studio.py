"""Unit tests for the LHOPLAY Soft 2.5D 3D Room Studio (`tools/room_studio/` + `scripts/render_3d_room.py`)."""
from __future__ import annotations

import base64
import io
import tempfile
import types
import unittest
from pathlib import Path

from PIL import Image

from engine.cutout_drama import scene_renderer as sr12
from scripts import render_3d_room as r3d


def _make_png_data_url(size=(64, 36), rgba=(240, 220, 190, 255)) -> str:
    buf = io.BytesIO()
    Image.new("RGBA", size, rgba).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class TestLhoplay3dRoomStudio(unittest.TestCase):
    def test_room_studio_files_and_lhoplay_soft_toon_architecture(self) -> None:
        index_html = (r3d.ROOM_STUDIO_DIR / "index.html").read_text(encoding="utf-8")
        engine_js = (r3d.ROOM_STUDIO_DIR / "lhoplay_room_engine.js").read_text(encoding="utf-8")
        recipes_js = (r3d.ROOM_STUDIO_DIR / "recipes.js").read_text(encoding="utf-8")

        # Built-in rooms & 4 locked camera angles + 3 lighting presets
        rooms = r3d.list_available_rooms()
        self.assertIn("uni_foodshop", rooms)
        self.assertIn("uni_dorm", rooms)
        for angle in ("wide", "ots_left", "ots_right", "45deg"):
            self.assertIn(angle, recipes_js)
            self.assertIn(angle, index_html)
        for mood in ("day", "warm_evening", "night"):
            self.assertIn(mood, recipes_js)
            self.assertIn(mood, index_html)

        # Soft LHOPLAY toon shading + rounded furniture + clean dark-brown outlines + exact transparent _fg_mask pass
        self.assertIn("createSoftToonGradientMap", engine_js)
        self.assertIn("MeshToonMaterial", engine_js)
        self.assertIn("createRoundedBoxGeometry", engine_js)
        self.assertIn("THREE.BackSide", engine_js)
        self.assertIn("setClearColor(0x000000, 0)", engine_js)
        self.assertIn("this.bgGroup.visible = false", engine_js)
        self.assertIn("window.__LHOPLAY_ROOM_STUDIO__", index_html)

    def test_output_filenames_match_scene_renderer_fg_mask_discovery(self) -> None:
        bg_name, fg_name = r3d.build_output_filenames("uni_foodshop", "wide", lighting="day")
        self.assertEqual(bg_name, "uni_foodshop_wide.png")
        self.assertEqual(fg_name, "uni_foodshop_wide_fg_mask.png")

        bg_night, fg_night = r3d.build_output_filenames("uni_foodshop", "45deg", lighting="night")
        self.assertEqual(bg_night, "uni_foodshop_45deg_night.png")
        self.assertEqual(fg_night, "uni_foodshop_45deg_night_fg_mask.png")

    def test_headless_exporter_writes_validated_pairs_auto_discovered_by_mode12(self) -> None:
        bg_url = _make_png_data_url((64, 36), (240, 225, 200, 255))
        fg_url = _make_png_data_url((64, 36), (180, 120, 80, 0))  # transparent RGBA mask

        class _FakePage:
            def goto(self, url, **kwargs):
                self.url = url

            def wait_for_function(self, expr, **kwargs):
                return True

            def evaluate(self, script, arg):
                room_id, angle_id, lighting, w, h = arg
                return {
                    "roomId": room_id,
                    "angleId": angle_id,
                    "lighting": lighting,
                    "width": w,
                    "height": h,
                    "fullPng": bg_url,
                    "fgMaskPng": fg_url,
                }

        class _FakeBrowser:
            def new_page(self, **kwargs):
                return _FakePage()

            def close(self):
                return None

        class _FakePlaywrightCtx:
            def __enter__(self):
                self.chromium = types.SimpleNamespace(launch=lambda **kwargs: _FakeBrowser())
                return self

            def __exit__(self, *exc):
                return False

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            exported = r3d.render_room_headless(
                "uni_foodshop",
                out_dir,
                angles=("wide", "ots_left", "ots_right", "45deg"),
                lighting="warm_evening",
                width=64,
                height=36,
                playwright_factory=lambda: _FakePlaywrightCtx(),
            )
            self.assertEqual(len(exported), 4)
            for rec in exported:
                bg_p = Path(rec["bg"])
                fg_p = Path(rec["fg_mask"])
                self.assertTrue(bg_p.is_file())
                self.assertTrue(fg_p.is_file())
                self.assertEqual(sr12.find_paired_fg_mask(bg_p), fg_p)
                self.assertEqual(rec["fg_alpha_min"], 0)


if __name__ == "__main__":
    unittest.main()
