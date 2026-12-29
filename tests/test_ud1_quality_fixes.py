# -*- coding: utf-8 -*-
"""Regression unit tests for TIPITAKA-UD1.1 quality fixes (100% offline/mocked)."""
from __future__ import annotations

import base64
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audio_mastering as am  # noqa: E402
import audiobook_qc_agent as qc_ag  # noqa: E402
import auto_highlight_cutter as ahc  # noqa: E402
import auto_seo_pack as seo  # noqa: E402
import auto_thumbnail_engine as ate  # noqa: E402
import dharma_pure_60s_engine as pure_eng  # noqa: E402
import gemini_client as gc  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate as qg  # noqa: E402
import tripitaka_audiobook_engine as ab  # noqa: E402


def _mock_resp(status_code: int = 200, payload: dict | None = None, text: str = ""):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.text = text or (json.dumps(payload, ensure_ascii=False) if payload is not None else "")
    resp.json.return_value = payload if payload is not None else {}
    return resp


def _mock_proc(returncode: int = 0, stdout: str = "", stderr: str = ""):
    proc = mock.MagicMock()
    proc.returncode = returncode
    proc.stdout = stdout
    proc.stderr = stderr
    return proc


def _png_bytes(size: tuple[int, int] = (320, 180), color: tuple[int, int, int] = (50, 80, 130)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_sharp_image(size: tuple[int, int] = (240, 135)) -> Image.Image:
    im = Image.new("RGB", size, (10, 10, 10))
    dr = ImageDraw.Draw(im)
    step = 12
    for y in range(0, size[1], step):
        for x in range(0, size[0], step):
            if ((x // step) + (y // step)) % 2 == 0:
                dr.rectangle((x, y, x + step - 1, y + step - 1), fill=(250, 250, 250))
    return im


class TestJsonLeakSanitizer(unittest.TestCase):
    def test_extract_and_sanitize_json_leak_variants(self) -> None:
        prose = "ครั้งหนึ่งพระผู้มีพระภาคประทับอยู่ ณ เมืองอุรุเวลา ริมฝั่งแม่น้ำเนรัญชรา\n\nเมื่อครบเจ็ดวันทรงออกจากสมาธิ"
        cases = [
            ("json_dict", json.dumps({"story": prose}, ensure_ascii=False)),
            ("fenced_json", "```json\n" + json.dumps({"story": prose}, ensure_ascii=False) + "\n```"),
            ("double_encoded", json.dumps(json.dumps({"story": prose}, ensure_ascii=False), ensure_ascii=False)),
            ("truncated_open_json", '{"story": "ครั้งหนึ่งพระผู้มีพระภาคประทับอยู่ ณ เมืองอุรุเวลา ริมฝั่งแม่น้ำเนรัญชรา\\n\\nเมื่อครบเจ็ดวันทรงออกจากสมาธิ'),
            ("naked_key_prefix", '"story": "ครั้งหนึ่งพระผู้มีพระภาคประทับอยู่ ณ เมืองอุรุเวลา ริมฝั่งแม่น้ำเนรัญชรา\\n\\nเมื่อครบเจ็ดวันทรงออกจากสมาธิ"'),
        ]
        for label, raw in cases:
            with self.subTest(case=label):
                out = ab.sanitize_narration_for_tts_and_srt(raw)
                self.assertIn("ครั้งหนึ่งพระผู้มีพระภาค", out)
                self.assertIn("เมื่อครบเจ็ดวันทรงออกจากสมาธิ", out)
                self.assertNotIn('"story"', out)
                self.assertNotIn("```", out)
                self.assertFalse(out.startswith("{"))
                self.assertFalse(out.endswith("}"))

    def test_preserves_legitimate_thai_quotes_in_normal_prose(self) -> None:
        normal = 'พระองค์ทรงเปล่งอุทานว่า "เมื่อธรรมทั้งหลายปรากฏแก่พราหมณ์ผู้เพ่งอยู่" แล้วทรงนิ่งสงบ'
        self.assertEqual(ab.extract_text_from_json_leak(normal), normal)
        self.assertEqual(ab.sanitize_narration_for_tts_and_srt(normal), normal)

    def test_grounded_storytelling_passes_none_mime_and_sanitizes_json_output(self) -> None:
        seen_kwargs: dict = {}
        body = "ครั้งหนึ่งพระผู้มีพระภาคประทับอยู่ ณ เมืองอุรุเวลา ริมฝั่งแม่น้ำเนรัญชรา ใต้ต้นโพธิ์ " * 6
        leaked = json.dumps({"story": body}, ensure_ascii=False)

        def fake_rot(_prompt, **kwargs):
            seen_kwargs.update(kwargs)
            ok_v, val, err = kwargs["validator"](leaked)
            self.assertTrue(ok_v, msg=f"validator rejected sanitized JSON: {err}")
            return leaked, {"ok": True, "value": val, "model": "mock-gemini"}

        with (
            mock.patch.object(pure_eng, "_get_gemini_keys", return_value=["AIzaFreeTest1"]),
            mock.patch.object(gc, "generate_content_with_rotation", side_effect=fake_rot),
        ):
            story, ok = ab._build_grounded_sutta_storytelling(
                "So I have heard. At one time the Buddha stayed at Uruvela.",
                "ud1.1",
                "Upon Awakening (1st)",
                "Paṭhamabodhisutta",
                "",
                pure_eng,
            )

        self.assertTrue(ok)
        self.assertIn("response_mime_type", seen_kwargs)
        self.assertIsNone(seen_kwargs["response_mime_type"])
        self.assertNotIn('"story"', story)
        self.assertNotIn("{", story)
        self.assertNotIn("}", story)
        self.assertIn("อุรุเวลา", story)


class TestAutoSeoAndHighlight404Fallback(unittest.TestCase):
    def test_auto_seo_recovers_from_404_to_flash_lite(self) -> None:
        seo_json = {
            "youtube": {
                "titles": ["ปฐมโพธิสูตร ปฏิจจสมุปบาท", "ธรรมที่ปรากฏใต้ต้นโพธิ์", "จุดเริ่มต้นแห่งการตรัสรู้"],
                "description_intro": "เล่าเรื่องพระไตรปิฎกเข้าใจง่าย\nอ้างอิงตรงจากพระสูตรต้นฉบับ",
                "timestamps": ["00:00 เปิดเรื่อง", "01:00 ปฏิจจสมุปบาท"],
                "reference": "UD1.1",
                "hashtags": ["#พระไตรปิฎก", "#ธรรมะ", "#SuttaCentral", "#พุทธศาสนา", "#สารคดีธรรมะ"],
                "pinned_comment": "ชอบข้อคิดช่วงไหนครับ",
            },
            "tiktok": {"caption": "ฟังจบแล้วใจนิ่งขึ้น", "hashtags": ["#ธรรมะ", "#พระไตรปิฎก", "#ข้อคิด", "#คลิปสั้น", "#สติ"]},
            "facebook": {"caption": "ชวนฟังปฐมโพธิสูตร", "hashtags": ["#ธรรมะ", "#พระไตรปิฎก", "#ปัญญา", "#พุทธพจน์", "#แชร์ต่อ"]},
        }
        calls: list[str] = []

        def fake_post(url, **_kwargs):
            calls.append(url)
            if "gemini-2.5-flash" in url or "gemini-3.8-flash" in url or "gemini-4-helium" in url:
                return _mock_resp(404, text="model not found")
            if "gemini-3.1-flash-lite" in url:
                return _mock_resp(
                    200,
                    {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(seo_json, ensure_ascii=False)}]}}]},
                )
            return _mock_resp(404, text="unexpected model")

        with tempfile.TemporaryDirectory() as td, mock.patch("gemini_client.requests.post", side_effect=fake_post):
            res = seo.generate_seo_pack(
                "TIPITAKA-UD1.1",
                "พระไตรปิฎก EP.1 (UD1.1) — Upon Awakening (1st)",
                Path(td),
                mode="02",
                model="gemini-2.5-flash",
                keys=["AIzaFreeSeo1"],
            )

        self.assertFalse(res["used_fallback"])
        self.assertEqual(res["meta"]["source"], "gemini:gemini-3.1-flash-lite")
        self.assertTrue(any("gemini-2.5-flash" in u for u in calls))
        self.assertTrue(any("gemini-3.1-flash-lite" in u for u in calls))

    def test_auto_highlight_cutter_recovers_from_404_to_flash_lite(self) -> None:
        srt = (
            "1\n00:00:00,000 --> 00:00:25,000\nเปิดเรื่อง\n\n"
            "2\n00:00:25,000 --> 00:01:20,000\nจุดสำคัญของปฏิจจสมุปบาท\n"
        )
        hl_json = {"start_sec": 20.0, "end_sec": 65.0, "hook_text": "ความจริงใต้ต้นโพธิ์", "cta_text": "ดูตอนเต็ม", "reason": "ช่วงพีค"}

        def fake_post(url, **_kwargs):
            if "gemini-2.5-flash" in url or "gemini-3.8-flash" in url or "gemini-4-helium" in url:
                return _mock_resp(404, text="model not found")
            return _mock_resp(
                200,
                {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(hl_json, ensure_ascii=False)}]}}]},
            )

        with mock.patch("gemini_client.requests.post", side_effect=fake_post):
            hl = ahc.select_highlight_segment(
                srt_text=srt,
                mode="02",
                title="ปฐมโพธิสูตร",
                total_duration=95.0,
                keys=["AIzaFreeHl1"],
                model="gemini-2.5-flash",
            )

        self.assertEqual(hl["source"], "gemini:gemini-3.1-flash-lite")
        self.assertEqual(hl["start_sec"], 20.0)


