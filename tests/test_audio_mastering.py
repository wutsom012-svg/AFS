# -*- coding: utf-8 -*-
"""Unit tests for scripts/audio_mastering.py (100% mocked FFmpeg)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audio_mastering as am  # noqa: E402


def _mock_proc(returncode: int = 0, stdout: str = "", stderr: str = ""):
    proc = mock.MagicMock()
    proc.returncode = returncode
    proc.stdout = stdout
    proc.stderr = stderr
    return proc


class TestAudioMastering(unittest.TestCase):
    def test_explicit_bgm_uses_sidechain_ducking_and_minus14_lufs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            inp = td_p / "ep01.mp4"
            out = td_p / "ep01_master.mp4"
            bgm = td_p / "bgm.mp3"
            inp.write_bytes(b"fake-mp4")
            bgm.write_bytes(b"x" * 8000)

            def fake_run(cmd, **_kwargs):
                if cmd[0] == "ffprobe":
                    return _mock_proc(0, stdout="62.5\n")
                return _mock_proc(0)

            with mock.patch("audio_mastering.subprocess.run", side_effect=fake_run) as mock_run:
                res = am.normalize_and_duck_audio(inp, out, bgm_path=bgm)

            self.assertTrue(res["bgm_used"])
            self.assertTrue(res["ducking_enabled"])
            self.assertFalse(res["zero_drone_fallback"])
            self.assertEqual(res["bgm_path"], bgm)
            self.assertEqual(res["target_lufs"], -14.0)
            self.assertEqual(res["true_peak_db"], -1.5)

            ffmpeg_calls = [c.args[0] for c in mock_run.call_args_list if c.args[0][0] == "ffmpeg"]
            self.assertEqual(len(ffmpeg_calls), 1)
            cmd = ffmpeg_calls[0]
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(bgm), cmd)
            self.assertIn("-c:v", cmd)
            self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy")

            fc = cmd[cmd.index("-filter_complex") + 1]
            self.assertIn("sidechaincompress=", fc)
            self.assertIn("loudnorm=I=-14:TP=-1.5:LRA=11", fc)
            self.assertIn("alimiter=limit=0.841:level=disabled", fc)
            self.assertIn("aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo", fc)

    def test_auto_pick_local_bgm_by_category(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            dharma_dir = td_p / "dharma"
            anime_dir = td_p / "anime"
            dharma_dir.mkdir()
            anime_dir.mkdir()
            dharma_track = dharma_dir / "calm.mp3"
            anime_track = anime_dir / "epic.mp3"
            dharma_track.write_bytes(b"d" * 6000)
            anime_track.write_bytes(b"a" * 6000)

            picked_dharma = am.resolve_local_bgm(category="dharma", bgm_root=td_p)
            picked_anime = am.resolve_local_bgm(category="anime", bgm_root=td_p)
            self.assertEqual(picked_dharma, dharma_track)
            self.assertEqual(picked_anime, anime_track)

    def test_zero_drone_policy_empty_bgm_pool(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            inp = td_p / "voice.mp4"
            out = td_p / "voice_master.mp4"
            empty_bgm_root = td_p / "empty_bgm"
            empty_bgm_root.mkdir()
            inp.write_bytes(b"fake-video")

            with mock.patch("audio_mastering.subprocess.run", return_value=_mock_proc(0)) as mock_run:
                res = am.normalize_and_duck_audio(inp, out, bgm_root=empty_bgm_root)

            self.assertFalse(res["bgm_used"])
            self.assertFalse(res["ducking_enabled"])
            self.assertTrue(res["zero_drone_fallback"])
            self.assertIsNone(res["bgm_path"])

            cmd = mock_run.call_args.args[0]
            joined = " ".join(cmd).lower()
            self.assertEqual(cmd.count("-i"), 1)
            self.assertNotIn("-stream_loop", cmd)
            self.assertNotIn("sine", joined)
            self.assertNotIn("anoisesrc", joined)
            self.assertNotIn("anullsrc", joined)
            self.assertIn("loudnorm=I=-14:TP=-1.5:LRA=11", cmd[cmd.index("-af") + 1])
            self.assertIn("alimiter=", cmd[cmd.index("-af") + 1])
            self.assertIn("level=disabled", cmd[cmd.index("-af") + 1])

    def test_zero_drone_policy_missing_explicit_bgm_and_no_bgm_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            inp = td_p / "voice.wav"
            out = td_p / "voice_out.wav"
            inp.write_bytes(b"fake-wav")

            with mock.patch("audio_mastering.subprocess.run", return_value=_mock_proc(0)) as mock_run:
                res_missing = am.normalize_and_duck_audio(
                    inp,
                    out,
                    bgm_path=td_p / "does_not_exist.mp3",
                )
            self.assertFalse(res_missing["bgm_used"])
            self.assertTrue(res_missing["zero_drone_fallback"])
            cmd_missing = mock_run.call_args.args[0]
            self.assertEqual(cmd_missing.count("-i"), 1)
            self.assertIn("pcm_s16le", cmd_missing)

            with mock.patch("audio_mastering.subprocess.run", return_value=_mock_proc(0)) as mock_run2:
                res_nobgm = am.normalize_and_duck_audio(inp, td_p / "voice.mp3", auto_pick_bgm=False)
            self.assertFalse(res_nobgm["bgm_used"])
            self.assertFalse(res_nobgm["ducking_enabled"])
            cmd_nobgm = mock_run2.call_args.args[0]
            self.assertIn("libmp3lame", cmd_nobgm)
            self.assertNotIn("-stream_loop", cmd_nobgm)

    def test_in_place_mastering_replaces_via_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            media = td_p / "inplace.mp4"
            media.write_bytes(b"orig")

            def fake_run(cmd, **_kwargs):
                Path(cmd[-1]).write_bytes(b"mastered")
                return _mock_proc(0)

            with mock.patch("audio_mastering.subprocess.run", side_effect=fake_run) as mock_run:
                res = am.normalize_and_duck_audio(media, media, auto_pick_bgm=False)

            self.assertEqual(res["output_path"], media)
            self.assertEqual(media.read_bytes(), b"mastered")
            temp_used = Path(mock_run.call_args.args[0][-1])
            self.assertNotEqual(temp_used, media)
            self.assertFalse(temp_used.exists())

    def test_missing_input_and_ffmpeg_error_raise(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            with self.assertRaises(FileNotFoundError):
                am.normalize_and_duck_audio(td_p / "missing.mp4", td_p / "out.mp4")

            inp = td_p / "in.mp4"
            inp.write_bytes(b"data")
            with mock.patch(
                "audio_mastering.subprocess.run",
                return_value=_mock_proc(1, stderr="Invalid data found"),
            ):
                with self.assertRaises(RuntimeError):
                    am.normalize_and_duck_audio(inp, td_p / "out.mp4", auto_pick_bgm=False)

    def test_cli_main_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            inp = td_p / "in.mp4"
            out = td_p / "out.mp4"
            inp.write_bytes(b"data")
            with mock.patch("audio_mastering.subprocess.run", return_value=_mock_proc(0)):
                rc = am.main(["--input", str(inp), "--output", str(out), "--no-bgm"])
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
