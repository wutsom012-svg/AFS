# -*- coding: utf-8 -*-
"""
Unit tests for second-by-second verified fixes:
1. Acoustic F0 Pitch/Gender Gate (`estimate_median_f0_hz` + `_analyze_wav_health(..., expected_gender=...)`)
   and Mode 07 / Mode 12 grounded-male retry (`Charon`/`Orus`) + Edge-TTS (`th-TH-NiwatNeural`) fallback
   + Mode 12 opening line `ทั้งที่` / `วินาทีก่อน` subtitle integrity.
2. Mode 07 visual fixes: zero ghost opacity (`opacity:1` on `.is-listening`), zero white/yellow halo glow,
   and clean Thai subtitle spacing (`normalize_thai_subtitle_spacing`, `split_thai_karaoke_chunks`, `karaoke_sync.js`).
3. Mode 12 Close-up edge-character hiding (`scale >= 1.18`) and `spotlight_monologue` speaker handoff.
"""
from __future__ import annotations

import io
import math
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import asset_scene_director as asd  # noqa: E402
import audiobook_qc_agent as qc  # noqa: E402
import shared_media_core as smc  # noqa: E402
import single_shot_tts as sst  # noqa: E402
from engine.cutout_drama import audio_mixer as am12  # noqa: E402
from engine.cutout_drama import scene_renderer as sr12  # noqa: E402
from engine.cutout_drama import story_writer as sw12  # noqa: E402