class TestCleanCoversAndThaiOnlyHeadlines(unittest.TestCase):
    def test_resolve_cover_prefers_sharpest_raw_scene_and_blocks_burned_subs(self) -> None:
        sharp = _make_sharp_image()
        blurry = sharp.filter(ImageFilter.GaussianBlur(radius=8))

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            subs_dir = td_p / "_subs"
            subs_dir.mkdir()
            sub_png = subs_dir / "sub_0001.png"
            sharp.save(sub_png, format="PNG")
            vig_png = td_p / "_vignette.png"
            sharp.save(vig_png, format="PNG")
            thumb_jpg = td_p / "ep_thumb.jpg"
            sharp.save(thumb_jpg, format="JPEG")
            raw_blur = td_p / "shot_01.jpg"
            raw_sharp = td_p / "shot_02.jpg"
            blurry.save(raw_blur, format="JPEG", quality=92)
            sharp.save(raw_sharp, format="JPEG", quality=92)
            video_p = td_p / "burned.mp4"
            video_p.write_bytes(b"fake-burned-mp4")

            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("auto_thumbnail_engine.extract_sharpest_frame") as m_extract,
            ):
                chosen, src = ate.resolve_cover_image(
                    "02",
                    "TIPITAKA-UD1.1",
                    video_path=video_p,
                    raw_scene_images=[sub_png, vig_png, thumb_jpg, raw_blur, raw_sharp],
                    has_burned_subtitles=True,
                    covers_dir=td_p / "covers",
                    work_dir=td_p / "work",
                )
            self.assertEqual(src, "raw_scene_image")
            self.assertIsNotNone(chosen)
            self.assertGreater(ate.compute_sharpness_score(chosen), ate.compute_sharpness_score(blurry) * 2.0)
            m_extract.assert_not_called()

            # Even when raw_scene_images is empty, burned subtitles must forbid extracting video frames
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("auto_thumbnail_engine.extract_sharpest_frame") as m_extract2,
            ):
                chosen_none, src_none = ate.resolve_cover_image(
                    "02",
                    "TIPITAKA-UD1.1",
                    video_path=video_p,
                    raw_scene_images=[],
                    has_burned_subtitles=True,
                    covers_dir=td_p / "covers",
                    work_dir=td_p / "work2",
                )
            self.assertIsNone(chosen_none)
            self.assertEqual(src_none, "fallback_gradient")
            m_extract2.assert_not_called()

    def test_mode_02_paid_cover_16_9_only_and_delivery_guards_sub_bleed(self) -> None:
        raw_png = _png_bytes((640, 360), (45, 70, 110))
        paid_resp = _mock_resp(
            200,
            {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(raw_png).decode("ascii")}}]}}]},
        )
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            with (
                mock.patch.dict(os.environ, {"USE_PAID_IMAGE": "true", "GEMINI_IMAGE_PAID_KEY": "paid_k_02"}, clear=True),
                mock.patch("auto_thumbnail_engine.requests.post", return_value=paid_resp) as m_post,
            ):
                p16, s16 = ate.resolve_cover_image("02", "UD1.1", title="พระไตรปิฎก EP.1 (UD1.1) — Upon Awakening (1st)", covers_dir=td_p / "c", work_dir=td_p / "w1", size=(1280, 720))
                self.assertEqual(s16, "paid_api")
                self.assertIsNotNone(p16)
                m_post.assert_called_once()
                self.assertIn("key=paid_k_02", m_post.call_args.args[0])
                p9, s9 = ate.resolve_cover_image("02", "UD1.1", covers_dir=td_p / "c", work_dir=td_p / "w2", size=(1080, 1920))
                self.assertIsNone(p9)
                self.assertEqual(s9, "fallback_gradient")
                m_post.assert_called_once()

            # Verify production_delivery passes has_burned_subtitles=True, video_path=None, and raw_scene_images
            mp4 = td_p / "tripitaka.mp4"
            srt = td_p / "tripitaka.srt"
            shot = td_p / "shot_01.jpg"
            mp4.write_bytes(b"MP4")
            srt.write_text("1\n00:00:00,000 --> 00:00:05,000\nสวัสดี\n", encoding="utf-8")
            Image.new("RGB", (640, 360), (90, 100, 120)).save(shot, format="JPEG")
            qc_ok = qg.QCResult(passed=True, issues=[], metrics={}, telegram_summary="✅ QC PASS")
            seen_thumb: dict = {}
            seen_brand: dict = {}

            def fake_brand(_v, **kw):
                seen_brand.update(kw)
                return {"branding_type": "intro_outro", "applied": True, "cover_source": "raw_scene_image", "cover_path": ""}

            def fake_thumb(_m, ep, _h, out_d, **kw):
                seen_thumb.update(kw)
                p = Path(out_d) / f"{ep}_thumb.jpg"
                p.write_bytes(b"JPG")
                return {"thumb_path": p, "cover_source": "raw_scene_image"}

            def fake_seo(ep, _t, out_d, **_kw):
                cp = Path(out_d) / f"{ep}_caption.txt"
                mp = Path(out_d) / f"{ep}_meta.json"
                cp.write_text("ok", encoding="utf-8")
                mp.write_text("{}", encoding="utf-8")
                return {"caption_path": cp, "meta_path": mp, "used_fallback": False, "meta": {"youtube": {"titles": ["ปฏิจจสมุปบาท จุดเริ่มต้น การตรัสรู้"]}}}

            def fake_hl(_v, _s, out_d, *, episode, mode, **_kw):
                sp = Path(out_d) / f"{episode}_SHORT.mp4"
                sp.write_bytes(b"SHORT")
                return {"skipped": False, "output_path": sp, "mode": mode}

            with (
                mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "true", "GEMINI_IMAGE_PAID_KEY": "", "PAID_IMAGE_API_KEY": ""}, clear=False),
                mock.patch("production_delivery.apply_branding_to_video", side_effect=fake_brand),
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.0, "bgm_used": False, "linear_loudnorm": True}),
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", side_effect=fake_seo),
                mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", side_effect=fake_thumb),
                mock.patch("production_delivery.auto_highlight_cutter.cut_highlight_short", side_effect=fake_hl),
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 160)),
            ):
                pd.run_delivery_production_suite(
                    mp4,
                    mode="02",
                    episode_id="TIPITAKA-UD1.1",
                    title="พระไตรปิฎก EP.1 (UD1.1) — Upon Awakening (1st)",
                    aspect_ratio="16:9",
                    srt_path=srt,
                    output_dir=td_p / "out",
                    raw_scene_images=[shot],
                )

            self.assertTrue(seen_brand["has_burned_subtitles"])
            self.assertEqual(seen_brand["raw_scene_images"], [shot])
            self.assertTrue(seen_thumb["has_burned_subtitles"])
            self.assertIsNone(seen_thumb["video_path"])
            self.assertEqual(seen_thumb["raw_scene_images"], [shot])
            self.assertEqual(seen_thumb["fallback_headline"], "ปฏิจจสมุปบาท จุดเริ่มต้น การตรัสรู้")

    def test_thai_only_cover_headline_cases(self) -> None:
        h1 = ate.compact_thai_headline("พระไตรปิฎก EP.1 (UD1.1) — Upon Awakening (1st)", mode="02")
        self.assertNotRegex(h1, r"[A-Za-z]")
        self.assertNotIn("UD1.1", h1)
        self.assertNotIn("Upon", h1)
        self.assertNotIn("EP.1", h1)
        self.assertTrue(1 <= len(h1.split()) <= 3, f"Expected 1-3 words, got: {h1!r}")
        self.assertLessEqual(len(h1), 18)

        h2 = ate.compact_thai_headline(
            "พระไตรปิฎก EP.1 (UD1.1) — ปฐมโพธิสูตร การตรัสรู้ ใต้ ต้นโพธิ์ ของ พระพุทธเจ้า",
            mode="02",
        )
        self.assertNotRegex(h2, r"[A-Za-z]")
        self.assertNotIn("UD1.1", h2)
        self.assertEqual(h2, "ปฐมโพธิสูตร")
        self.assertTrue(1 <= len(h2.split()) <= 3)
        self.assertLessEqual(len(h2), 18)

        h3 = ate.compact_thai_headline(
            "พระไตรปิฎก EP.1 (UD1.1) — Upon Awakening (1st)",
            mode="02",
            fallback_text="ปฏิจจสมุปบาท จุดเริ่มต้น การตรัสรู้",
        )
        self.assertEqual(h3, "ปฏิจจสมุปบาท")
        self.assertTrue(1 <= len(h3.split()) <= 3)
        self.assertLessEqual(len(h3), 18)

        # Thai-adjacent numbers preserved while English ordinals removed
        h4 = ate.compact_thai_headline("โพธิสูตรที่ 1 (1st)", mode="02")
        self.assertEqual(h4, "โพธิสูตรที่ 1")


