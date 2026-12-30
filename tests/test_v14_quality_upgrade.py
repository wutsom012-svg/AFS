# -*- coding: utf-8 -*-
"""Unit tests for V14 quality upgrades (100% mocked, zero live HTTP calls)."""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_highlight_cutter as ahc  # noqa: E402
import auto_thumbnail_engine as ate  # noqa: E402
import dharma_pure_60s_engine as pure_eng  # noqa: E402
import gemini_client as gc  # noqa: E402
import nano_banana_hybrid as nbh  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate as qg  # noqa: E402
import shared_media_core as smc  # noqa: E402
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


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0


def _make_scene_jpg(path: Path, size: tuple[int, int] = (1280, 720)) -> Path:
    im = Image.new("RGB", size, (16, 48, 56))
    dr = ImageDraw.Draw(im)
    # Put brighter detail on the right side so negative space detection favors the left
    for y in range(60, size[1] - 60, 40):
        for x in range(int(size[0] * 0.58), size[0] - 40, 40):
            dr.rectangle((x, y, x + 22, y + 22), fill=(245, 195, 95))
    im.save(path, format="JPEG", quality=92)
    return path


class TestPaidImageOptInDefaultOff(unittest.TestCase):
    TARGET_WORKFLOWS = (
        "audiobook_factory.yml",
        "tripitaka_series.yml",
        "history_longform.yml",
        "psych_comedy_2d.yml",
        "shadian_2d_story.yml",
        "arcade_asmr_factory.yml",
        "auto_anime_factory.yml",
        "auto_compilation.yml",
        "95_line_patch.yml",
    )

    def test_all_9_workflows_default_use_paid_image_false_and_wire_env(self) -> None:
        for fname in self.TARGET_WORKFLOWS:
            with self.subTest(workflow=fname):
                wf_path = ROOT / ".github" / "workflows" / fname
                self.assertTrue(wf_path.is_file(), f"Missing workflow: {fname}")
                raw = wf_path.read_text(encoding="utf-8")
                doc = yaml.safe_load(raw)
                on_cfg = doc.get(True) if True in doc else doc.get("on", {})
                inputs = (on_cfg.get("workflow_dispatch") or {}).get("inputs") or {}
                self.assertIn("use_paid_image", inputs, f"{fname} missing use_paid_image input")
                inp = inputs["use_paid_image"]
                self.assertEqual(inp.get("type"), "boolean")
                self.assertIs(inp.get("default"), False)
                self.assertRegex(str(inp.get("description") or ""), r"[\u0E00-\u0E7F]")

                jobs = doc.get("jobs") or {}
                self.assertTrue(jobs)
                expected_expr = "${{ inputs.use_paid_image || 'false' }}"
                for job_id, job_cfg in jobs.items():
                    job_env = job_cfg.get("env") or {}
                    self.assertIn("USE_PAID_IMAGE", job_env, f"{fname}:{job_id} missing USE_PAID_IMAGE")
                    self.assertEqual(
                        str(job_env["USE_PAID_IMAGE"]).strip(),
                        expected_expr,
                        f"{fname}:{job_id} unexpected USE_PAID_IMAGE={job_env['USE_PAID_IMAGE']!r}",
                    )

    def test_zero_paid_calls_when_flag_off_across_engines(self) -> None:
        paid_env_base = {
            "GEMINI_IMAGE_PAID_KEY": "AIzaPaidPrimary",
            "PAID_IMAGE_API_KEY": "AIzaPaidLegacy",
            "NANO_BANANA_API_KEY": "AIzaNanoLegacy",
        }
        for flag_val in (None, "", "false", "0", "no"):
            env = dict(paid_env_base)
            if flag_val is not None:
                env["USE_PAID_IMAGE"] = flag_val
            with self.subTest(USE_PAID_IMAGE=flag_val), tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                raw_scene = _make_scene_jpg(td_p / "shot_01.jpg", (640, 360))
                with (
                    mock.patch.dict(os.environ, env, clear=True),
                    mock.patch("auto_thumbnail_engine.requests.post") as m_ate_post,
                    mock.patch("nano_banana_hybrid.requests.post") as m_nbh_post,
                ):
                    self.assertFalse(ate.is_paid_image_enabled())
                    self.assertEqual(ate.resolve_paid_image_api_key(), "")
                    self.assertEqual(pd.resolve_paid_image_api_key(), "")
                    self.assertEqual(nbh.get_paid_image_key(), "")
                    self.assertFalse(nbh.is_hybrid_enabled())
                    self.assertFalse(
                        ate.generate_paid_cover_image(
                            "serene temple",
                            td_p / "paid_cover.jpg",
                            api_key="AIzaExplicitPaid",
                        )
                    )
                    self.assertFalse(
                        nbh.try_generate_hybrid_image(
                            "heroic ancient temple",
                            td_p / "hybrid.jpg",
                            1280,
                            720,
                        )
                    )
                    chosen, source = ate.resolve_cover_image(
                        "02",
                        "EP01",
                        raw_scene_images=[raw_scene],
                        covers_dir=td_p / "covers",
                        work_dir=td_p / "work",
                    )
                self.assertEqual(source, "raw_scene_image")
                self.assertIsNotNone(chosen)
                m_ate_post.assert_not_called()
                m_nbh_post.assert_not_called()

        # production_delivery must NOT pass paid_api_key when USE_PAID_IMAGE is off
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mp4 = td_p / "ep.mp4"
            srt = td_p / "ep.srt"
            shot = _make_scene_jpg(td_p / "shot_01.jpg", (640, 360))
            mp4.write_bytes(b"MP4")
            srt.write_text("1\n00:00:00,000 --> 00:00:05,000\nสวัสดี\n", encoding="utf-8")
            qc_ok = qg.QCResult(passed=True, issues=[], metrics={}, telegram_summary="OK")
            seen_brand: dict = {}
            seen_thumb: dict = {}

            def fake_brand(_v, **kw):
                seen_brand.update(kw)
                return {"branding_type": "intro_outro", "applied": False}

            def fake_thumb(_m, ep, _h, out_d, **kw):
                seen_thumb.update(kw)
                p = Path(out_d) / f"{ep}_thumb.jpg"
                p.write_bytes(b"JPG")
                return {"thumb_path": p, "cover_source": "raw_scene_image"}

            def fake_seo(ep, _t, out_d, **_kw):
                cp = Path(out_d) / f"{ep}_caption.txt"
                mp = Path(out_d) / f"{ep}_meta.json"
                cp.write_text("cap", encoding="utf-8")
                mp.write_text("{}", encoding="utf-8")
                return {"caption_path": cp, "meta_path": mp, "used_fallback": False, "meta": {}}

            env_off = dict(paid_env_base, USE_PAID_IMAGE="false", ENABLE_PRODUCTION_SUITE="true", ENABLE_HIGHLIGHT_CUTTER="false")
            with (
                mock.patch.dict(os.environ, env_off, clear=True),
                mock.patch("production_delivery.apply_branding_to_video", side_effect=fake_brand),
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.0, "bgm_used": False, "linear_loudnorm": True}),
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", side_effect=fake_seo),
                mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", side_effect=fake_thumb),
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 120)),
            ):
                pd.run_delivery_production_suite(
                    mp4,
                    mode="02",
                    episode_id="EP01",
                    aspect_ratio="16:9",
                    srt_path=srt,
                    output_dir=td_p / "out",
                    raw_scene_images=[shot],
                )
            self.assertFalse(seen_brand.get("paid_api_key"))
            self.assertFalse(seen_thumb.get("paid_api_key"))

        # Opt-in ON activates paid key resolution
        env_on = dict(paid_env_base, USE_PAID_IMAGE="true")
        with mock.patch.dict(os.environ, env_on, clear=True):
            self.assertTrue(ate.is_paid_image_enabled())
            self.assertEqual(ate.resolve_paid_image_api_key(), "AIzaPaidPrimary")
            self.assertEqual(pd.resolve_paid_image_api_key(), "AIzaPaidPrimary")
            self.assertEqual(nbh.get_paid_image_key(), "AIzaPaidPrimary")