def _write_voiced_wav(path: Path, freq_hz: float, dur_sec: float = 2.0, sr: int = 24000, amp: float = 0.25) -> None:
    """Write a synthetic voiced-like harmonic WAV with exact fundamental frequency `freq_hz`."""
    t = np.linspace(0.0, dur_sec, int(sr * dur_sec), dtype=np.float32)
    sig = (
        0.65 * np.sin(2.0 * math.pi * freq_hz * t)
        + 0.25 * np.sin(2.0 * math.pi * 2.0 * freq_hz * t)
        + 0.10 * np.sin(2.0 * math.pi * 3.0 * freq_hz * t)
    )
    pcm = (np.clip(sig * amp, -0.95, 0.95) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class TestAcousticF0PitchGenderGate(unittest.TestCase):
    def test_estimate_median_f0_and_gender_gate_male_and_female(self) -> None:
        sample_text = "วันนี้เราจะมาดูวิธีวางแผนอ่านหนังสือสอบกันครับ"
        with tempfile.TemporaryDirectory() as td:
            male_wav = Path(td) / "male_120hz.wav"
            female_wav = Path(td) / "female_200hz.wav"
            _write_voiced_wav(male_wav, 120.0, dur_sec=2.0, sr=48000)
            _write_voiced_wav(female_wav, 200.0, dur_sec=2.0, sr=48000)

            f0_male = qc.estimate_median_f0_hz(male_wav)
            f0_female = qc.estimate_median_f0_hz(female_wav)
            self.assertAlmostEqual(f0_male, 120.0, delta=3.0)
            self.assertAlmostEqual(f0_female, 200.0, delta=3.0)

            # expected_gender="male": 120 Hz PASSES, 200 Hz FAILS
            ok_m_pass, r_m_pass, _ = qc._analyze_wav_health(male_wav, sample_text, qc_profile="MODE12", expected_gender="male")
            self.assertTrue(ok_m_pass, f"120 Hz male should pass: {r_m_pass}")

            ok_m_fail, r_m_fail, _ = qc._analyze_wav_health(female_wav, sample_text, qc_profile="MODE12", expected_gender="male")
            self.assertFalse(ok_m_fail, "200 Hz voiced signal must fail male pitch gate")
            self.assertIn("165.0Hz", r_m_fail)

            # expected_gender="female": 200 Hz PASSES, 120 Hz FAILS
            ok_f_pass, r_f_pass, _ = qc._analyze_wav_health(female_wav, sample_text, qc_profile="MODE12", expected_gender="female")
            self.assertTrue(ok_f_pass, f"200 Hz female should pass: {r_f_pass}")

            ok_f_fail, r_f_fail, _ = qc._analyze_wav_health(male_wav, sample_text, qc_profile="MODE12", expected_gender="female")
            self.assertFalse(ok_f_fail, "120 Hz voiced signal must fail female pitch gate")
            self.assertIn("155.0Hz", r_f_fail)

    def test_mode07_pitch_gate_retries_grounded_male_and_falls_back_to_edge_niwat(self) -> None:
        voices_tried: list[str] = []

        def fake_gem_retry_pass(_txt: str, voice_name: str, out_wav: Path, **_kw) -> bool:
            voices_tried.append(voice_name)
            # First attempt (Fenrir) drifts to 235 Hz female; grounded retry (Charon) returns 118 Hz male
            hz = 235.0 if voice_name == "Fenrir" else 118.0
            _write_voiced_wav(out_wav, hz, dur_sec=2.0, sr=24000)
            return True

        def fake_postproc(src_audio: Path, out_wav: Path, **_kw) -> None:
            shutil.copyfile(src_audio, out_wav)

        def fake_subproc(cmd, **_kw):
            Path(cmd[-1]).write_bytes(b"ID3" + b"\x00" * 3000)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as td:
            out_mp3 = Path(td) / "ton.mp3"
            buf = io.StringIO()
            with (
                redirect_stdout(buf),
                mock.patch.object(smc, "gemini_tts_with_cooldown", side_effect=fake_gem_retry_pass),
                mock.patch.object(smc, "postprocess_tts_to_wav", side_effect=fake_postproc),
                mock.patch.object(asd.subprocess, "run", side_effect=fake_subproc),
            ):
                ok, eng = asd._synthesize_scene_voice_mp3("เฮ้ย มีทางรวยเร็วไหมเพื่อน", out_mp3, speaker="ton")

            self.assertTrue(ok)
            self.assertEqual(voices_tried, ["Fenrir", "Charon"])
            self.assertEqual(eng, "gemini:Charon")
            self.assertIn("median_f0_hz=", buf.getvalue())

        # Now verify Edge-TTS (th-TH-NiwatNeural) fallback when BOTH primary and grounded retry drift > 165 Hz
        voices_tried_fb: list[str] = []
        edge_voices_used: list[str] = []

        def fake_gem_always_high(_txt: str, voice_name: str, out_wav: Path, **_kw) -> bool:
            voices_tried_fb.append(voice_name)
            _write_voiced_wav(out_wav, 238.0, dur_sec=2.0, sr=24000)
            return True

        def fake_edge(_txt: str, out_p: Path, *, voice: str, **_kw) -> bool:
            edge_voices_used.append(voice)
            _write_voiced_wav(out_p, 122.0, dur_sec=2.0, sr=24000)
            return True

        with tempfile.TemporaryDirectory() as td:
            out_mp3 = Path(td) / "ton_fb.mp3"
            buf2 = io.StringIO()
            with (
                redirect_stdout(buf2),
                mock.patch.object(smc, "gemini_tts_with_cooldown", side_effect=fake_gem_always_high),
                mock.patch.object(smc, "synthesize_edge_tts_safe", side_effect=fake_edge),
                mock.patch.object(smc, "postprocess_tts_to_wav", side_effect=fake_postproc),
                mock.patch.object(asd.subprocess, "run", side_effect=fake_subproc),
            ):
                ok2, eng2 = asd._synthesize_scene_voice_mp3("เฮ้ย มีทางรวยเร็วไหมเพื่อน", out_mp3, speaker="ton")

            self.assertTrue(ok2)
            self.assertEqual(voices_tried_fb, ["Fenrir", "Charon"])
            self.assertEqual(edge_voices_used, ["th-TH-NiwatNeural"])
            self.assertEqual(eng2, "edge:th-TH-NiwatNeural")
            self.assertIn("median_f0_hz=", buf2.getvalue())

    def test_mode12_pitch_gate_retries_grounded_male_and_falls_back_to_edge_niwat(self) -> None:
        sr = am12.SAMPLE_RATE
        t = np.linspace(0.0, 1.8, int(sr * 1.8), dtype=np.float32)
        high_arr = (0.3 * np.sin(2.0 * math.pi * 195.0 * t)).astype(np.float32)
        male_arr = (0.3 * np.sin(2.0 * math.pi * 118.0 * t)).astype(np.float32)

        gem_calls: list[dict] = []

        def fake_gem_retry(clean_text: str, **kwargs):
            gem_calls.append(dict(kwargs))
            if kwargs.get("voice_override") == "Charon":
                return male_arr, f"gemini_tts:{am12.GEMINI_TTS_MODEL}"
            return high_arr, f"gemini_tts:{am12.GEMINI_TTS_MODEL}"

        def fake_postproc(raw_src: Path, out_wav: Path, **_kw):
            shutil.copyfile(raw_src, out_wav)
            with wave.open(str(out_wav), "rb") as wf:
                arr = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            return arr, len(arr) / float(sr)

        with tempfile.TemporaryDirectory() as td:
            out_wav = Path(td) / "pete.wav"
            buf = io.StringIO()
            with (
                redirect_stdout(buf),
                mock.patch.object(am12, "_synthesize_gemini_tts_shot", side_effect=fake_gem_retry),
                mock.patch.object(am12, "_postprocess_mode12_tts_wav", side_effect=fake_postproc),
            ):
                _, dur, eng = am12.synthesize_shot_voice(
                    "ผมต้องสอบติดรอบนี้ให้ได้",
                    speaker="pete",
                    out_wav=out_wav,
                    allow_offline_fallback=False,
                    line_type="dialogue",
                )
            self.assertGreater(dur, 1.0)
            self.assertEqual(eng, f"gemini_tts:{am12.GEMINI_TTS_MODEL}")
            self.assertEqual(len(gem_calls), 2)
            self.assertIsNone(gem_calls[0].get("voice_override"))
            self.assertEqual(gem_calls[1].get("voice_override"), "Charon")
            self.assertIn("median_f0_hz=", buf.getvalue())

        # If grounded retry is STILL > 165 Hz -> fall back cleanly to Edge-TTS (th-TH-NiwatNeural)
        async def fake_edge_save(_text: str, out_mp3: Path, _speaker: str) -> None:
            _write_voiced_wav(out_mp3, 120.0, dur_sec=1.8, sr=sr)

        with tempfile.TemporaryDirectory() as td:
            out_wav2 = Path(td) / "ton_fb.wav"
            buf2 = io.StringIO()
            with (
                redirect_stdout(buf2),
                mock.patch.object(am12, "_synthesize_gemini_tts_shot", return_value=(high_arr, f"gemini_tts:{am12.GEMINI_TTS_MODEL}")),
                mock.patch.object(am12, "_edge_tts_save", side_effect=fake_edge_save),
                mock.patch.object(am12, "_postprocess_mode12_tts_wav", side_effect=fake_postproc),
            ):
                _, dur2, eng2 = am12.synthesize_shot_voice(
                    "เห้ยพีท นั่งยิ้มมุมปากคนเดียวเป็นอะไรวะ",
                    speaker="ton",
                    out_wav=out_wav2,
                    allow_offline_fallback=False,
                    line_type="dialogue",
                )
            self.assertGreater(dur2, 1.0)
            self.assertEqual(eng2, "edge_tts_fallback")
            self.assertIn("th-TH-NiwatNeural", buf2.getvalue())
            self.assertIn("median_f0_hz=", buf2.getvalue())

    def test_mode12_opening_line_never_splits_between_tangtee_and_winateekorn(self) -> None:
        opening_variants = [
            "เสียงกริ่งโรงเรียนกระชากผมตื่นบนโต๊ะ ม.6 ทั้งที่วินาทีก่อนผมเพิ่งสอบตกทีแคสจนหมดอนาคต",
            "เสียงพัดลมเพดานกับกริ่งเข้าแถวกระชากผมสะดุ้งตื่นกลางโต๊ะ ม.6 ทั้งที่วินาทีก่อนผมเพิ่งนั่งมองหน้าจอสอบตกทีแคส",
        ]
        for line in opening_variants:
            chunks = sw12.split_thai_subtitle_lines(line, max_chars=44)
            self.assertTrue(
                any("ทั้งที่วินาทีก่อน" in c for c in chunks),
                f"Opening line split awkwardly across ทั้งที่ / วินาทีก่อน: {chunks}",
            )
            for c in chunks:
                self.assertFalse(c.endswith("ทั้งที่"), f"Dangling ทั้งที่ at end of chunk: {chunks}")
                self.assertFalse(c.startswith("วินาทีก่อน"), f"Orphan วินาทีก่อน at start of chunk: {chunks}")


class TestMode07VisualAndSubtitleFixes(unittest.TestCase):
    def test_mode07_no_ghost_opacity_and_no_white_halo_glow(self) -> None:
        src = (SCRIPTS_DIR / "asset_scene_director.py").read_text(encoding="utf-8")
        # Extract the .actor-sprite CSS rules block
        m_listen = re.search(r"\.actor-sprite\.is-listening\s*\{\{([^}]+)\}\}", src)
        m_speak = re.search(r"\.actor-sprite\.is-speaking\s*\{\{([^}]+)\}\}", src)
        m_neutral = re.search(r"\.actor-sprite\.is-neutral\s*\{\{([^}]+)\}\}", src)
        self.assertIsNotNone(m_listen, "Missing .actor-sprite.is-listening rule")
        self.assertIsNotNone(m_speak, "Missing .actor-sprite.is-speaking rule")
        self.assertIsNotNone(m_neutral, "Missing .actor-sprite.is-neutral rule")

        listen_css = m_listen.group(1)
        speak_css = m_speak.group(1)
        neutral_css = m_neutral.group(1)

        # Inactive/listening character MUST stay opacity:1 and dim ONLY via brightness/saturate
        self.assertIn("opacity:1", listen_css)
        self.assertNotIn("opacity:0.", listen_css)
        self.assertIn("brightness(0.65)", listen_css)
        self.assertIn("saturate(0.85)", listen_css)

        # Zero bright white or yellow outer glow drop-shadow on any sprite state
        for css_block in (listen_css, speak_css, neutral_css):
            self.assertNotIn("rgba(255", css_block)
            self.assertNotIn("rgba(250", css_block)
            self.assertNotIn("drop-shadow(0 0 ", css_block)
            self.assertIn("rgba(0,0,0,0.28)", css_block)

    def test_mode07_clean_thai_subtitle_spacing_and_karaoke_chunks(self) -> None:
        s1 = asd.normalize_thai_subtitle_spacing("มีสิ!ลองเดินไปถามหลวงพี่หน้าปากซอยดู   ท่านรู้ทุกเรื่อง!")
        self.assertEqual(s1, "มีสิ! ลองเดินไปถามหลวงพี่หน้าปากซอยดู ท่านรู้ทุกเรื่อง!")

        s2 = asd.normalize_thai_subtitle_spacing("จริงเหรอ?แล้วต้องทำไง !")
        self.assertEqual(s2, "จริงเหรอ? แล้วต้องทำไง!")

        # Karaoke chunks must preserve real space after !/? and NEVER inject phantom mid-phrase spaces
        chunks1 = sst.split_thai_karaoke_chunks("มีสิ!ลองเดินไปถามหลวงพี่หน้าปากซอยดู ท่านรู้ทุกเรื่อง!", max_chars_per_chunk=14)
        joined1 = "".join(chunks1)
        self.assertEqual(joined1, "มีสิ! ลองเดินไปถามหลวงพี่หน้าปากซอยดู ท่านรู้ทุกเรื่อง!")
        self.assertIn("มีสิ! ", chunks1[0])
        self.assertNotIn("หน้า ปากซอย", joined1)

        chunks2 = sst.split_thai_karaoke_chunks("อยากรวยไวก็วางถุงชานมลงก่อนโยม แค่เลิกซื้อทุกวัน", max_chars_per_chunk=14)
        joined2 = "".join(chunks2)
        self.assertEqual(joined2, "อยากรวยไวก็วางถุงชานมลงก่อนโยม แค่เลิกซื้อทุกวัน")
        self.assertNotIn("วาง ถุงชานม", joined2)
        self.assertIn("โยม แค่เลิก", joined2)

        # karaoke_sync.js must use margin:0;white-space:pre-wrap so adjacent Thai chunks stay flush
        k_js = (ROOT / "engine" / "karaoke_sync.js").read_text(encoding="utf-8")
        self.assertIn("margin:0;white-space:pre-wrap;", k_js)
        self.assertNotIn("margin:0 3px;", k_js)


class TestMode12CloseupClippingAndSpotlightHandoff(unittest.TestCase):
    def test_mode12_closeup_edge_hiding_math_and_spotlight_handoff(self) -> None:
        tpl = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")

        # 1) Template defines computeCloseupEdgeVisibility and wires it into multi-character shots
        self.assertIn("function computeCloseupEdgeVisibility(", tpl)
        self.assertIn("dom.coneSpot.style.background =", tpl)
        self.assertIn("dom.coneBeam.style.left =", tpl)
        self.assertIn("dom.layerMid.style.zIndex = midSpeakerActive ? '33' : '20'", tpl)

        # 2) Execute the exact JS helper via Node.js to prove edge-clipped non-speakers fade to opacity 0 at scale >= 1.18
        m_fn = re.search(
            r"function computeCloseupEdgeVisibility\([\s\S]*?\n  \}",
            tpl,
        )
        self.assertIsNotNone(m_fn, "Could not extract computeCloseupEdgeVisibility from template.html")
        js_probe = (
            "const clamp01 = (v) => Math.max(0, Math.min(1, v));\n"
            + m_fn.group(0)
            + "\n"
            + """
            // Case A: 4-char classroom closeup on kru_somchai (idx=3, originX=82, shiftX=-145, rigScale=1.26)
            // Leftmost non-speaker idx=0 (x=170, w=560) is clipped at left border -> MUST be 0
            const opClippedLeft = computeCloseupEdgeVisibility(170, 560, 1.26, 82, -145, false);
            // Active speaker kru_somchai (idx=3) is protected -> MUST be 1
            const opSpeaker = computeCloseupEdgeVisibility(1460, 560, 1.26, 82, -145, true);
            // Cleanly framed nearby neighbor idx=2 (x=1050, w=540) stays unclipped -> MUST be 1
            const opCleanNeighbor = computeCloseupEdgeVisibility(1050, 540, 1.26, 82, -145, false);
            // Case B: closeup on ton (idx=2, originX=63, shiftX=-48, rigScale=1.26)
            // Rightmost non-speaker idx=3 (x=1460, w=560) is clipped at right border -> MUST be 0
            const opClippedRight = computeCloseupEdgeVisibility(1460, 560, 1.26, 63, -48, false);
            // Case C: Wide shot (rigScale=1.04) -> all stay visible (1.0)
            const opWide = computeCloseupEdgeVisibility(170, 560, 1.04, 50, 0, false);
            console.log(JSON.stringify({opClippedLeft, opSpeaker, opCleanNeighbor, opClippedRight, opWide}));
            """
        )
        res = subprocess.run(["node", "-e", js_probe], capture_output=True, text=True, check=True)
        import json as _json

        vals = _json.loads(res.stdout.strip())
        self.assertEqual(vals["opClippedLeft"], 0.0, f"Clipped left non-speaker should fade to 0: {vals}")
        self.assertEqual(vals["opClippedRight"], 0.0, f"Clipped right non-speaker should fade to 0: {vals}")
        self.assertEqual(vals["opSpeaker"], 1.0, f"Active speaker must remain visible: {vals}")
        self.assertEqual(vals["opCleanNeighbor"], 1.0, f"Cleanly framed neighbor should remain visible: {vals}")
        self.assertEqual(vals["opWide"], 1.0, f"Wide shot should keep all characters visible: {vals}")

        # 3) Verify prepare_stage_chapter_payload sets spotlight_target to interrupting speaker (`ton`)
        spot_chapter = {
            "chapter_id": 1,
            "title": "บทที่ 1",
            "shots": [
                {
                    "shot_id": "ch01_s03",
                    "template": "spotlight_monologue",
                    "characters": [
                        {"id": "pete", "emotion": "smirk", "slot": "center"},
                        {"id": "ton", "emotion": "neutral", "slot": "bg_left"},
                        {"id": "may", "emotion": "neutral", "slot": "bg_right"},
                    ],
                    "lines": [
                        {"speaker": "narrator", "type": "narration", "text": "ชาติก่อนผมพังเพราะอ่านมั่วไร้แผน", "emotion": "smirk", "start_sec": 0.0, "end_sec": 3.5},
                        {"speaker": "ton", "type": "dialogue", "text": "เห้ยพีท นั่งยิ้มมุมปากคนเดียวเป็นอะไรวะ", "emotion": "laugh", "start_sec": 3.7, "end_sec": 6.5},
                    ],
                }
            ],
        }
        prepared = sr12.prepare_stage_chapter_payload(spot_chapter)
        cues = prepared["shots"][0]["speaker_cues"]
        self.assertEqual(cues[0]["spotlight_target"], "")
        self.assertEqual(cues[1]["spotlight_target"], "ton")
        self.assertEqual(cues[1]["framing"], "closeup")


if __name__ == "__main__":
    unittest.main()
