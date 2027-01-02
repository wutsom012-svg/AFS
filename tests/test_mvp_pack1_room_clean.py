"""Unit tests for MVP Pack 1: _fg_mask compositing, die-cut sprite hook, AI-slop removal, clean subtitles & FLUX guardrails."""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from engine.cutout_drama import scene_renderer as sr12
from engine.cutout_drama import visual_director as vd12


class TestMvpPack1RoomClean(unittest.TestCase):
    def test_layer_order_and_fg_mask_compositing_with_graceful_fallback(self) -> None:
        # 1) Canonical z-index stack in Python: bg < character_sprites < fg_mask < subtitles
        stack = sr12.STAGE_Z_INDEX_STACK
        self.assertLess(stack["bg"], stack["character_sprites"])
        self.assertLess(stack["character_sprites"], stack["fg_mask"])
        self.assertLess(stack["fg_mask"], stack["subtitles"])

        # 2) Pixel-level compositing order proof: bg (blue) -> char (green, clamped 10%-90%) -> fg_mask (red occluder)
        bg = Image.new("RGBA", (200, 100), (0, 0, 255, 255))
        char = Image.new("RGBA", (40, 60), (0, 255, 0, 255))
        fg_mask = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
        for y in range(60, 100):
            for x in range(0, 200):
                fg_mask.putpixel((x, y), (255, 0, 0, 255))

        # Place char at x=0 (outside 10% safe zone -> must clamp to x=20)
        comp = sr12.composite_scene_layers(bg, [(char, 0, 20)], fg_mask_img=fg_mask, apply_outline=False)
        # x=10, y=30 is outside safe zone -> pure blue BG
        self.assertEqual(comp.getpixel((10, 30))[:3], (0, 0, 255))
        # x=30, y=30 is inside character above counter -> green character
        self.assertEqual(comp.getpixel((30, 30))[:3], (0, 255, 0))
        # x=30, y=70 is where fg_mask occludes character -> red fg_mask on top!
        self.assertEqual(comp.getpixel((30, 70))[:3], (255, 0, 0))

        # 3) Graceful fallback when fg_mask is absent (None)
        comp_no_mask = sr12.composite_scene_layers(bg, [(char, 0, 20)], fg_mask_img=None, apply_outline=False)
        self.assertEqual(comp_no_mask.getpixel((30, 70))[:3], (0, 255, 0))

        # 4) Auto-discovery in ShotAssetCache.prepare_manifest (paired present vs absent)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bgs_dir = root / "backgrounds"
            bgs_dir.mkdir(parents=True)
            bg_with = bgs_dir / "uni_foodshop_wide.png"
            fg_with = bgs_dir / "uni_foodshop_wide_fg_mask.png"
            bg_without = bgs_dir / "plain_room.png"
            Image.new("RGB", (64, 36), (10, 20, 30)).save(bg_with)
            Image.new("RGBA", (64, 36), (255, 0, 0, 128)).save(fg_with)
            Image.new("RGB", (64, 36), (40, 50, 60)).save(bg_without)

            self.assertEqual(sr12.find_paired_fg_mask(bg_with), fg_with)
            self.assertIsNone(sr12.find_paired_fg_mask(bg_without))

            cache = sr12.ShotAssetCache(cache_dir=root / "_cache")
            manifest = {
                "backgrounds": [
                    {"id": "uni_foodshop_wide", "path": "backgrounds/uni_foodshop_wide.png"},
                    {"id": "plain_room", "path": "backgrounds/plain_room.png"},
                ],
                "props": [],
                "characters": [],
            }
            prepped = cache.prepare_manifest(manifest, root)
            by_id = {b["id"]: b for b in prepped["backgrounds"]}
            self.assertIn("fg_mask_path", by_id["uni_foodshop_wide"])
            self.assertTrue(by_id["uni_foodshop_wide"]["fg_mask_path"].endswith("uni_foodshop_wide_fg_mask.png"))
            self.assertNotIn("fg_mask_path", by_id["plain_room"])

    def test_template_html_layer_order_fg_mask_and_clean_subtitles(self) -> None:
        tpl = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")

        # DOM order: bg -> hero sprites -> fg_mask -> subtitles
        pos_bg = tpl.index('id="layer-bg"')
        pos_hero = tpl.index('id="layer-hero"')
        pos_fgm = tpl.index('id="layer-fg-mask"')
        pos_sub = tpl.index('id="subtitle-wrap"')
        self.assertLess(pos_bg, pos_hero)
        self.assertLess(pos_hero, pos_fgm)
        self.assertLess(pos_fgm, pos_sub)
        self.assertIn("fgMaskMap", tpl)
        self.assertIn('id="fg-mask-img"', tpl)

        # Clean LHOPLAY subtitle CSS: transparent background (NO black box), crisp white text + stroke/shadow
        sub_block_m = re.search(r"#subtitle-pill\s*\{([^}]+)\}", tpl)
        self.assertIsNotNone(sub_block_m)
        sub_css = sub_block_m.group(1)
        self.assertIn("background: transparent", sub_css)
        self.assertNotIn("rgba(18, 13, 10", sub_css)
        self.assertIn("border: none", sub_css)
        self.assertIn("color: #ffffff", sub_css)
        self.assertIn("-webkit-text-stroke", sub_css)
        self.assertIn("text-shadow:", sub_css)

        # Safe-zone bottom margin on #subtitle-wrap
        wrap_m = re.search(r"#subtitle-wrap\s*\{([^}]+)\}", tpl)
        self.assertIsNotNone(wrap_m)
        self.assertIn("bottom: 54px", wrap_m.group(1))

    def test_apply_diecut_outline_only_on_character_sprites_not_bg_or_fg_mask(self) -> None:
        calls = []

        def fake_outline(img: Image.Image) -> Image.Image:
            calls.append(img.size)
            out = img.copy()
            out.putpixel((0, 0), (255, 255, 255, 255))
            return out

        with tempfile.TemporaryDirectory() as td, mock.patch.object(sr12, "apply_diecut_outline", side_effect=fake_outline):
            root = Path(td)
            bg_p = root / "bg.png"
            fg_p = root / "bg_fg_mask.png"
            char_p = root / "pond.png"
            prop_p = root / "cup.png"
            for p in (bg_p, fg_p, char_p, prop_p):
                Image.new("RGBA", (32, 32), (10, 20, 30, 255)).save(p)

            cache = sr12.ShotAssetCache(cache_dir=root / "_cache")
            _ = cache.get_resized_bg(bg_p, size=(32, 32))
            _ = cache.get_resized_fg_mask(fg_p, size=(32, 32))
            _ = cache.get_resized_sprite(prop_p, max_height=32, is_character=False)
            self.assertEqual(len(calls), 0, "bg, fg_mask, and props must NEVER get die-cut outline")

            outlined = cache.get_resized_sprite(char_p, max_height=32, is_character=True)
            self.assertEqual(len(calls), 1, "character sprite MUST call apply_diecut_outline")
            self.assertEqual(outlined.getpixel((0, 0)), (255, 255, 255, 255))

            # Disk cache manifest path: characters get outlined, bg/fg_mask/props do not
            calls.clear()
            manifest = {
                "backgrounds": [{"id": "b1", "path": "bg.png"}],
                "props": [{"id": "p1", "path": "cup.png"}],
                "characters": [{"id": "pond", "emotions": {"neutral": "pond.png"}}],
            }
            prepped = cache.prepare_manifest(manifest, root)
            self.assertEqual(len(calls), 1)
            self.assertIn("ch_pond_", prepped["characters"][0]["emotions"]["neutral"])

    def test_ai_slop_disabled_in_python_and_template_html(self) -> None:
        tpl = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")

        # 1) #prop-badge-side disabled in CSS & JS
        badge_m = re.search(r"#prop-badge-side\s*\{([^}]+)\}", tpl)
        self.assertIsNotNone(badge_m)
        self.assertIn("display: none !important", badge_m.group(1))
        self.assertNotIn("dom.propBadgeSide.style.opacity = `${", tpl)

        # 2) No 100% placeholder fallback in template.html
        self.assertNotIn("dispVal || '100%'", tpl)
        self.assertNotIn("to: '100',\n        unit: '%'", tpl)

        # 3) Floating belly/mid-screen prop overlays disabled in template.html
        self.assertNotIn("pEl.style.bottom = '155px'", tpl)
        self.assertNotIn("pEl.style.bottom = '160px'", tpl)

        # 4) Python visual_director & scene_renderer reject prop_badge_side and 100% placeholder stat cards
        self.assertTrue(vd12.DISABLE_PROP_BADGE_SIDE_OVERLAY)
        self.assertTrue(vd12.DISABLE_FLOATING_PROP_OVERLAYS)
        self.assertTrue(vd12.is_placeholder_stat_card({"label": "x", "from": "0", "to": "100", "unit": "%"}))
        self.assertTrue(vd12.is_placeholder_stat_card({"label": "x", "value": "100%"}))
        self.assertFalse(vd12.is_placeholder_stat_card({"label": "ยอดขาย", "value": "140 ชุด"}))

        shot = {
            "shot_id": "ch01_s01",
            "template": "prop_closeup",
            "visual_preset": "prop_badge_side",
            "start_sec": 0.0,
            "end_sec": 12.0,
            "duration_sec": 12.0,
            "characters": [{"id": "pond_student", "slot": "center"}],
            "props": ["blender_cup"],
            "stat_card": {"label": "placeholder", "from": "0", "to": "100", "unit": "%"},
            "dynamic_bg": "flux_broll_ch01_s01",
        }
        beats = vd12.build_anti_ppt_visual_beats(shot, camera_pace_sec=4.0)
        self.assertTrue(beats)
        for b in beats:
            self.assertNotEqual(b["visual_preset"], "prop_badge_side")
            self.assertNotIn("prop_id", b)

        payload = sr12.prepare_stage_chapter_payload({"chapter_id": 1, "title": "t", "shots": [shot]})
        norm_sh = payload["shots"][0]
        self.assertNotEqual(norm_sh.get("visual_preset"), "prop_badge_side")
        self.assertNotIn("stat_card", norm_sh)
        self.assertNotIn("dynamic_bg", norm_sh)
        self.assertTrue(norm_sh.get("disable_prop_badge_side"))
        self.assertTrue(norm_sh.get("disable_floating_props"))

    def test_flux_human_face_and_chinese_sign_guardrails(self) -> None:
        raw = "smiling woman face and Chinese neon sign 奶茶店 behind pond_student holding cup ข้อความไทย"
        safe = vd12.build_safe_flux_broll_prompt(raw)
        low = safe.lower()
        for banned in ("woman", "smiling", "pond_student", "neon sign", "奶茶店", "no chinese signs", "no asian signage", "no letters", "no text"):
            self.assertNotIn(banned, low)
        self.assertNotRegex(safe, r"[\u0E00-\u0E7F\u3000-\u9FFF]")
        self.assertIn("unbranded blank-surface", low)
        self.assertIn("clean blank walls", low)

        # Hydrated FLUX B-roll must NEVER populate dynamic_bg behind cutout characters and uses _v2_<hash>
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plan = {
                "director_meta": {"flux_insert_budget": 1},
                "shots": {
                    "ch01_s01": {
                        "visual_preset": "flux_insert",
                        "flux_prompt": "close up of blender cup on wooden counter",
                    }
                },
            }
            bible = {"chapters": [{"chapter_id": 1, "shots": [{"shot_id": "ch01_s01", "bg": "uni_foodshop"}]}]}
            manifest = {"backgrounds": []}

            def fake_cf(prompt: str, dest: Path, target_size=(1280, 720)) -> bool:
                Image.new("RGB", target_size, (50, 60, 70)).save(dest, format="JPEG")
                return True

            ids = vd12.hydrate_flux_insert_broll(
                plan, bible, manifest, root, output_dir=root, flux_budget=1, cf_generate_fn=fake_cf
            )
            self.assertEqual(len(ids), 1)
            self.assertTrue(ids[0].startswith("flux_broll_ch01_s01_v2_"))
            self.assertEqual(plan["shots"]["ch01_s01"].get("flux_broll_id"), ids[0])
            self.assertNotIn("dynamic_bg", plan["shots"]["ch01_s01"])

        # template.html also guards dynamic_bg against flux_broll_*
        tpl = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertIn("!rawDynBg.startsWith('flux_broll_')", tpl)


if __name__ == "__main__":
    unittest.main()