class TestStyleIsolation(unittest.TestCase):
    def test_mode_01_keeps_oil_painting_and_mode_03_uses_documentary_style(self) -> None:
        self.assertIn("oil pastel and oil painting illustration", ab.LUKTHAM_NATURE_STYLE_PREFIX.lower())

        trip_pre = ab.TRIPITAKA_STYLE_PREFIX.lower()
        self.assertIn("cinematic ultra-detailed atmospheric realism", trip_pre)
        self.assertIn("deep teal and emerald twilight sky", trip_pre)
        self.assertIn("no wax crayon", trip_pre)
        self.assertIn("no oil pastel", trip_pre)

        hist_pre = ab.HISTORY_STYLE_PREFIX.lower()
        self.assertIn("cinematic historical documentary realism", hist_pre)
        self.assertIn("35mm film photography aesthetic", hist_pre)
        self.assertIn("dramatic chiaroscuro lighting", hist_pre)
        self.assertIn("no oil pastel", hist_pre)
        self.assertIn("no wax crayon", hist_pre)
        self.assertIn("no cartoon", hist_pre)
        self.assertNotIn("oil painting", hist_pre)

        # Mode 03 zero-LLM planner
        with mock.patch.dict(os.environ, {"SOURCE_MODE": "PROMPT_HISTORY"}, clear=False):
            hist_zero = ab._plan_visual_prompts_zero_llm(2, is_landscape=True, is_luktham_nature=False)
        for p in hist_zero:
            low = p.lower()
            self.assertIn("cinematic historical documentary realism", low)
            self.assertIn("35mm film photography aesthetic", low)
            self.assertNotIn("oil painting", low)

        # Mode 03 scene-matched planner
        def fake_rot(_prompt, **kwargs):
            val = ["grand ancient Ayutthaya brick temple harbor at dusk", "historic trade galleon crossing misty ocean"]
            return "", {"ok": True, "value": val, "model": "mock"}

        with (
            mock.patch.object(pure_eng, "_get_gemini_keys", return_value=["AIzaFake"]),
            mock.patch.object(gc, "generate_content_with_rotation", side_effect=fake_rot),
        ):
            hist_prompts = ab._v126_plan_scene_matched_prompts(
                ["ท่าเรือกรุงศรีอยุธยา", "เรือสำเภาโบราณ"],
                [10.0, 10.0],
                2,
                pure_eng,
                is_landscape=True,
                is_book=False,
                is_luktham_nature=False,
                visual_profile="HISTORY",
            )
            en_prompts = ab._v126_plan_scene_matched_prompts(
                ["A peaceful morning coffee walk", "Quiet conversation in the park"],
                [10.0, 10.0],
                2,
                pure_eng,
                is_landscape=True,
                is_book=False,
                is_luktham_nature=False,
                visual_profile="ENGLISH_DIALOGUE",
            )
            mode02_prompts = ab._v126_plan_scene_matched_prompts(
                ["ริมฝั่งแม่น้ำเนรัญชรา", "พระพุทธเจ้าประทับ ณ อุรุเวลา"],
                [10.0, 10.0],
                2,
                pure_eng,
                is_landscape=True,
                is_book=False,
                is_luktham_nature=False,
            )
            mode02_monk_prompts = ab._v126_plan_scene_matched_prompts(
                ["พระสงฆ์นั่งสมาธิใต้ต้นโพธิ์", "รุ่งอรุณเหนือแม่น้ำ"],
                [10.0, 10.0],
                2,
                pure_eng,
                is_landscape=True,
                is_book=False,
                is_luktham_nature=False,
            )

        for hp in hist_prompts:
            low = hp.lower()
            self.assertIn("cinematic historical documentary realism", low)
            self.assertIn("35mm film photography aesthetic", low)
            self.assertNotIn("oil painting", low)
        for ep in en_prompts:
            low = ep.lower()
            self.assertIn("editorial watercolor and gouache", low)
            self.assertNotIn("oil pastel and oil painting", low)
        for mp in mode02_prompts:
            low = mp.lower()
            self.assertIn("cinematic ultra-detailed atmospheric realism", low)
            self.assertIn("lush full emerald-green leafy bodhi tree canopy", low)
            self.assertIn("glowing golden full moon", low)
            self.assertNotIn("saffron-ochre traditional robes", low)
            self.assertNotIn("flat hand-drawn pastel wax crayon", low)
            self.assertNotIn("oil pastel and oil painting illustration", low)

        # Verify monk-containing prompt uses centered full-body saffron-ochre framing
        monk_suffix = ab._build_mode02_style_suffix("distant meditating monk beneath Bodhi tree", "wide 16:9")
        self.assertIn("tiny distant full-body meditating figure", monk_suffix)
        self.assertIn("saffron-ochre traditional robes", monk_suffix)
        self.assertIn("well above the bottom edge", monk_suffix)
        self.assertTrue(mode02_monk_prompts)

        # Mode 03 Vision QC rubric & repair prefix
        with tempfile.TemporaryDirectory() as td:
            shot_p = Path(td) / "s1.jpg"
            Image.new("RGB", (640, 360), (80, 70, 60)).save(shot_p, format="JPEG")
            seen_rubrics: list[str] = []
            seen_repairs: list[str] = []

            def fake_qc(parts=None, **_kw):
                seen_rubrics.append(str((parts or [{}])[0].get("text") or ""))
                if len(seen_rubrics) == 1:
                    return "", {"ok": True, "value": [{"shot": 1, "reason": "style mismatch", "fix_prompt": "stone fortress at sunset"}], "model": "mock"}
                return "", {"ok": True, "value": [], "model": "mock"}

            class FakeSMC:
                def generate_flux_image_failfast(self, prompt, out_p, size, *_a):
                    seen_repairs.append(str(prompt))
                    Image.new("RGB", size, (80, 70, 60)).save(out_p, format="JPEG")
                    return True

            with mock.patch.object(qc_ag, "generate_content_with_rotation", side_effect=fake_qc):
                qc_ag.qc_and_repair_shots_vision(
                    [shot_p], ["ประวัติศาสตร์"], "wide 16:9", "fallback", is_book=False, width=1280, height=720,
                    keys=["AIzaFake"], smc=FakeSMC(), max_rounds=2, qc_profile="HISTORY",
                )
            self.assertIn("cinematic historical documentary realism", seen_rubrics[0].lower())
            self.assertIn("no oil pastel", seen_rubrics[0].lower())
            self.assertIn("cinematic historical documentary realism", seen_repairs[0].lower())
            self.assertNotIn("oil painting", seen_repairs[0].lower())


