# -*- coding: utf-8 -*-
"""Unit tests for scripts/qc_gate.py (100% mocked FFmpeg, FFprobe & Telegram HTTP)."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import qc_gate as qg  # noqa: E402


def _mock_proc(returncode: int = 0, stdout: str = "", stderr: str = ""):
    proc = mock.MagicMock()
    proc.returncode = returncode
    proc.stdout = stdout
    proc.stderr = stderr
    return proc


VALID_SRT = """1
00:00:00,000 --> 00:00:03,500
สวัสดีครับ ยินดีต้อนรับสู่ตอนใหม่

2
00:00:03,600 --> 00:00:08,200
วันนี้เราจะมาเล่าเรื่องสำคัญ
สองบรรทัดเพื่อทดสอบซับ
"""


def _route_ffmpeg(duration: str = "45.0", silence_err: str = "", volume_err: str = "mean_volume: -14.2 dB\nmax_volume: -1.5 dB\n"):
    def _runner(cmd, **_kwargs):
        if cmd[0] == "ffprobe":
            return _mock_proc(0, stdout=duration)
        af = cmd[cmd.index("-af") + 1] if "-af" in cmd else ""
        if "silencedetect" in af:
            return _mock_proc(0, stderr=silence_err)
        if "volumedetect" in af:
            return _mock_proc(0, stderr=volume_err)
        return _mock_proc(0)

    return _runner


class TestQCGate(unittest.TestCase):
    def test_all_checks_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "EP01.mp4"
            srt = td_p / "EP01.srt"
            vid.write_bytes(b"video-bytes")
            srt.write_text(VALID_SRT, encoding="utf-8")

            with mock.patch("qc_gate.subprocess.run", side_effect=_route_ffmpeg(duration="48.2\n")):
                res = qg.run_qc_gate(vid, srt, episode="EP01")

            self.assertIsInstance(res, qg.QCResult)
            self.assertTrue(res.passed)
            self.assertEqual(res.issues, [])
            self.assertEqual(res.metrics["duration_sec"], 48.2)
            self.assertEqual(res.metrics["max_silence_sec"], 0.0)
            self.assertEqual(res.metrics["srt_cue_count"], 2)
            self.assertEqual(res.metrics["max_volume_db"], -1.5)
            self.assertTrue(res.telegram_summary.startswith("✅ QC PASS | EP01"))

    def test_check_video_duration_failures(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            srt = td_p / "EP01.srt"
            srt.write_text(VALID_SRT, encoding="utf-8")

            # Missing video file
            res_missing = qg.run_qc_gate(td_p / "missing.mp4", srt)
            self.assertFalse(res_missing.passed)
            self.assertTrue(any("ไม่พบไฟล์วิดีโอ" in msg for msg in res_missing.issues))

            # 0-byte video file
            empty_vid = td_p / "empty.mp4"
            empty_vid.write_bytes(b"")
            res_empty = qg.run_qc_gate(empty_vid, srt)
            self.assertFalse(res_empty.passed)
            self.assertTrue(any("0 bytes" in msg for msg in res_empty.issues))

            # ffprobe reports 0.0s
            vid = td_p / "zero.mp4"
            vid.write_bytes(b"bytes")
            with mock.patch("qc_gate.subprocess.run", side_effect=_route_ffmpeg(duration="0.0\n")):
                res_zero = qg.run_qc_gate(vid, srt)
            self.assertFalse(res_zero.passed)
            self.assertTrue(any("มากกว่า 0 วินาที" in msg for msg in res_zero.issues))

            # ffprobe non-zero exit
            with mock.patch(
                "qc_gate.subprocess.run",
                return_value=_mock_proc(1, stderr="moov atom not found"),
            ):
                dur, issues = qg.check_video_duration(vid)
            self.assertIsNone(dur)
            self.assertTrue(issues)

    def test_silencedetect_boundaries_and_eof_trailing_silence(self) -> None:
        # Exactly 3.0s passes
        p_ok = qg.parse_silencedetect_output(
            "[silencedetect] silence_start: 10.0\n[silencedetect] silence_end: 13.0 | silence_duration: 3.0\n",
            max_silence_sec=3.0,
        )
        self.assertEqual(p_ok["abnormal_spans"], [])

        # 3.01s fails
        p_bad = qg.parse_silencedetect_output(
            "[silencedetect] silence_start: 10.0\n[silencedetect] silence_end: 13.01 | silence_duration: 3.01\n",
            max_silence_sec=3.0,
        )
        self.assertEqual(len(p_bad["abnormal_spans"]), 1)

        # Unpaired trailing silence at EOF (total_duration - open_start = 4.5s > 3.0s)
        p_eof = qg.parse_silencedetect_output(
            "[silencedetect] silence_start: 40.5\n",
            max_silence_sec=3.0,
            total_duration=45.0,
        )
        self.assertEqual(len(p_eof["abnormal_spans"]), 1)
        self.assertAlmostEqual(p_eof["abnormal_spans"][0]["duration"], 4.5, places=3)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "sil.mp4"
            srt = td_p / "sil.srt"
            vid.write_bytes(b"bytes")
            srt.write_text(VALID_SRT, encoding="utf-8")

            sil_log = "[silencedetect] silence_start: 5.0\n[silencedetect] silence_end: 9.2 | silence_duration: 4.2\n"
            with mock.patch("qc_gate.subprocess.run", side_effect=_route_ffmpeg(silence_err=sil_log)):
                res = qg.run_qc_gate(vid, srt)
            self.assertFalse(res.passed)
            self.assertTrue(any("4.20" in msg for msg in res.issues))

    def test_srt_validation_cases(self) -> None:
        meta_ok, issues_ok = qg.validate_srt_content(VALID_SRT)
        self.assertEqual(meta_ok["cue_count"], 2)
        self.assertEqual(issues_ok, [])

        bad_cases = {
            "empty": "   \n\n  ",
            "bad_index": "abc\n00:00:00,000 --> 00:00:02,000\nสวัสดี\n",
            "bad_timestamp": "1\n00:00 --> 00:02\nสวัสดี\n",
            "end_before_start": "1\n00:00:05,000 --> 00:00:03,000\nสวัสดี\n",
            "missing_text": "1\n00:00:00,000 --> 00:00:02,000\n",
            "backwards_order": (
                "1\n00:00:05,000 --> 00:00:07,000\nข้อหนึ่ง\n\n"
                "2\n00:00:02,000 --> 00:00:04,000\nข้อสอง\n"
            ),
        }
        for label, bad_text in bad_cases.items():
            with self.subTest(case=label):
                _, errs = qg.validate_srt_content(bad_text)
                self.assertTrue(errs, msg=f"Expected SRT error for {label}")

        with tempfile.TemporaryDirectory() as td:
            _, errs = qg.validate_srt_file(Path(td) / "missing.srt")
            self.assertTrue(errs)

    def test_audio_peak_clipping_and_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "v.mp4"
            srt = td_p / "v.srt"
            vid.write_bytes(b"bytes")
            srt.write_text(VALID_SRT, encoding="utf-8")

            # Exactly 0.0 dB passes
            with mock.patch(
                "qc_gate.subprocess.run",
                side_effect=_route_ffmpeg(volume_err="mean_volume: -14.0 dB\nmax_volume: 0.0 dB\n"),
            ):
                res_exact = qg.run_qc_gate(vid, srt)
            self.assertTrue(res_exact.passed)

            # +0.5 dB clips and fails
            with mock.patch(
                "qc_gate.subprocess.run",
                side_effect=_route_ffmpeg(volume_err="mean_volume: -10.0 dB\nmax_volume: +0.5 dB\n"),
            ):
                res_clip = qg.run_qc_gate(vid, srt)
            self.assertFalse(res_clip.passed)
            self.assertTrue(any("clipping" in msg for msg in res_clip.issues))

            # Missing max_volume fails
            with mock.patch("qc_gate.subprocess.run", side_effect=_route_ffmpeg(volume_err="no volume stats\n")):
                res_none = qg.run_qc_gate(vid, srt)
            self.assertFalse(res_none.passed)
            self.assertTrue(any("max_volume" in msg for msg in res_none.issues))

    def test_multi_failure_summary_and_telegram_alert(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "bad.mp4"
            srt = td_p / "bad.srt"
            vid.write_bytes(b"bytes")
            srt.write_text("   ", encoding="utf-8")

            with mock.patch(
                "qc_gate.subprocess.run",
                side_effect=_route_ffmpeg(
                    duration="0.0\n",
                    silence_err="[silencedetect] silence_start: 1.0\n[silencedetect] silence_end: 5.5 | silence_duration: 4.5\n",
                    volume_err="mean_volume: -8.0 dB\nmax_volume: 1.2 dB\n",
                ),
            ):
                res = qg.run_qc_gate(vid, srt, episode="EP09")

            self.assertFalse(res.passed)
            self.assertEqual(len(res.issues), 4)
            self.assertTrue(res.telegram_summary.startswith("❌ QC FAILED | EP09"))
            self.assertNotIn("??", res.telegram_summary)
            self.assertNotIn("!!", res.telegram_summary)

            # Telegram alert skips cleanly when creds are unset
            with mock.patch.dict(os.environ, {}, clear=True), mock.patch("qc_gate.requests.post") as mock_post:
                self.assertFalse(qg.send_qc_telegram_alert(res))
                mock_post.assert_not_called()

            # Telegram alert posts summary when creds are set
            ok_resp = mock.MagicMock()
            ok_resp.status_code = 200
            with mock.patch("qc_gate.requests.post", return_value=ok_resp) as mock_post:
                self.assertTrue(qg.send_qc_telegram_alert(res, bot_token="123:ABC", chat_id="-1001"))
            mock_post.assert_called_once()
            self.assertEqual(mock_post.call_args.kwargs["data"]["chat_id"], "-1001")

            # Telegram alert redacts bot token on exception
            err_buf = io.StringIO()
            with mock.patch(
                "qc_gate.requests.post",
                side_effect=RuntimeError("boom https://api.telegram.org/bot123:SECRET/sendMessage"),
            ), redirect_stdout(err_buf):
                self.assertFalse(qg.send_qc_telegram_alert(res, bot_token="123:SECRET", chat_id="-1001"))
            self.assertNotIn("123:SECRET", err_buf.getvalue())
            self.assertIn("bot***", err_buf.getvalue())

    def test_cli_exit_codes_and_json_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "ep.mp4"
            srt = td_p / "ep.srt"
            vid.write_bytes(b"bytes")
            srt.write_text(VALID_SRT, encoding="utf-8")

            buf = io.StringIO()
            with mock.patch("qc_gate.subprocess.run", side_effect=_route_ffmpeg(duration="30.0\n")), redirect_stdout(buf):
                rc_ok = qg.main(["--video", str(vid), "--srt", str(srt), "--episode", "EP01", "--json"])
            self.assertEqual(rc_ok, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["passed"])

            with mock.patch(
                "qc_gate.subprocess.run",
                side_effect=_route_ffmpeg(volume_err="max_volume: 0.8 dB\n"),
            ), redirect_stdout(io.StringIO()):
                rc_fail = qg.main(["--video", str(vid), "--srt", str(srt), "--episode", "EP01"])
            self.assertEqual(rc_fail, 1)

    def test_capture_video_frames_skips_near_black_frame(self) -> None:
        import base64
        from PIL import Image, ImageStat

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "anim.mp4"
            vid.write_bytes(b"fake-video")
            seen_ts: list[float] = []

            def _fake_run(cmd, **_kwargs):
                if cmd[0] == "ffprobe":
                    return _mock_proc(0, stdout="10.0\n")
                ss_idx = cmd.index("-ss") + 1
                ts = float(cmd[ss_idx])
                seen_ts.append(ts)
                out_path = Path(cmd[-1])
                # Near-black frame at 7.0s (70% of 10s), bright frame at 7.5s (+0.5 offset)
                color = (5, 5, 5) if abs(ts - 7.0) < 0.05 else (180, 180, 180)
                Image.new("RGB", (16, 16), color=color).save(out_path, format="JPEG")
                return _mock_proc(0)

            with mock.patch("qc_gate.subprocess.run", side_effect=_fake_run):
                frames = qg._capture_video_frames_b64(vid, 540, td_p, "main_video", sample_count=2)

            self.assertEqual(len(frames), 2)
            # First target (3.0s) succeeds immediately; second (7.0s) retries and picks 7.5s
            self.assertEqual(frames[0][0], "main_video_frame_1@3.0s")
            self.assertEqual(frames[1][0], "main_video_frame_2@7.5s")
            self.assertIn(7.0, seen_ts)
            self.assertIn(7.5, seen_ts)
            recovered_img = Image.open(io.BytesIO(base64.b64decode(frames[1][1]))).convert("L")
            self.assertGreaterEqual(ImageStat.Stat(recovered_img).mean[0], 18.0)

    def test_capture_video_frames_falls_back_to_brightest_when_all_dark(self) -> None:
        import base64
        from PIL import Image, ImageStat

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "dark.mp4"
            vid.write_bytes(b"fake-video")

            def _fake_run(cmd, **_kwargs):
                if cmd[0] == "ffprobe":
                    return _mock_proc(0, stdout="10.0\n")
                ts = float(cmd[cmd.index("-ss") + 1])
                out_path = Path(cmd[-1])
                val = 12 if abs(ts - 4.5) < 0.05 else 3
                Image.new("RGB", (16, 16), color=(val, val, val)).save(out_path, format="JPEG")
                return _mock_proc(0)

            with mock.patch("qc_gate.subprocess.run", side_effect=_fake_run):
                frames = qg._capture_video_frames_b64(vid, 540, td_p, "clip", sample_count=1)

            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0][0], "clip_frame_1@4.5s")
            recovered_img = Image.open(io.BytesIO(base64.b64decode(frames[0][1]))).convert("L")
            self.assertGreater(ImageStat.Stat(recovered_img).mean[0], 8.0)

    def test_visual_qc_prompt_excludes_top_bullet_cards(self) -> None:
        from PIL import Image

        captured_prompt: dict[str, str] = {}

        def _fake_gen(**kwargs):
            captured_prompt["text"] = kwargs["parts"][0]["text"]
            return "", {
                "ok": True,
                "model": "gemini-3.1-flash-lite",
                "value": {
                    "double_subtitles": False,
                    "wall_of_text": False,
                    "text_clipping_or_unreadable": False,
                    "summary": "ปกติ",
                },
            }

        with tempfile.TemporaryDirectory() as td:
            thumb = Path(td) / "thumb.jpg"
            Image.new("RGB", (64, 64), (40, 60, 80)).save(thumb, format="JPEG")
            with mock.patch("gemini_client.generate_content_with_rotation", side_effect=_fake_gen):
                res = qg.run_visual_qc(thumb_path=thumb, keys=["fake-free-key"])

        self.assertTrue(res["passed"])
        self.assertIn("ไม่นับการ์ดสรุปหัวข้อ/บูลเล็ต", captured_prompt["text"])
        self.assertIn("ซับไตเติลคำบรรยายด้านล่าง", captured_prompt["text"])


if __name__ == "__main__":
    unittest.main()