class TestCursorResetAndProtectedPaths(unittest.TestCase):
    def test_cursors_reset_to_ep1_ud1_and_protected_dirs_intact(self) -> None:
        cur02 = json.loads((ROOT / "episodes" / "tipitaka_84000_cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(cur02["nikaya"], "ud")
        self.assertEqual(cur02["sutta_num"], 1)
        self.assertEqual(cur02["part_idx"], 1)
        self.assertEqual(cur02["episode_no"], 1)
        self.assertEqual(cur02["next_uid"], "ud1.1")
        self.assertEqual(cur02.get("last_uid", ""), "")
        self.assertEqual(cur02.get("last_episode_id", ""), "")
        self.assertEqual(cur02.get("last_title", ""), "")

        hist_cur = json.loads((ROOT / "episodes" / "history_topics_cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(hist_cur["index"], 0)
        self.assertEqual(hist_cur["episode_no"], 1)
        self.assertEqual(hist_cur.get("last_episode_id", ""), "")
        self.assertGreaterEqual(len(hist_cur["topics"]), 15)

        en_cur = json.loads((ROOT / "episodes" / "english_dialogue_cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(en_cur["index"], 0)
        self.assertEqual(en_cur["episode_no"], 1)
        self.assertEqual(en_cur.get("last_episode_id", ""), "")
        self.assertGreaterEqual(len(en_cur["topics"]), 15)

        # Stale generated artifacts must be cleaned
        self.assertFalse((ROOT / "episodes" / "tripitaka_library" / "sc_ud").exists())
        self.assertFalse((ROOT / "episodes" / "tripitaka_library" / "sc_mn").exists())
        self.assertFalse((ROOT / "episodes" / "SHADIAN_LATEST").exists())

        # Protected directories and files must remain intact
        self.assertTrue((ROOT / "episodes" / "tripitaka_seed_cache" / "ud1.1.json").is_file())
        self.assertTrue((ROOT / "episodes" / "tripitaka_seed_cache" / "mn1.json").is_file())
        self.assertTrue((ROOT / "episodes" / "dharma_pure_ep01.json").is_file())
        self.assertTrue((ROOT / "assets" / "bgm").is_dir())
        self.assertTrue((ROOT / "config").is_dir())


class TestStyleIsolationAndPhotoTermPreservation(unittest.TestCase):
    def test_styles_01_02_03_isolated_and_strip_photo_terms_disabled_for_02_03(self) -> None:
        self.assertIn("oil pastel and oil painting illustration", ab.LUKTHAM_NATURE_STYLE_PREFIX.lower())

        t_low = ab.TRIPITAKA_STYLE_PREFIX.lower()
        for tok in (
            "cinematic ultra-detailed atmospheric realism",
            "open-air ancient indian bodh gaya forest grove",
            "lush full emerald-green leafy bodhi tree canopy",
            "deep teal and emerald twilight sky",
            "glowing golden full moon",
            "warm golden amber clay oil lamp glow",
            "volumetric god rays",
            "blooming sacred lotus pond",
            "distant silhouetted hemispherical sanchi sandstone stupa",
            "soft glowing golden lotus and floating fireflies",
            "dramatic depth of field",
            "rich realistic textures",
            "8k film still",
            "no wax crayon",
            "no oil pastel",
            "no flat illustration",
        ):
            self.assertIn(tok, t_low)
        self.assertNotIn("lantern", t_low)
        self.assertNotIn("pagoda", t_low)
        for bad in ("gnarled", "bare", "leafless", "skeletal", "horror", "spooky"):
            self.assertNotIn(bad, t_low)
        for fb in ab.FALLBACK_VISUAL_PROMPTS:
            fb_low = fb.lower()
            for bad in ("gnarled", "bare", "leafless", "skeletal", "horror", "spooky"):
                self.assertNotIn(bad, fb_low, f"Forbidden token {bad!r} in fallback prompt: {fb!r}")
        sanitized = ab._sanitize_mode02_prompt(
            "curved roof eaves over a temple gate with string lights, a pagoda, gnarled bare branches, spooky forest, and foreground back-view monk"
        )
        for forbidden in ("eaves", "roof", "gate", "string lights", "pagoda", "lantern", "gnarled", "bare", "spooky", "foreground"):
            self.assertNotIn(forbidden, sanitized.lower())
        self.assertIn("lush", sanitized.lower())

        h_low = ab.HISTORY_STYLE_PREFIX.lower()
        for tok in (
            "cinematic historical documentary realism",
            "35mm film photography aesthetic",
            "dramatic chiaroscuro lighting",
            "authentic ancient period architecture and textures",
            "atmospheric depth",
            "no oil pastel",
            "no wax crayon",
            "no cartoon",
        ):
            self.assertIn(tok, h_low)

        # compose_flux_prompt with strip_photo_terms=False keeps cinematic/realism/35mm/photography
        composed_02 = smc.compose_flux_prompt(
            "ancient forest monastery under twilight with volumetric lighting, cinematic realism",
            ab.TRIPITAKA_STYLE_PREFIX,
            strip_photo_terms=False,
        )
        composed_03 = smc.compose_flux_prompt(
            "ancient empire stone harbor photographed on 35mm film photography aesthetic, cinematic realism",
            ab.HISTORY_STYLE_PREFIX,
            strip_photo_terms=False,
        )
        for tok in ("cinematic", "realism"):
            self.assertIn(tok, composed_02.lower())
            self.assertIn(tok, composed_03.lower())
        self.assertIn("35mm", composed_03.lower())
        self.assertIn("photography", composed_03.lower())
        self.assertTrue(composed_02.endswith(", no text, no watermark, no letters"))
        self.assertTrue(composed_03.endswith(", no text, no watermark, no letters"))

        # Zero-LLM planner isolation for Mode 02 vs Mode 03 vs Mode 01
        with mock.patch.dict(os.environ, {"SOURCE_MODE": "SUTTACENTRAL_VERBATIM"}, clear=False):
            p02 = ab._plan_visual_prompts_zero_llm(2, is_landscape=True, is_luktham_nature=False)
        for p in p02:
            self.assertIn("cinematic ultra-detailed atmospheric realism", p.lower())
            self.assertNotIn("wax crayon", p.lower().replace("no wax crayon", ""))
            self.assertNotIn("flat hand-drawn", p.lower())

        with mock.patch.dict(os.environ, {"SOURCE_MODE": "PROMPT_HISTORY"}, clear=False):
            p03 = ab._plan_visual_prompts_zero_llm(2, is_landscape=True, is_luktham_nature=False)
        for p in p03:
            self.assertIn("cinematic historical documentary realism", p.lower())
            self.assertIn("35mm film photography aesthetic", p.lower())

        # Scene-matched planner preserves realism for Mode 02 & 03
        def fake_rot(_prompt, **_kw):
            return "", {
                "ok": True,
                "value": [
                    "serene ancient temple courtyard, cinematic realism, golden lanterns",
                    "dramatic 35mm film photography shot of stone stupa at dusk",
                ],
                "model": "mock",
            }

        with (
            mock.patch.object(pure_eng, "_get_gemini_keys", return_value=["AIzaFree"]),
            mock.patch.object(gc, "generate_content_with_rotation", side_effect=fake_rot),
        ):
            m02 = ab._v126_plan_scene_matched_prompts(
                ["วัดป่าโบราณยามพลบค่ำ", "แสงเทียนสีทองหน้าสถูป"],
                [8.0, 8.0],
                2,
                pure_eng,
                is_landscape=True,
                is_book=False,
                is_luktham_nature=False,
            )
            m03 = ab._v126_plan_scene_matched_prompts(
                ["กำแพงเมืองโบราณ", "ท่าเรือประวัติศาสตร์"],
                [8.0, 8.0],
                2,
                pure_eng,
                is_landscape=True,
                is_book=False,
                is_luktham_nature=False,
                visual_profile="HISTORY",
            )
        self.assertIn("cinematic ultra-detailed atmospheric realism", m02[0].lower())
        self.assertIn("35mm film photography", m03[1].lower())
        self.assertIn("cinematic historical documentary realism", m03[0].lower())


class TestCleanVerticalShortsAndNoDoubleSubs(unittest.TestCase):
    def test_rechunk_srt_for_vertical_max_2_lines_20_chars_and_monotonic(self) -> None:
        long_srt = (
            "1\n"
            "00:00:00,000 --> 00:00:12,000\n"
            "นี่คือข้อความภาษาไทยที่ยาวมากเกินกว่าจะวางบนหน้าจอแนวตั้งในครั้งเดียวได้จึงต้องแบ่งออกเป็นท่อนสั้นๆ เพื่อให้คนดูอ่านง่ายที่สุด\n"
        )
        out_srt = ahc.rechunk_srt_for_vertical(long_srt, max_chars_per_line=20, max_lines=2)
        parsed = ahc.parse_srt(out_srt)
        raw_blocks = [b.strip().splitlines() for b in out_srt.strip().split("\n\n") if b.strip()]
        self.assertGreaterEqual(len(parsed), 3)
        self.assertEqual(len(raw_blocks), len(parsed))
        prev_end = 0.0
        for cue, block_lines in zip(parsed, raw_blocks):
            text_lines = block_lines[2:]
            self.assertLessEqual(len(text_lines), 2, f"Wall of text (>2 lines): {text_lines!r}")
            for ln in text_lines:
                self.assertLessEqual(len(ln), 20, f"Line exceeds 20 chars: {ln!r}")
            self.assertGreaterEqual(cue["start_sec"] + 1e-6, prev_end)
            self.assertGreater(cue["end_sec"], cue["start_sec"])
            prev_end = cue["end_sec"]
        self.assertAlmostEqual(parsed[0]["start_sec"], 0.0, places=2)
        self.assertAlmostEqual(parsed[-1]["end_sec"], 12.0, places=2)

    def test_clean_short_vs_burned_video_no_double_subtitles(self) -> None:
        import re

        sample_srt = (
            "1\n00:00:00,000 --> 00:00:20,000\nข้อความเปิดเรื่องที่ยาวพอสมควรเพื่อทดสอบการตัดบรรทัดแนวตั้ง\n\n"
            "2\n00:00:20,000 --> 00:00:45,000\nนี่คือใจความสำคัญตอนกลางคลิปที่ต้องแสดงไม่เกินสองบรรทัดเสมอ\n"
        )
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            clean_vid = td_p / "clean.mp4"
            burned_vid = td_p / "burned.mp4"
            srt = td_p / "ep.srt"
            clean_vid.write_bytes(b"clean")
            burned_vid.write_bytes(b"burned")
            srt.write_text(sample_srt, encoding="utf-8")

            captured_ass_texts: list[str] = []

            def fake_run_capture(cmd, **_kw):
                if cmd[0] == "ffprobe":
                    return _mock_proc(0, stdout="45.0\n")
                if "-filter_complex" in cmd:
                    fc_val = cmd[cmd.index("-filter_complex") + 1]
                    m_ass = re.search(r"subtitles='([^']+)'", fc_val)
                    if m_ass:
                        ass_raw = m_ass.group(1).replace("\\:", ":").replace("\\'", "'").replace("\\\\", "\\")
                        if Path(ass_raw).is_file():
                            captured_ass_texts.append(Path(ass_raw).read_text(encoding="utf-8"))
                return _mock_proc(0)

            # Clean video burns safe-zone 2-line Loma ASS once with full-bleed center crop
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("auto_highlight_cutter.subprocess.run", side_effect=fake_run_capture) as m_run,
            ):
                res_clean = ahc.cut_highlight_short(
                    clean_vid,
                    srt,
                    td_p / "out_clean",
                    episode="EP01",
                    mode="02",
                    has_burned_subtitles=False,
                )
            self.assertTrue(res_clean["subtitles_burned"])
            cmd_c = [c.args[0] for c in m_run.call_args_list if c.args[0][0] == "ffmpeg"][0]
            fc_c = cmd_c[cmd_c.index("-filter_complex") + 1]
            self.assertIn("scale=-1:1920,crop=1080:1920", fc_c)
            self.assertNotIn("boxblur", fc_c)
            self.assertIn("subtitles=", fc_c)
            self.assertNotIn("drawtext=", fc_c)

            # Inspect captured ASS file properties directly
            self.assertEqual(len(captured_ass_texts), 1)
            ass_txt = captured_ass_texts[0]
            self.assertIn("WrapStyle: 2", ass_txt)
            self.assertIn("Style: Default,Loma,", ass_txt)
            self.assertIn("Style: Hook,Loma,", ass_txt)
            self.assertIn("Style: CTA,Loma,", ass_txt)
            hook_parts = next(ln for ln in ass_txt.splitlines() if ln.startswith("Style: Hook,")).split(",")
            cta_parts = next(ln for ln in ass_txt.splitlines() if ln.startswith("Style: CTA,")).split(",")
            self.assertEqual(int(hook_parts[18]), 8)
            self.assertEqual(int(hook_parts[21]), 175)
            self.assertEqual(int(cta_parts[18]), 8)
            self.assertEqual(int(cta_parts[21]), 175)
            style_parts = next(ln for ln in ass_txt.splitlines() if ln.startswith("Style: Default,")).split(",")
            self.assertEqual(int(style_parts[7]), -1)
            self.assertGreaterEqual(int(style_parts[20]), 164)
            self.assertGreaterEqual(int(style_parts[21]), 350)
            for dlg in (ln for ln in ass_txt.splitlines() if ln.startswith("Dialogue: 0,")):
                text_field = dlg.split(",", 9)[9]
                self.assertLessEqual(text_field.count("\\N") + 1, 2)

            # Already-burned video MUST NOT pass subtitles= into FFmpeg filter_complex
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch(
                    "auto_highlight_cutter.subprocess.run",
                    side_effect=lambda cmd, **_: _mock_proc(0, stdout="45.0\n" if cmd[0] == "ffprobe" else ""),
                ) as m_run2,
            ):
                res_burned = ahc.cut_highlight_short(
                    burned_vid,
                    srt,
                    td_p / "out_burned",
                    episode="EP01",
                    mode="02",
                    has_burned_subtitles=True,
                )
            self.assertFalse(res_burned["subtitles_burned"])
            cmd_b = [c.args[0] for c in m_run2.call_args_list if c.args[0][0] == "ffmpeg"][0]
            fc_b = cmd_b[cmd_b.index("-filter_complex") + 1]
            self.assertIn("scale=-1:1920,crop=1080:1920", fc_b)
            self.assertNotIn("boxblur", fc_b)
            self.assertNotIn("subtitles=", fc_b)

    def test_production_delivery_prefers_clean_video_and_unshifted_srt(self) -> None:
        orig_srt_txt = "1\n00:00:00,000 --> 00:00:10,000\nเปิดเรื่อง\n"
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            burned_mp4 = td_p / "main_burned.mp4"
            clean_mp4 = td_p / "clean_main.mp4"
            srt_p = td_p / "main.srt"
            burned_mp4.write_bytes(b"BURNED")
            clean_mp4.write_bytes(b"CLEAN")
            srt_p.write_text(orig_srt_txt, encoding="utf-8")

            captured_hl: dict = {}

            def fake_brand(_v, *, srt_path=None, **_kw):
                # Simulate branding prepending 2.0s intro and shifting SRT in place
                if srt_path:
                    Path(srt_path).write_text("1\n00:00:02,000 --> 00:00:12,000\nเปิดเรื่อง\n", encoding="utf-8")
                return {"branding_type": "intro_outro", "applied": True, "intro_duration": 2.0}

            def fake_hl(vid_in, srt_in, out_d, *, episode, mode, **kw):
                captured_hl["video"] = Path(vid_in)
                captured_hl["srt_text"] = Path(srt_in).read_text(encoding="utf-8") if srt_in else ""
                captured_hl.update(kw)
                sp = Path(out_d) / f"{episode}_SHORT.mp4"
                sp.write_bytes(b"SHORT")
                return {"skipped": False, "output_path": sp, "mode": mode}

            def fake_thumb(_m, ep, _h, out_d, **_kw):
                p = Path(out_d) / f"{ep}_thumb.jpg"
                p.write_bytes(b"JPG")
                return {"thumb_path": p, "cover_source": "raw_scene_image"}

            def fake_seo(ep, _t, out_d, **_kw):
                cp = Path(out_d) / f"{ep}_caption.txt"
                mp = Path(out_d) / f"{ep}_meta.json"
                cp.write_text("ok", encoding="utf-8")
                mp.write_text("{}", encoding="utf-8")
                return {"caption_path": cp, "meta_path": mp, "used_fallback": False, "meta": {}}

            qc_ok = qg.QCResult(passed=True, issues=[], metrics={}, telegram_summary="OK")
            with (
                mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "true", "ENABLE_HIGHLIGHT_CUTTER": "true"}, clear=True),
                mock.patch("production_delivery.apply_branding_to_video", side_effect=fake_brand),
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.0, "bgm_used": False, "linear_loudnorm": True}),
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_ok),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", side_effect=fake_seo),
                mock.patch("production_delivery.auto_thumbnail_engine.create_episode_thumbnail", side_effect=fake_thumb),
                mock.patch("production_delivery.auto_highlight_cutter.cut_highlight_short", side_effect=fake_hl),
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1280, 720, 120)),
            ):
                pd.run_delivery_production_suite(
                    burned_mp4,
                    mode="02",
                    episode_id="EP01",
                    aspect_ratio="16:9",
                    srt_path=srt_p,
                    output_dir=td_p / "out",
                    clean_video_path=clean_mp4,
                )

            self.assertEqual(captured_hl["video"], clean_mp4)
            self.assertFalse(captured_hl["has_burned_subtitles"])
            self.assertIn("00:00:00,000 --> 00:00:10,000", captured_hl["srt_text"])