class TestSoftBgmAndNonPumpingMastering(unittest.TestCase):
    def test_mode_02_default_bgm_volume_and_non_pumping_filters(self) -> None:
        with mock.patch.dict(os.environ, {"SOURCE_MODE": "SUTTACENTRAL_VERBATIM"}, clear=True):
            cfg = ab.resolve_runtime_cfg([])
        self.assertGreaterEqual(cfg["bgm_volume"], 0.07)
        self.assertLessEqual(cfg["bgm_volume"], 0.09)
        self.assertEqual(cfg["bgm_volume"], 0.08)

        fc = am.build_ducking_and_master_filter(duration_sec=120.0, bgm_volume=am.get_default_bgm_volume("02"))
        self.assertIn("volume=0.080", fc)
        self.assertIn("afade=t=in:", fc)
        self.assertIn("afade=t=out:", fc)
        self.assertIn("sidechaincompress=", fc)
        self.assertIn("release=600.0", fc)
        self.assertIn("alimiter=", fc)
        # loudnorm must run on voice stream BEFORE amix
        self.assertLess(fc.index("loudnorm="), fc.index("amix="))

    def test_two_pass_linear_loudnorm_for_premixed_audio(self) -> None:
        sample_stats = json.dumps(
            {
                "input_i": "-17.20",
                "input_tp": "-2.10",
                "input_lra": "8.40",
                "input_thresh": "-27.50",
                "target_offset": "0.35",
            }
        )
        calls: list[list[str]] = []

        def fake_run(cmd, **_kwargs):
            calls.append(cmd)
            if "-f" in cmd and "null" in cmd:
                return _mock_proc(0, stderr=f"[Parsed_loudnorm_0] {sample_stats}")
            return _mock_proc(0)

        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "premixed.mp4"
            out = Path(td) / "mastered.mp4"
            inp.write_bytes(b"mp4")
            with mock.patch("audio_mastering.subprocess.run", side_effect=fake_run):
                res = am.normalize_and_duck_audio(inp, out, auto_pick_bgm=False, two_pass_linear=True)

        self.assertTrue(res["linear_loudnorm"])
        self.assertEqual(len(calls), 2)
        pass2_af = calls[1][calls[1].index("-af") + 1]
        self.assertIn("linear=true", pass2_af)
        self.assertIn("measured_I=-17.20", pass2_af)

    def test_dharma_pure_build_master_audio_wav_has_fades_and_ducking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            audio_dir = td_p / "audio"
            audio_dir.mkdir()
            voice = audio_dir / "episode_voice_master.wav"
            voice.write_bytes(b"RIFF" + b"\x00" * 5000)
            bgm = td_p / "bgm.mp3"
            bgm.write_bytes(b"ID3" + b"\x00" * 25000)
            (td_p / "chosen_bgm.txt").write_text(str(bgm), encoding="utf-8")
            seen_cmds: list[list[str]] = []

            def fake_run(cmd, **_kwargs):
                seen_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"RIFF" + b"\x00" * 5000)
                return _mock_proc(0)

            with mock.patch("dharma_pure_60s_engine.subprocess.run", side_effect=fake_run):
                pure_eng._build_master_audio_wav(td_p, audio_dir, 159.2, bgm_vol=0.08)

            self.assertEqual(len(seen_cmds), 1)
            fc = seen_cmds[0][seen_cmds[0].index("-filter_complex") + 1]
            self.assertIn("volume=0.080", fc)
            self.assertIn("afade=t=in:", fc)
            self.assertIn("afade=t=out:", fc)
            self.assertIn("sidechaincompress=", fc)
            self.assertIn("alimiter=", fc)


