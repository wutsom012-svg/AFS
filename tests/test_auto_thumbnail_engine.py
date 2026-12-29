# -*- coding: utf-8 -*-
"""Unit tests for scripts/auto_thumbnail_engine.py (100% mocked API & FFmpeg)."""
from __future__ import annotations

import base64
import io
import os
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

import auto_thumbnail_engine as ate  # noqa: E402


def _png_bytes(size: tuple[int, int] = (200, 120), color: tuple[int, int, int] = (60, 90, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _logo_png(path: Path, size: tuple[int, int] = (120, 120)) -> Path:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    dr.ellipse((8, 8, size[0] - 8, size[1] - 8), fill=(255, 200, 60, 230))
    im.save(path, format="PNG")
    return path


def _make_sharp_image(size: tuple[int, int] = (160, 90)) -> Image.Image:
    im = Image.new("RGB", size, (0, 0, 0))
    dr = ImageDraw.Draw(im)
    step = 10
    for y in range(0, size[1], step):
        for x in range(0, size[0], step):
            if ((x // step) + (y // step)) % 2 == 0:
                dr.rectangle((x, y, x + step - 1, y + step - 1), fill=(255, 255, 255))
    return im


def _paid_api_ok_response(raw_png: bytes):
    resp = mock.MagicMock()
    resp.status_code = 200
    resp.text = ""
    resp.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "inlineData": {
                                "mimeType": "image/png",
                                "data": base64.b64encode(raw_png).decode("ascii"),
                            }
                        }
                    ]
                }
            }
        ]
    }
    return resp