class TestHighCtrThumbnail(unittest.TestCase):
    def test_free_raw_scene_1_to_3_words_avoids_youtube_timestamp_zone(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            raw_scene = _make_scene_jpg(td_p / "shot_01.jpg", (1280, 720))
            out_dir = td_p / "out"
            env = {
                "USE_PAID_IMAGE": "false",
                "GEMINI_IMAGE_PAID_KEY": "AIzaShouldNotBeCalled",
            }
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch("auto_thumbnail_engine.requests.post") as m_post,
            ):
                res = ate.create_episode_thumbnail(
                    "02",
                    "TIPITAKA-UD1.1",
                    "พระไตรปิฎก EP.1 (UD1.1) — ปฐมโพธิสูตร การตรัสรู้ ใต้ ต้นโพธิ์",
                    out_dir,
                    raw_scene_images=[raw_scene],
                    covers_dir=td_p / "covers",
                    aspect_ratio="16:9",
                )
            m_post.assert_not_called()
            self.assertEqual(res["cover_source"], "raw_scene_image")
            headline = res["headline"]
            self.assertTrue(1 <= len(headline.split()) <= 3)
            self.assertLessEqual(len(headline), 18)
            timestamp_reserve = (int(1280 * 0.80), int(720 * 0.80), 1280, 720)
            self.assertFalse(
                _rects_overlap(res["text_bbox"], timestamp_reserve),
                f"text_bbox {res['text_bbox']} overlaps YouTube timestamp zone {timestamp_reserve}",
            )