class TestMode02DualFormatDelivery(unittest.TestCase):
    def test_mode_02_in_highlight_modes_and_delivers_drive_and_telegram(self) -> None:
        self.assertIn("02", pd.HIGHLIGHT_LONGFORM_MODES)
        self.assertIn("02", ahc.LONGFORM_HIGHLIGHT_MODES)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mp4 = td_p / "TIPITAKA-UD1.1.mp4"
            srt = td_p / "TIPITAKA-UD1.1.srt"
            mp4.write_bytes(b"MAIN-16x9")
            srt.write_text("1\n00:00:00,000 --> 00:00:05,000\nสวัสดี\n", encoding="utf-8")
            qc_ok = qg.QCResult(passed=True, issues=[], metrics={"duration_sec": 160.0}, telegram_summary="✅ QC PASS")

            def fake_thumb(_m, ep, _h, out_d, **_kw):
                p = Path(out_d) / f"{ep}_thumb.jpg"
                p.write_bytes(b"JPG")
                return {"thumb_path": p, "cover_source": "raw_scene_image"}

            def fake_seo(ep, _t, out_d, **_kw):
                cp = Path(out_d) / f"{ep}_caption.txt"
                mp = Path(out_d) / f"{ep}_meta.json"
                cp.write_text("cap", encoding="utf-8")
                mp.write_text("{}", encoding="utf-8")
                return {"caption_path": cp, "meta_path": mp, "used_fallback": False, "meta": {}}

            def fake_hl(_v, _s, out_d, *, episode, mode, **_kw):
                sp = Path(out_d) / f"{episode}_SHORT.mp4"
                sp.write_bytes(b"SHORT-9x16")
                return {"skipped": False, "output_path": sp, "mode": mode}

            with (
                mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "true", "ENABLE_HIGHLIGHT_CUTTER": "true"}, clear=False),
                mock.patch("production_delivery.apply_branding_to_video", return_value={"branding_type": "intro_outro", "applied": True}),
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.0, "bgm_used": False, "linear_loudnorm": True}),
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", side_effect=fake_seo),
                mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", side_effect=fake_thumb),
                mock.patch("production_delivery.auto_highlight_cutter.cut_highlight_short", side_effect=fake_hl) as m_hl,
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 160)),
            ):
                bundle = pd.run_delivery_production_suite(
                    mp4,
                    mode="02",
                    episode_id="TIPITAKA-UD1.1",
                    aspect_ratio="16:9",
                    srt_path=srt,
                    output_dir=td_p / "out",
                )

            m_hl.assert_called_once()
            self.assertEqual(Path(bundle["video_path"]), mp4)
            self.assertTrue(bundle["short_mp4_path"].endswith("TIPITAKA-UD1.1_SHORT.mp4"))

            with mock.patch("production_delivery.dharma_drive_sync.upload_companion_file_to_drive", side_effect=lambda _ep, fp, **_kw: f"https://drive/{Path(fp).name}") as m_drv:
                drv_res = pd.deliver_companions_to_drive("TIPITAKA-UD1.1", bundle, story_mode="TRIPITAKA_SERIES")
            self.assertEqual(set(drv_res.keys()), {"thumb_path", "caption_path", "short_mp4_path"})
            self.assertEqual(m_drv.call_count, 3)

            with (
                mock.patch("production_delivery.shared_media_core.send_telegram_photo", return_value=True) as m_ph,
                mock.patch("production_delivery.shared_media_core.send_telegram_document", return_value=True) as m_doc,
                mock.patch("production_delivery.shared_media_core.send_telegram_video", return_value=True) as m_vid,
            ):
                tg_res = pd.deliver_companions_to_telegram(
                    "TIPITAKA-UD1.1",
                    bundle,
                    bot_token="tok",
                    chat_id="chat",
                    title="ปฐมโพธิสูตร",
                )
            self.assertEqual(tg_res, {"thumb_path": True, "caption_path": True, "short_mp4_path": True})
            m_ph.assert_called_once()
            m_doc.assert_called_once()
            m_vid.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