class TestAutoThumbnailEngine(unittest.TestCase):
    def test_cover_priority_1_custom_png_and_jpg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            covers = td_p / "covers"
            mode_dir = covers / "01"
            mode_dir.mkdir(parents=True)
            png_p = mode_dir / "EP01.png"
            jpg_p = mode_dir / "EP01.jpg"
            png_p.write_bytes(_png_bytes())
            jpg_p.write_bytes(_png_bytes())
            video_p = td_p / "video.mp4"
            video_p.write_bytes(b"fake-mp4")

            with mock.patch.dict(os.environ, {"PAID_IMAGE_API_KEY": "paid_test_key"}, clear=True), mock.patch(
                "auto_thumbnail_engine.requests.post"
            ) as mock_post, mock.patch("auto_thumbnail_engine.subprocess.run") as mock_run:
                chosen, source = ate.resolve_cover_image(
                    "01",
                    "EP01",
                    video_path=video_p,
                    covers_dir=covers,
                    work_dir=td_p / "work",
                )
            self.assertEqual(source, "custom_cover")
            self.assertEqual(chosen, png_p)
            mock_post.assert_not_called()
            mock_run.assert_not_called()

            # Removing .png should pick .jpg before touching paid API or FFmpeg
            png_p.unlink()
            with mock.patch.dict(os.environ, {"PAID_IMAGE_API_KEY": "paid_test_key"}, clear=True), mock.patch(
                "auto_thumbnail_engine.requests.post"
            ) as mock_post, mock.patch("auto_thumbnail_engine.subprocess.run") as mock_run:
                chosen2, source2 = ate.resolve_cover_image(
                    "01",
                    "EP01",
                    video_path=video_p,
                    covers_dir=covers,
                    work_dir=td_p / "work",
                )
            self.assertEqual(source2, "custom_cover")
            self.assertEqual(chosen2, jpg_p)
            mock_post.assert_not_called()
            mock_run.assert_not_called()

    def test_cover_priority_2_paid_api_for_longform_modes_only(self) -> None:
        raw_png = _png_bytes((640, 360), (40, 70, 120))
        # Default OFF (unset or 'false') must NEVER call paid API even when paid keys are present
        for flag_env in (
            {"GEMINI_IMAGE_PAID_KEY": "primary_paid_key", "PAID_IMAGE_API_KEY": "paid_secret_123"},
            {"USE_PAID_IMAGE": "false", "GEMINI_IMAGE_PAID_KEY": "primary_paid_key", "PAID_IMAGE_API_KEY": "paid_secret_123"},
        ):
            with self.subTest(paid_flag_env=flag_env), tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                with mock.patch.dict(os.environ, flag_env, clear=True), mock.patch(
                    "auto_thumbnail_engine.requests.post"
                ) as mock_post:
                    chosen, source = ate.resolve_cover_image(
                        "02",
                        "EP01",
                        title="พุทธพจน์",
                        covers_dir=td_p / "covers",
                        work_dir=td_p / "work",
                    )
                self.assertEqual(source, "fallback_gradient")
                self.assertIsNone(chosen)
                mock_post.assert_not_called()

        for mode in ("01", "02", "03", "09", "92"):
            with self.subTest(longform_mode=mode), tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                with mock.patch.dict(
                    os.environ,
                    {"USE_PAID_IMAGE": "true", "PAID_IMAGE_API_KEY": "paid_secret_123"},
                    clear=True,
                ), mock.patch(
                    "auto_thumbnail_engine.requests.post", return_value=_paid_api_ok_response(raw_png)
                ) as mock_post:
                    chosen, source = ate.resolve_cover_image(
                        mode,
                        "EP01",
                        title="ความลับโบราณ 8k masterpiece",
                        scene_hint="ancient misty stone temple at dusk, ultra detailed, 4k",
                        covers_dir=td_p / "covers",
                        work_dir=td_p / "work",
                    )
                self.assertEqual(source, "paid_api")
                self.assertIsNotNone(chosen)
                self.assertTrue(Path(chosen).is_file())
                mock_post.assert_called_once()
                req_json = mock_post.call_args.kwargs["json"]
                self.assertEqual(req_json["generationConfig"]["imageConfig"]["aspectRatio"], "16:9")
                prompt_text = req_json["contents"][0]["parts"][0]["text"]
                self.assertIn("dramatic lighting", prompt_text.lower())
                self.assertIn("negative space", prompt_text.lower())
                self.assertTrue(prompt_text.endswith(", no text, no watermark, no letters"))
                # Must be English-only and free of AI-slop tokens
                self.assertNotRegex(prompt_text, r"[\u0E00-\u0E7F]")
                for slop in ("8k", "4k", "masterpiece", "ultra detailed"):
                    self.assertNotIn(slop, prompt_text.lower())

        # Non-longform modes and 9:16 portrait must NEVER call paid API even if USE_PAID_IMAGE=true
        for mode, sz in (("05", (1280, 720)), ("02", (1080, 1920))):
            with self.subTest(non_paid_case=(mode, sz)), tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                with mock.patch.dict(
                    os.environ,
                    {"USE_PAID_IMAGE": "true", "PAID_IMAGE_API_KEY": "paid_secret_123"},
                    clear=True,
                ), mock.patch(
                    "auto_thumbnail_engine.requests.post"
                ) as mock_post:
                    chosen, source = ate.resolve_cover_image(
                        mode,
                        "EP01",
                        covers_dir=td_p / "covers",
                        work_dir=td_p / "work",
                        size=sz,
                    )
                self.assertEqual(source, "fallback_gradient")
                self.assertIsNone(chosen)
                mock_post.assert_not_called()

        # GEMINI_IMAGE_PAID_KEY is primary and triggers paid cover generation (precedence over PAID_IMAGE_API_KEY)
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            with mock.patch.dict(
                os.environ,
                {
                    "USE_PAID_IMAGE": "true",
                    "GEMINI_IMAGE_PAID_KEY": "primary_paid_key",
                    "PAID_IMAGE_API_KEY": "fallback_paid_key",
                },
                clear=True,
            ), mock.patch(
                "auto_thumbnail_engine.requests.post", return_value=_paid_api_ok_response(raw_png)
            ) as mock_post:
                chosen, source = ate.resolve_cover_image(
                    "01",
                    "EP01",
                    covers_dir=td_p / "covers",
                    work_dir=td_p / "work",
                )
            self.assertEqual(source, "paid_api")
            self.assertIsNotNone(chosen)
            mock_post.assert_called_once()
            self.assertIn("key=primary_paid_key", mock_post.call_args.args[0])

    def test_sharpness_score_prefers_crisp_over_blurred(self) -> None:
        sharp = _make_sharp_image((160, 90))
        blurry = sharp.filter(ImageFilter.GaussianBlur(radius=6))
        self.assertGreater(ate.compute_sharpness_score(sharp), ate.compute_sharpness_score(blurry))

    def test_cover_priority_3_sharpest_video_frame_fallback(self) -> None:
        sharp = _make_sharp_image((160, 90))
        blurry = sharp.filter(ImageFilter.GaussianBlur(radius=8))

        def _fake_run(cmd, **_kwargs):
            res = mock.MagicMock()
            res.returncode = 0
            if cmd[0] == "ffprobe":
                res.stdout = "12.0\n"
                return res
            out_file = Path(cmd[-1])
            # Make candidate #2 the sharpest frame
            if out_file.name == "cand_02.jpg":
                sharp.save(out_file, format="JPEG", quality=95)
            else:
                blurry.save(out_file, format="JPEG", quality=95)
            res.stdout = ""
            return res

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            video_p = td_p / "clip.mp4"
            video_p.write_bytes(b"fake-video")
            with mock.patch.dict(os.environ, {}, clear=True), mock.patch(
                "auto_thumbnail_engine.requests.post"
            ) as mock_post, mock.patch(
                "auto_thumbnail_engine.subprocess.run", side_effect=_fake_run
            ) as mock_run:
                chosen, source = ate.resolve_cover_image(
                    "01",
                    "EP07",
                    video_path=video_p,
                    covers_dir=td_p / "covers",
                    work_dir=td_p / "work",
                )
            self.assertEqual(source, "video_frame")
            self.assertIsNotNone(chosen)
            self.assertTrue(Path(chosen).is_file())
            mock_post.assert_not_called()
            self.assertTrue(mock_run.called)
            # Chosen frame should be much sharper than the blurred candidates
            self.assertGreater(ate.compute_sharpness_score(chosen), ate.compute_sharpness_score(blurry) * 2.0)

    def test_create_episode_thumbnail_with_logo_and_headline_compaction(self) -> None:
        self.assertEqual(
            ate.compact_thai_headline("EP.01: คำ หนึ่ง สอง สาม สี่ ห้า หก??!!", max_words=3),
            "คำ หนึ่ง สอง",
        )
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            covers = td_p / "covers"
            mode_dir = covers / "03"
            mode_dir.mkdir(parents=True)
            (mode_dir / "EP01.png").write_bytes(_png_bytes((1280, 720), (35, 55, 95)))
            _logo_png(mode_dir / "logo.png")
            out_dir = td_p / "out"

            res = ate.create_episode_thumbnail(
                "03",
                "EP01",
                "ความลับ จักรวรรดิ โบราณ ที่ ซ่อนอยู่ ยาว",
                out_dir,
                covers_dir=covers,
                aspect_ratio="16:9",
            )
            thumb_p = out_dir / "EP01_thumb.jpg"
            self.assertEqual(res["thumb_path"], thumb_p)
            self.assertEqual(res["cover_source"], "custom_cover")
            self.assertEqual(res["logo_path"], mode_dir / "logo.png")
            self.assertEqual(res["headline"], "ความลับ จักรวรรดิ")
            self.assertTrue(1 <= len(res["headline"].split()) <= 3)
            self.assertLessEqual(len(res["headline"]), 18)
            self.assertTrue(thumb_p.is_file())
            with Image.open(thumb_p) as im:
                self.assertEqual(im.size, (1280, 720))
                self.assertEqual(im.mode, "RGB")

            # Repo font priority check
            fake_repo = td_p / "repo"
            fonts_dir = fake_repo / "_fonts"
            fonts_dir.mkdir(parents=True)
            fake_font = fonts_dir / "Kanit-Bold.ttf"
            fake_font.write_bytes(b"font")
            self.assertEqual(ate.find_thai_font(repo_root=fake_repo), fake_font)

            # Graceful skip when logo is missing
            (mode_dir / "logo.png").unlink()
            res2 = ate.create_episode_thumbnail(
                "03",
                "EP01",
                "ไม่มี โลโก้",
                out_dir,
                covers_dir=covers,
            )
            self.assertIsNone(res2["logo_path"])
            self.assertTrue(thumb_p.is_file())

    def test_build_intro_card_and_shortform_guard(self) -> None:
        self.assertEqual(ate.format_episode_label("EP01", "จุดเริ่มต้น"), "EP.01 จุดเริ่มต้น")
        self.assertEqual(ate.format_episode_label("EP1", "EP.01 จุดเริ่มต้น"), "EP.01 จุดเริ่มต้น")

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cover_p = td_p / "cover.png"
            logo_p = td_p / "logo.png"
            out_mp4 = td_p / "intro.mp4"
            cover_p.write_bytes(_png_bytes((1280, 720)))
            _logo_png(logo_p)

            with self.assertRaises(ValueError):
                ate.build_intro_card(cover_p, out_mp4, episode="EP01", aspect_ratio="9:16")
            with self.assertRaises(ValueError):
                ate.build_intro_card(cover_p, out_mp4, episode="EP01", width=720, height=1280)

            with mock.patch("auto_thumbnail_engine.subprocess.run", return_value=mock.MagicMock(returncode=0)) as mock_run:
                res = ate.build_intro_card(
                    cover_p,
                    out_mp4,
                    episode="EP01",
                    title="จุดเริ่มต้นตำนาน",
                    logo_path=logo_p,
                    duration=2.0,
                )
            self.assertEqual(res, out_mp4)
            mock_run.assert_called_once()
            cmd = mock_run.call_args.args[0]
            self.assertEqual(cmd[0], "ffmpeg")
            self.assertIn("2.00", cmd)
            joined = " ".join(cmd)
            self.assertIn("zoompan=", joined)
            self.assertIn("anullsrc=", joined)
            self.assertIn("-loop 1", joined)

    def test_build_outro_card_and_end_screen_space(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            logo_p = td_p / "logo.png"
            out_png = td_p / "outro.png"
            out_mp4 = td_p / "outro.mp4"
            _logo_png(logo_p)

            with self.assertRaises(ValueError):
                ate.build_outro_card(out_mp4, logo_path=logo_p, aspect_ratio="9:16")

            ate.build_outro_card_image(
                out_png,
                logo_path=logo_p,
                channel_name="ช่องธรรมะ",
                cta_text="ขอบคุณที่รับชม • กดติดตาม",
                size=(1280, 720),
            )
            with Image.open(out_png) as im:
                self.assertEqual(im.size, (1280, 720))
                # Lower ~68% area for YouTube End Screen should be clean dark uniform gradient without text/logo clutter
                lower = im.crop((100, 260, 1180, 680)).convert("L")
                extrema = lower.getextrema()
                self.assertLess(extrema[1] - extrema[0], 40)

            with mock.patch("auto_thumbnail_engine.subprocess.run", return_value=mock.MagicMock(returncode=0)) as mock_run:
                res = ate.build_outro_card(out_mp4, logo_path=logo_p, duration=4.0)
            self.assertEqual(res, out_mp4)
            mock_run.assert_called_once()
            cmd = mock_run.call_args.args[0]
            self.assertEqual(cmd[0], "ffmpeg")
            self.assertIn("4.00", cmd)
            self.assertIn("anullsrc=", " ".join(cmd))

    def test_overlay_watermark_and_missing_logo_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            covers = td_p / "covers"
            (covers / "09").mkdir(parents=True)
            logo_p = _logo_png(covers / "09" / "logo.png")
            src_mp4 = td_p / "short.mp4"
            out_mp4 = td_p / "short_wm.mp4"
            src_mp4.write_bytes(b"short-video-bytes")

            with mock.patch("auto_thumbnail_engine.subprocess.run", return_value=mock.MagicMock(returncode=0)) as mock_run:
                res = ate.overlay_watermark(
                    src_mp4,
                    out_mp4,
                    mode="09",
                    covers_dir=covers,
                    opacity=0.40,
                    position="top_right",
                )
            self.assertEqual(res, out_mp4)
            mock_run.assert_called_once()
            cmd = mock_run.call_args.args[0]
            self.assertIn(str(logo_p), cmd)
            fc = cmd[cmd.index("-filter_complex") + 1]
            self.assertIn("colorchannelmixer=aa=0.40", fc)
            self.assertIn("overlay=W-w-36:36", fc)
            self.assertEqual(cmd[cmd.index("-c:a") + 1], "copy")

            # Missing logo gracefully passes source video through without invoking FFmpeg
            logo_p.unlink()
            out_pass = td_p / "short_pass.mp4"
            with mock.patch("auto_thumbnail_engine.subprocess.run") as mock_run2:
                res2 = ate.overlay_watermark(src_mp4, out_pass, mode="09", covers_dir=covers)
            self.assertEqual(res2, out_pass)
            self.assertEqual(out_pass.read_bytes(), b"short-video-bytes")
            mock_run2.assert_not_called()

    def test_specific_ud1_headline_and_no_lantern_in_mode02_style(self) -> None:
        self.assertNotIn("lantern", ate._MODE_VISUAL_MOODS["02"].lower())
        self.assertNotIn("pagoda", ate._MODE_VISUAL_MOODS["02"].lower())

        h1 = ate.compact_thai_headline(
            "พระไตรปิฎก EP.1 (UD1.1) — Upon Awakening (1st)",
            max_words=3,
            max_chars=18,
            mode="02",
            fallback_text="พระไตรปิฎก EP.1: วินาทีแห่งการตรัสรู้และที่มาของความทุกข์",
        )
        self.assertTrue(h1)
        self.assertNotEqual(h1, "ธรรมะ นำใจ")
        self.assertNotEqual(h1, "พระไตรปิฎก")
        self.assertNotIn("พระไตรปิฎก", h1)

        h2 = ate.compact_thai_headline(
            "พระไตรปิฎก EP.1 (UD1.1) — Upon Awakening (1st)",
            max_words=3,
            max_chars=18,
            mode="02",
            fallback_text="ต้นตอความทุกข์",
        )
        self.assertEqual(h2, "ต้นตอความทุกข์")

    def test_spaceless_thai_headline_wrap_and_connector_trim(self) -> None:
        h = ate.compact_thai_headline(
            "สารคดีประวัติศาสตร์ EP.1 — คณะทูตโกษาปานสู่วังแวร์ซายส์: เบื้องหลังการทูตสยาม",
            max_words=3,
            max_chars=18,
            mode="03",
        )
        self.assertFalse(h.endswith("สู่"), f"Dangling connector 'สู่' in headline: {h!r}")
        self.assertIn("โกษาปาน", h)

        img = Image.new("RGB", (640, 360), (0, 0, 0))
        dr = ImageDraw.Draw(img)
        font = ate._load_font(96)
        lines = ate._wrap_headline_lines(dr, "คณะทูตโกษาปาน", font, max_width=320, stroke_width=8, max_lines=2)
        self.assertEqual(len(lines), 2)
        self.assertFalse(lines[0].endswith("โก"), f"Mid-word split detected: {lines!r}")
        self.assertTrue(lines[1].startswith("โกษา") or lines[1].startswith("ปาน"), f"Unexpected wrap: {lines!r}")
        self.assertEqual("".join(lines), "คณะทูตโกษาปาน")

    def test_book_chapter_title_uses_seo_fallback_hook(self) -> None:
        h = ate.compact_thai_headline(
            "บทพูดแม่ลูก บทที่ 1_4 (ตอนที่ 1/5)",
            max_words=3,
            max_chars=18,
            mode="01",
            fallback_text="ทำดีแต่ไม่ได้ผล",
        )
        self.assertEqual(h, "ทำดีแต่ไม่ได้ผล")
        self.assertNotIn("บทที่", h)
        self.assertNotIn("บทพูดแม่ลูก", h)

        h2 = ate.compact_thai_headline(
            "ธรรมะดี บทที่ 2_3 (ตอนที่ 1/2)",
            max_words=3,
            max_chars=18,
            mode="01",
        )
        self.assertEqual(h2, "ธรรมะดี")

    def test_long_title_prefers_short_seo_hook(self) -> None:
        h = ate.compact_thai_headline(
            "ทำไมเราถึงชอบกดดันตัวเอง?",
            max_words=3,
            max_chars=18,
            mode="05",
            fallback_text="หยุดกดดันตัวเอง",
        )
        self.assertEqual(h, "หยุดกดดันตัวเอง")


if __name__ == "__main__":
    unittest.main(verbosity=2)