class TestGeminiVisionQC(unittest.TestCase):
    def test_visual_qc_graceful_skip_without_free_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "ep.mp4"
            vid.write_bytes(b"mp4")
            with (
                mock.patch.dict(os.environ, {"GEMINI_IMAGE_PAID_KEY": "AIzaPaidOnly"}, clear=True),
                mock.patch("qc_gate.subprocess.run") as m_run,
                mock.patch("gemini_client.requests.post") as m_post,
            ):
                vis = qg.run_visual_qc(vid)
            self.assertTrue(vis["skipped"])
            self.assertTrue(vis["passed"])
            self.assertEqual(vis["reason"], "no_gemini_api_keys")
            m_run.assert_not_called()
            m_post.assert_not_called()

    def test_visual_qc_detects_defects_and_alerts_telegram(self) -> None:
        def fake_subproc(cmd, **_kw):
            if cmd[0] == "ffprobe":
                return _mock_proc(0, stdout="30.0\n")
            if cmd[0] == "ffmpeg":
                if "silencedetect" in str(cmd):
                    return _mock_proc(0, stderr="")
                if "volumedetect" in str(cmd):
                    return _mock_proc(0, stderr="max_volume: -1.5 dB\nmean_volume: -16.0 dB\n")
                # Frame capture output path is last arg
                out_p = Path(cmd[-1])
                if out_p.suffix.lower() in (".jpg", ".png"):
                    import numpy as _np
                    from PIL import ImageDraw as _ID
                    seed_v = sum(ord(ch) for ch in out_p.name)
                    _rng = _np.random.default_rng(seed_v)
                    _im = Image.fromarray(_rng.integers(25, 225, size=(180, 320, 3), dtype=_np.uint8), mode="RGB")
                    _dr = _ID.Draw(_im)
                    ox = (seed_v * 17) % 160
                    _dr.rectangle([(ox, 30), (ox + 90, 120)], outline=(255, 230, 90), width=4)
                    _im.save(out_p, format="JPEG")
                return _mock_proc(0)
            return _mock_proc(0)

        bad_payload = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "double_subtitles": True,
                                        "wall_of_text": True,
                                        "text_clipping_or_unreadable": True,
                                        "summary": "พบซับซ้อนกันและเกิน 2 บรรทัด",
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    },
                }
            ]
        }

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "ep.mp4"
            short = td_p / "ep_SHORT.mp4"
            thumb = td_p / "ep_thumb.jpg"
            srt = td_p / "ep.srt"
            vid.write_bytes(b"MP4")
            short.write_bytes(b"SHORT")
            Image.new("RGB", (1280, 720), (30, 40, 50)).save(thumb, format="JPEG")
            srt.write_text("1\n00:00:00,000 --> 00:00:30,000\nทดสอบ\n", encoding="utf-8")

            env = {
                "GEMINI_API_KEYS": "AIzaFreeVisionKey1",
                "GEMINI_IMAGE_PAID_KEY": "AIzaPaidKeyForbidden",
                "TELEGRAM_BOT_TOKEN": "123:tok",
                "TELEGRAM_CHAT_ID": "999",
            }
            gem_calls: list[tuple[str, dict]] = []
            tg_calls: list[tuple[str, dict]] = []

            def fake_post_bad(url, **kw):
                if "api.telegram.org" in url:
                    tg_calls.append((url, kw))
                    return _mock_resp(200, {"ok": True})
                gem_calls.append((url, kw))
                return _mock_resp(200, bad_payload)

            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch("qc_gate.subprocess.run", side_effect=fake_subproc),
                mock.patch("requests.post", side_effect=fake_post_bad),
            ):
                res = qg.run_qc_gate(
                    vid,
                    srt,
                    short_path=short,
                    thumb_path=thumb,
                    episode="EP01",
                )

            self.assertFalse(res.passed)
            self.assertTrue(any("double_subtitles" in s for s in res.issues))
            self.assertTrue(any("wall_of_text" in s for s in res.issues))
            self.assertTrue(any("text_clipping_or_unreadable" in s for s in res.issues))
            # Must use gemini-2.5-flash with FREE key only
            self.assertEqual(len(gem_calls), 1)
            gem_url = gem_calls[0][0]
            self.assertIn("gemini-2.5-flash", gem_url)
            self.assertIn("AIzaFreeVisionKey1", gem_url)
            self.assertNotIn("AIzaPaidKeyForbidden", gem_url)
            # Immediate Telegram alert sent on Vision QC failure
            self.assertEqual(len(tg_calls), 1)
            self.assertIn("sendMessage", tg_calls[0][0])
            self.assertIn("QC FAILED", tg_calls[0][1]["data"]["text"])

            # Passing Vision QC returns passed=True and sends no failure alert
            good_payload = {
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "double_subtitles": False,
                                            "wall_of_text": False,
                                            "text_clipping_or_unreadable": False,
                                            "summary": "ภาพและซับคมชัดดี",
                                        },
                                        ensure_ascii=False,
                                    )
                                }
                            ]
                        },
                    }
                ]
            }
            tg_ok_calls: list[tuple[str, dict]] = []

            def fake_post_good(url, **kw):
                if "api.telegram.org" in url:
                    tg_ok_calls.append((url, kw))
                    return _mock_resp(200, {"ok": True})
                return _mock_resp(200, good_payload)

            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch("qc_gate.subprocess.run", side_effect=fake_subproc),
                mock.patch("requests.post", side_effect=fake_post_good),
            ):
                res_ok = qg.run_qc_gate(vid, srt, short_path=short, thumb_path=thumb, episode="EP01")
            self.assertTrue(res_ok.passed)
            self.assertIn("Vision QC: PASS", res_ok.telegram_summary)
            self.assertEqual(tg_ok_calls, [])


