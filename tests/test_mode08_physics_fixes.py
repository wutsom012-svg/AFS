# -*- coding: utf-8 -*-
"""Offline unit tests for Mode 08 physics canvas guard, continuous audio, 1080x1920, and pythainlp wiring."""
from __future__ import annotations

import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import physics_hydrogen_render as phr  # noqa: E402


def _jpg_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class TestMode08PhysicsFixes(unittest.TestCase):
    def test_default_portrait_resolution_is_1080x1920(self) -> None:
        self.assertEqual(phr.W, 1080)
        self.assertEqual(phr.H, 1920)
        self.assertIn("_scale = Math.min(W, H) / 720.0", phr.FALLBACK_JS)

    def test_check_physics_frames_active_rejects_blank_and_static_and_accepts_motion(self) -> None:
        # 1) Blank dark canvas with top header only (reproduces Run 52580614699)
        blank_frames = []
        for _ in range(4):
            im = Image.new("RGB", (360, 640), (10, 12, 20))
            dr = ImageDraw.Draw(im)
            dr.rectangle([(80, 20), (280, 60)], fill=(255, 255, 255))
            blank_frames.append(_jpg_bytes(im))
        ok_blank, reason_blank = phr._check_physics_frames_active(blank_frames)
        self.assertFalse(ok_blank)
        self.assertTrue(reason_blank)

        # 2) Non-blank static playfield (zero motion)
        static_im = Image.new("RGB", (360, 640), (15, 20, 40))
        dr = ImageDraw.Draw(static_im)
        dr.ellipse([(80, 200), (280, 400)], outline=(0, 245, 255), width=8)
        static_bytes = _jpg_bytes(static_im)
        ok_static, reason_static = phr._check_physics_frames_active([static_bytes, static_bytes, static_bytes, static_bytes])
        self.assertFalse(ok_static)
        self.assertTrue(reason_static)

        # 3) Animated playfield (bright moving ball inside rings)
        anim_frames = []
        for idx in range(4):
            im = Image.new("RGB", (360, 640), (15, 20, 40))
            dr = ImageDraw.Draw(im)
            dr.ellipse([(70, 190), (290, 410)], outline=(0, 245, 255), width=8)
            bx = 110 + idx * 45
            by = 250 + idx * 25
            dr.ellipse([(bx, by), (bx + 40, by + 40)], fill=(255, 240, 100))
            anim_frames.append(_jpg_bytes(im))
        ok_anim, reason_anim = phr._check_physics_frames_active(anim_frames)
        self.assertTrue(ok_anim, f"Expected animated frames to pass, got: {reason_anim}")

    def test_synthesize_audio_eliminates_long_silence_gaps(self) -> None:
        sparse_events = [
            {"t": 0.0, "type": "note", "freq": 440.0, "dur": 0.2, "gain": 0.25},
            {"t": 22.0, "type": "note", "freq": 523.25, "dur": 0.2, "gain": 0.25},
            {"t": 28.0, "type": "bass", "gain": 0.30},
        ]
        filled = phr.ensure_continuous_sfx_events(sparse_events, 30.0, max_gap_sec=2.0)
        self.assertGreater(len(filled), len(sparse_events))

        with tempfile.TemporaryDirectory() as td:
            wav_p = Path(td) / "out.wav"
            phr.synthesize_audio_from_events(sparse_events, 30.0, wav_p)
            self.assertTrue(wav_p.is_file() and wav_p.stat().st_size > 100000)
            if not shutil.which("ffmpeg"):
                self.skipTest("ffmpeg required for silencedetect verification")

            r = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-nostats",
                    "-i",
                    str(wav_p),
                    "-af",
                    "silencedetect=noise=-45dB:d=3.0",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("silence_duration", r.stderr)

    def test_workflows_install_pythainlp_and_use_physics_title(self) -> None:
        wf08_raw = (ROOT / ".github" / "workflows" / "arcade_asmr_factory.yml").read_text(encoding="utf-8")
        wf08 = yaml.safe_load(wf08_raw)
        self.assertIn("jobs", wf08)
        for job_name in ("run_math_battle", "run_physics_game", "run_cooking_asmr"):
            steps_txt = "\n".join(str(st.get("run", "")) for st in wf08["jobs"][job_name]["steps"])
            self.assertIn("pythainlp", steps_txt, f"Missing pythainlp in {job_name}")
        post_steps = [
            st for st in wf08["jobs"]["run_physics_game"]["steps"] if "Post-Production Suite" in str(st.get("name", ""))
        ]
        self.assertTrue(post_steps)
        self.assertIn("PHYSICS_TITLE", str(post_steps[0].get("env", {}).get("CLIP_TITLE", "")))

        wf92_raw = (ROOT / ".github" / "workflows" / "auto_compilation.yml").read_text(encoding="utf-8")
        wf92 = yaml.safe_load(wf92_raw)
        steps92 = "\n".join(str(st.get("run", "")) for st in wf92["jobs"]["compile"]["steps"])
        self.assertIn("pythainlp", steps92)


if __name__ == "__main__":
    unittest.main()
