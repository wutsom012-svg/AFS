# -*- coding: utf-8 -*-
"""Unit tests for scripts/auto_highlight_cutter.py (100% mocked API & FFmpeg)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_highlight_cutter as ahc  # noqa: E402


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


SAMPLE_SRT = """1
00:00:00,000 --> 00:00:15,000
เปิดเรื่องราวของอาณาจักรโบราณที่กำลังเผชิญวิกฤตใหญ่

2
00:00:15,000 --> 00:00:35,000
ทุกคนคิดว่าเหตุการณ์จะสงบลง แต่แล้วความลับก็ถูกเปิดเผย

3
00:00:35,000 --> 00:00:55,000
ทำไมประตูต้องห้ามจึงเปิดออกเองในคืนพระจันทร์เต็มดวง

4
00:00:55,000 --> 00:01:20,000
ทว่าสิ่งที่รออยู่ด้านหลังกลับไม่ใช่คำตอบที่ใครคาดคิด

5
00:01:20,000 --> 00:01:55,000
ชะตาของเมืองทั้งเมืองกำลังจะเปลี่ยนไปตลอดกาล
"""


class TestAutoHighlightCutter(unittest.TestCase):
    def test_longform_mode_filtering_and_skip(self) -> None:
        for mode in ("01", "1", "02", "03", "09", "AUDIOBOOK", "TRIPITAKA_SERIES", "HISTORY_LONGFORM", "AUTO_ANIME"):
            self.assertTrue(ahc.is_longform_mode(mode), msg=f"Expected longform: {mode}")
        for mode in ("05", "07", "92"):
            self.assertFalse(ahc.is_longform_mode(mode), msg=f"Expected non-longform: {mode}")

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "ep.mp4"
            vid.write_bytes(b"fake")
            with mock.patch("gemini_client.requests.post") as mock_post, mock.patch(
                "auto_highlight_cutter.subprocess.run"
            ) as mock_run:
                res = ahc.cut_highlight_short(
                    vid,
                    None,
                    td_p / "out",
                    episode="EP05",
                    mode="05",
                )
            self.assertTrue(res["skipped"])
            self.assertIsNone(res["output_path"])
            mock_post.assert_not_called()
            mock_run.assert_not_called()

    def test_gemini_selection_uses_free_key_and_skips_thoughts(self) -> None:
        gemini_payload = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"text": "internal thought must be ignored", "thought": True},
                            {
                                "text": json.dumps(
                                    {
                                        "start_sec": 35.0,
                                        "end_sec": 80.0,
                                        "hook_text": "ประตูต้องห้ามเปิดเอง??",
                                        "cta_text": "ดูตอนเต็มได้ที่ช่อง!!",
                                        "reason": "เปิดปมแรงและจบค้างคา",
                                    },
                                    ensure_ascii=False,
                                )
                            },
                        ]
                    },
                }
            ]
        }
        env = {
            "GEMINI_API_KEYS": "AIzaFreeHighlight111, AIzaBlockedNOXA",
            "GEMINI_IMAGE_PAID_KEY": "AIzaPaidKey999",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch(
            "gemini_client.requests.post", return_value=_mock_resp(200, gemini_payload)
        ) as mock_post:
            hl = ahc.select_highlight_segment(
                srt_text=SAMPLE_SRT,
                mode="09",
                title="ประตูต้องห้าม",
                total_duration=115.0,
            )

        mock_post.assert_called_once()
        called_url = mock_post.call_args.args[0]
        self.assertIn(ahc.HIGHLIGHT_GEMINI_MODEL, called_url)
        self.assertIn("AIzaFreeHighlight111", called_url)
        self.assertNotIn("NOXA", called_url)
        self.assertNotIn("AIzaPaidKey999", called_url)

        self.assertEqual(hl["source"], f"gemini:{ahc.HIGHLIGHT_GEMINI_MODEL}")
        self.assertEqual(hl["start_sec"], 35.0)
        self.assertEqual(hl["end_sec"], 80.0)
        self.assertGreaterEqual(hl["duration_sec"], 35.0)
        self.assertLessEqual(hl["duration_sec"], 55.0)
        self.assertNotIn("??", hl["hook_text"])
        self.assertNotIn("!!", hl["cta_text"])

    def test_window_clamping_edge_cases(self) -> None:
        # Too short -> expanded to 35s
        s, e = ahc.normalize_highlight_window(40.0, 50.0, 120.0)
        self.assertAlmostEqual(e - s, 35.0, places=3)
        self.assertEqual(s, 40.0)

        # Too long -> trimmed to 55s
        s, e = ahc.normalize_highlight_window(10.0, 95.0, 120.0)
        self.assertAlmostEqual(e - s, 55.0, places=3)
        self.assertEqual(s, 10.0)
        self.assertEqual(e, 65.0)

        # Near EOF too short -> shifts start earlier to hit 35s
        s, e = ahc.normalize_highlight_window(110.0, 120.0, 120.0)
        self.assertAlmostEqual(e - s, 35.0, places=3)
        self.assertEqual(e, 120.0)

        # Video shorter than 35s -> clamped to full duration
        s, e = ahc.normalize_highlight_window(5.0, 20.0, 22.0)
        self.assertEqual((s, e), (0.0, 22.0))

        # MM:SS string parsing
        self.assertAlmostEqual(ahc._parse_time_value("01:15.5"), 75.5, places=3)
        self.assertAlmostEqual(ahc._parse_time_value("00:01:02,250"), 62.25, places=3)

    def test_fallback_when_no_keys_or_api_error(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch(
            "gemini_client.requests.post"
        ) as mock_post:
            hl = ahc.select_highlight_segment(
                srt_text=SAMPLE_SRT,
                mode="01",
                title="เรื่องทดสอบ",
                total_duration=115.0,
            )
        mock_post.assert_not_called()
        self.assertEqual(hl["source"], "fallback")
        self.assertGreaterEqual(hl["duration_sec"], 35.0)
        self.assertLessEqual(hl["duration_sec"], 55.0)

        with mock.patch.dict(os.environ, {"GEMINI_API_KEYS": "AIzaFreeTest"}, clear=True), mock.patch(
            "gemini_client.requests.post", return_value=_mock_resp(500, text="server error")
        ):
            hl_err = ahc.select_highlight_segment(
                srt_text=SAMPLE_SRT,
                mode="03",
                title="ประวัติศาสตร์",
                total_duration=115.0,
            )
        self.assertEqual(hl_err["source"], "fallback")
        self.assertGreaterEqual(hl_err["duration_sec"], 35.0)
        self.assertLessEqual(hl_err["duration_sec"], 55.0)

    def test_safe_zone_geometry_and_ass_generation(self) -> None:
        sz = ahc.compute_safe_zone_9x16(1080, 1920)
        self.assertGreaterEqual(sz.margin_bottom_px, 480)
        self.assertGreaterEqual(sz.margin_right_px, 162)
        self.assertEqual(sz.safe_y_max, 1920 - sz.margin_bottom_px)
        self.assertEqual(sz.safe_x_max, 1080 - sz.margin_right_px)

        # Valid box passes
        ahc.validate_box_in_safe_zone(60, 1200, 800, 200, width=1080, height=1920)

        # Violating bottom safe zone (< 25%) raises ValueError
        with self.assertRaises(ValueError):
            ahc.validate_box_in_safe_zone(60, 1300, 800, 200, width=1080, height=1920)

        # Violating right safe zone (< 15%) raises ValueError
        with self.assertRaises(ValueError):
            ahc.validate_box_in_safe_zone(200, 1000, 750, 100, width=1080, height=1920)

        entries = ahc.parse_srt(SAMPLE_SRT)
        sliced = ahc.slice_srt_entries(entries, 35.0, 80.0)
        self.assertTrue(len(sliced) >= 2)
        self.assertEqual(sliced[0]["index"], 1)
        self.assertEqual(sliced[0]["start_sec"], 0.0)
        self.assertLessEqual(sliced[-1]["end_sec"], 45.0)

        with tempfile.TemporaryDirectory() as td:
            ass_p = ahc.write_safe_zone_ass(sliced, Path(td) / "test.ass", width=1080, height=1920)
            txt = ass_p.read_text(encoding="utf-8")
            self.assertIn("PlayResX: 1080", txt)
            self.assertIn("PlayResY: 1920", txt)
            self.assertIn("Dialogue: 0,", txt)

            style_line = next(ln for ln in txt.splitlines() if ln.startswith("Style: Default,"))
            parts = style_line.split(",")
            margin_r = int(parts[20])
            margin_v = int(parts[21])
            self.assertGreaterEqual(margin_r, 162)
            self.assertGreaterEqual(margin_v, 480)

            with self.assertRaises(ValueError):
                ahc.write_safe_zone_ass(sliced, Path(td) / "bad_r.ass", margin_r=100)
            with self.assertRaises(ValueError):
                ahc.write_safe_zone_ass(sliced, Path(td) / "bad_v.ass", margin_v=300)

    def test_cut_highlight_short_builds_expected_ffmpeg_command(self) -> None:
        gemini_payload = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "start_sec": 30.0,
                                        "end_sec": 75.0,
                                        "hook_text": "ความจริงที่ถูกซ่อน",
                                        "cta_text": "กดดูตอนเต็มที่ช่อง",
                                        "reason": "จังหวะลุ้นสุด",
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    },
                }
            ]
        }

        def fake_run(cmd, **_kwargs):
            if cmd[0] == "ffprobe":
                return _mock_proc(0, stdout="115.0\n")
            return _mock_proc(0)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "EP01_full.mp4"
            srt = td_p / "EP01_full.srt"
            out_dir = td_p / "out"
            vid.write_bytes(b"fake-video")
            srt.write_text(SAMPLE_SRT, encoding="utf-8")

            with mock.patch("gemini_client.requests.post", return_value=_mock_resp(200, gemini_payload)), mock.patch(
                "auto_highlight_cutter.subprocess.run", side_effect=fake_run
            ) as mock_run:
                res = ahc.cut_highlight_short(
                    vid,
                    srt,
                    out_dir,
                    episode="EP01",
                    mode="01",
                    keys=["AIzaFreeKey1"],
                )

            self.assertFalse(res["skipped"])
            self.assertEqual(res["output_path"], out_dir / "EP01_SHORT.mp4")
            self.assertEqual(res["short_srt_path"], out_dir / "EP01_SHORT.srt")
            self.assertTrue(res["short_srt_path"].is_file())

            ffmpeg_calls = [c.args[0] for c in mock_run.call_args_list if c.args[0][0] == "ffmpeg"]
            self.assertEqual(len(ffmpeg_calls), 1)
            cmd = ffmpeg_calls[0]
            self.assertIn("-ss", cmd)
            self.assertEqual(cmd[cmd.index("-ss") + 1], "35.000")
            self.assertEqual(cmd[cmd.index("-t") + 1], "45.000")
            self.assertEqual(cmd[-1], str(out_dir / "EP01_SHORT.mp4"))

            fc = cmd[cmd.index("-filter_complex") + 1]
            self.assertIn("scale=-1:1920,crop=1080:1920", fc)
            self.assertNotIn("boxblur", fc)
            self.assertIn("subtitles=", fc)
            self.assertNotIn("drawtext=", fc)
            sz = ahc.compute_safe_zone_9x16(1080, 1920)
            self.assertGreaterEqual(sz.margin_right_px, 164)
            self.assertGreaterEqual(sz.margin_bottom_px, 350)

    def test_partial_cue_slicing_and_no_orphan_thai_prefix(self) -> None:
        long_entries = [
            {"index": 1, "start_sec": 0.0, "end_sec": 40.0, "text": "เมื่อมีความทุกข์กาย ความทุกข์ใจ ความโศกเศร้า และความคับแค้นใจ จึงควรฝึกใจให้สงบเย็น"},
        ]
        partial = ahc.slice_srt_entries(long_entries, 10.0, 22.0)
        self.assertEqual(len(partial), 1)
        self.assertLess(len(partial[0]["text"]), len(long_entries[0]["text"]))

        # Wrap/rechunk must not leave a trailing lone 'ความ' orphan cue
        orphan_entries = [
            {
                "index": 1,
                "start_sec": 0.0,
                "end_sec": 12.0,
                "text": "เมื่อมีภพจึงเกิดการเกิด และเมื่อมีการเกิด ความแก่ ความตาย ความ",
            }
        ]
        rechunked = ahc.rechunk_srt_entries_for_vertical(orphan_entries, max_chars_per_line=20, max_lines=2)
        self.assertTrue(rechunked)
        last_txt = rechunked[-1]["text"].replace("\n", "").replace(" ", "")
        self.assertNotEqual(last_txt, "ความ")

        # tripitaka_audiobook_engine._thai_word_split_long must not end a chunk on bare 'ความ'
        import tripitaka_audiobook_engine as ab

        sample = "ความทุกข์เกิดขึ้นเพราะไม่รู้ ความโศกเศร้า ความคร่ำครวญ ความคับแค้นใจย่อมตามมา"
        parts = ab._thai_word_split_long(sample, 34)
        for p in parts:
            self.assertFalse(p.endswith(" ความ"), f"Dangling ความ at end of chunk: {p!r}")

    def test_cli_main_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "ep.mp4"
            srt = td_p / "ep.srt"
            out_dir = td_p / "out"
            vid.write_bytes(b"fake")
            srt.write_text(SAMPLE_SRT, encoding="utf-8")

            with mock.patch.dict(os.environ, {}, clear=True), mock.patch(
                "auto_highlight_cutter.subprocess.run",
                side_effect=lambda cmd, **_: _mock_proc(0, stdout="115.0\n" if cmd[0] == "ffprobe" else ""),
            ):
                rc = ahc.main(
                    [
                        "--video",
                        str(vid),
                        "--srt",
                        str(srt),
                        "--episode",
                        "EP09",
                        "--mode",
                        "09",
                        "--output-dir",
                        str(out_dir),
                    ]
                )
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