class TestMode02QcAndWorkflowArtifacts(unittest.TestCase):
    def test_mode02_vision_qc_rejects_bare_horror_and_cropped_monks(self) -> None:
        import audiobook_qc_agent as qc_ag

        with tempfile.TemporaryDirectory() as td:
            shot_p = Path(td) / "s1.jpg"
            Image.new("RGB", (640, 360), (20, 50, 45)).save(shot_p, format="JPEG")
            seen_rubrics: list[str] = []
            seen_repairs: list[str] = []

            def fake_qc(parts=None, **_kw):
                seen_rubrics.append(str((parts or [{}])[0].get("text") or ""))
                if len(seen_rubrics) == 1:
                    return "", {
                        "ok": True,
                        "value": [
                            {
                                "shot": 1,
                                "reason": "bare horror branches and cropped monk",
                                "fix_prompt": "gnarled bare branches above spooky lotus pond with foreground back-view monk",
                            }
                        ],
                        "model": "mock",
                    }
                return "", {"ok": True, "value": [], "model": "mock"}

            class FakeSMC:
                def generate_flux_image_failfast(self, prompt, out_p, size, *_a):
                    seen_repairs.append(str(prompt))
                    Image.new("RGB", size, (30, 60, 55)).save(out_p, format="JPEG")
                    return True

            with mock.patch.object(qc_ag, "generate_content_with_rotation", side_effect=fake_qc):
                qc_ag.qc_and_repair_shots_vision(
                    [shot_p],
                    ["ต้นพระศรีมหาโพธิ์"],
                    "wide 16:9",
                    "fallback",
                    is_book=False,
                    width=1280,
                    height=720,
                    keys=["AIzaFake"],
                    smc=FakeSMC(),
                    max_rounds=2,
                    qc_profile="",
                )

            rubric = seen_rubrics[0].lower()
            self.assertIn("bare, leafless, skeletal, gnarled, dead, spooky, or horror", rubric)
            self.assertIn("cropped or sliced in half", rubric)
            self.assertIn("sanchi dome is expected and allowed", rubric)
            self.assertIn("duplicate suns/moons", rubric)
            self.assertNotIn("zero buildings", rubric)
            repair = seen_repairs[0].lower()
            self.assertIn("lush full emerald-green leafy bodhi tree canopy", repair)
            self.assertIn("glowing golden full moon", repair)
            self.assertNotIn("gnarled", repair)
            self.assertNotIn("spooky", repair)
            self.assertNotIn("foreground", repair)
            self.assertNotIn("saffron-ochre traditional robes", repair)

    def test_all_content_workflows_upload_delivery_out_after_delivery(self) -> None:
        workflow_checks = {
            "tripitaka_series.yml": ("render-tripitaka", "deliver_tripitaka_clip.py"),
            "history_longform.yml": ("render", "deliver_tripitaka_clip.py"),
            "auto_anime_factory.yml": ("render-episode", "production_delivery.py"),
            "audiobook_factory.yml": ("audiobook-render", "deliver_tripitaka_clip.py"),
            "psych_comedy_2d.yml": ("render", "deliver_dharma_clip.py"),
            "shadian_2d_story.yml": ("render", "deliver_dharma_clip.py"),
            "arcade_asmr_factory.yml": ("run_physics_game", "production_delivery.py"),
            "auto_compilation.yml": ("compile", "auto_compile_longform.py"),
        }
        for wf_name, (job_id, marker_cmd) in workflow_checks.items():
            with self.subTest(workflow=wf_name):
                wf_path = ROOT / ".github" / "workflows" / wf_name
                doc = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
                steps = doc["jobs"][job_id]["steps"]
                marker_idx = next(
                    i for i, st in enumerate(steps) if marker_cmd in str(st.get("run") or "")
                )
                upload_idx = next(
                    (
                        i
                        for i, st in enumerate(steps)
                        if "actions/upload-artifact" in str(st.get("uses") or "")
                        and "_delivery_out/*" in str((st.get("with") or {}).get("path") or "")
                    ),
                    -1,
                )
                self.assertGreaterEqual(upload_idx, 0, f"{wf_name} missing _delivery_out/* upload artifact")
                self.assertGreater(upload_idx, marker_idx, f"{wf_name} uploads _delivery_out/* before {marker_cmd}")


if __name__ == "__main__":
    unittest.main()
