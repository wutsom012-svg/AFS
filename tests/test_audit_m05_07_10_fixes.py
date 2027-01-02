# -*- coding: utf-8 -*-
"""Targeted regression & offline smoke tests for Modes 05, 06, 07, and 10 audit fixes."""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import asset_scene_director as asd  # noqa: E402
import beat_analyzer as ba  # noqa: E402
import dharma_hybrid_engine as dhe  # noqa: E402
import dharma_hyperframes_engine as dhf  # noqa: E402
import dharma_pure_60s_engine as dp60  # noqa: E402
import qc_2d_bundle  # noqa: E402
import shared_media_core as smc  # noqa: E402
import ton_freestyle_talk_engine as tft  # noqa: E402


def _write_tone_wav(path: Path, dur_sec: float, sr: int = 24000, amp: float = 0.25, freq_hz: float = 125.0) -> None:
    t = np.linspace(0.0, dur_sec, max(1, int(sr * dur_sec)), dtype=np.float32)
    pcm = (np.sin(2.0 * math.pi * freq_hz * t) * amp * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class TestAuditModes05To07And10(unittest.TestCase):
    def test_workflows_05_06_07_10_yaml_free_stack_secrets_and_watermarks(self) -> None:
        wfs = {
            "05": "psych_comedy_2d.yml",
            "06": "dharma_friends_2d.yml",
            "07": "shadian_2d_story.yml",
            "10": "dharma_studio.yml",
        }
        for mode_code, wf_name in wfs.items():
            wf_path = ROOT / ".github" / "workflows" / wf_name
            raw = wf_path.read_text(encoding="utf-8")
            doc = yaml.safe_load(raw)
            self.assertIsInstance(doc, dict, wf_name)
            on_cfg = doc.get(True) if True in doc else (doc.get("on") or {})
            inputs = ((on_cfg.get("workflow_dispatch") or {}).get("inputs") or {})
            self.assertIs(inputs["use_paid_image"]["default"], False, wf_name)
            stale_bgm_ref = "/".join(("assets", "audio", "bgm")) + "/"
            self.assertNotIn("HF_TOKEN", raw, wf_name)
            self.assertNotIn(stale_bgm_ref, raw, wf_name)
            self.assertIn("NVIDIA_API_KEY: ${{ secrets.NVIDIA_API_KEY }}", raw, wf_name)
            self.assertIn("GEMINI_API_KEYS: ${{ secrets.GEMINI_API_KEYS }}", raw, wf_name)
            self.assertIn("GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}", raw, wf_name)
            self.assertIn("CF_ACCOUNTS: ${{ secrets.CF_ACCOUNTS }}", raw, wf_name)
            self.assertIn("STRICT_QC_GATE: 'true'", raw, wf_name)
            self.assertTrue((ROOT / "assets" / "watermarks" / f"{mode_code}.png").is_file(), mode_code)

    def test_mode05_normalizer_word_boundaries_and_no_text_suffix(self) -> None:
        self.assertIn("no text, no watermark, no letters", tft.COZY_CLEAN_BG_STYLE)
        norm_ok = tft.normalize_freestyle_tts("CRRU และ AI กับ DEE ใช้งานผ่าน EMAIL และ DETAIL แบบ DEEP")
        self.assertIn("ซี-อาร์-อาร์-ยู", norm_ok)
        self.assertIn("เอ-ไอ", norm_ok)
        self.assertIn("ดี-อี-อี", norm_ok)
        self.assertIn("EMAIL", norm_ok)
        self.assertIn("DETAIL", norm_ok)
        self.assertIn("DEEP", norm_ok)

    def test_mode05_tts_wav_health_rejects_overlong_and_falls_back_to_edge(self) -> None:
        gem_calls = []

        def fake_gem(_txt, _voice, _keys, out_wav):
            gem_calls.append(1)
            # 15s clip for a short 18-char Thai phrase -> prompt-leak overlong rejection
            _write_tone_wav(out_wav, 15.0)
            return True

        def fake_edge(_txt, _spk, out_wav):
            _write_tone_wav(out_wav, 2.2)
            return True

        def fake_post(src, dst, **_kw):
            shutil.copyfile(src, dst)

        with tempfile.TemporaryDirectory() as td:
            out_wav = Path(td) / "s01_ton.wav"
            with (
                mock.patch.object(tft, "_try_gemini_tts", side_effect=fake_gem),
                mock.patch.object(tft, "_tts_edge_to_wav", side_effect=fake_edge),
                mock.patch.object(smc, "postprocess_tts_to_wav", side_effect=fake_post),
                mock.patch.object(tft, "_probe_duration", return_value=2.2),
            ):
                dur, eng = tft._synthesize_scene_voice_verified(
                    "เฮ้ย เรื่องนี้โคตรจริงเลย", "ton", out_wav, ["fake_k1", "fake_k2"], 1
                )
            self.assertEqual(len(gem_calls), 2, "Should retry Gemini once before Edge fallback")
            self.assertEqual(eng, "EdgeTTS")
            self.assertAlmostEqual(dur, 2.2, places=1)

    def test_mode05_script_only_review_skips_bundle_build(self) -> None:
        fake_script = {"episode_id": "TONFREE-TEST", "title": "ทดสอบ", "scenes": [{"id": 1, "speaker": "ton", "text": "สวัสดี"}]}
        with tempfile.TemporaryDirectory() as td:
            hf_dir = Path(td) / "_hf_project"
            hf_dir.mkdir(parents=True)
            stale_meta = hf_dir / "meta.json"
            stale_meta.write_text("{}", encoding="utf-8")
            with (
                mock.patch.dict(os.environ, {"EXECUTION_STAGE": "SCRIPT_ONLY_REVIEW", "CUSTOM_PROMPT": "ทดสอบจิตวิทยา"}, clear=False),
                mock.patch.object(tft, "HF_PROJECT_DIR", hf_dir),
                mock.patch.object(tft, "generate_freestyle_script", return_value=fake_script),
                mock.patch.object(tft, "build_freestyle_bundle") as m_build,
            ):
                tft.main()
            m_build.assert_not_called()
            self.assertFalse(stale_meta.exists())
            self.assertTrue((hf_dir / "TONFREE-TEST_draft_script.json").is_file())

    def test_mode06_voice_preset_mapping_and_surreal_css_selectors(self) -> None:
        with mock.patch.object(dhe, "VOICE_TONE", "AUTO"):
            self.assertEqual(dhe.resolve_scene_voice_preset({"speaker": "nen"}), "friend_excited")
            self.assertEqual(dhe.resolve_scene_voice_preset({"speaker": "m06_nen"}), "friend_excited")
            self.assertEqual(dhe.resolve_scene_voice_preset({"speaker": "dharma"}), "narrator_warm")
            self.assertEqual(dhe.resolve_scene_voice_preset({"speaker": "m06_monk"}), "narrator_warm")

        html_out = dhf.build_hyperframes_html(
            {"title": "ศิลปะธรรมะเหนือจริง"},
            [],
            12.0,
            "SURREAL_DHARMA_ART",
            has_local_fonts=False,
        )
        self.assertIn("body.surreal-mode #shots-layer", html_out)
        self.assertIn("body.surreal-mode #opening-title", html_out)
        self.assertIn("body.surreal-mode #sub-layer", html_out)

    def test_mode07_custom_cast_voice_key_and_script_only_review_in_use_existing_only(self) -> None:
        fake_res = {
            "m07_boss": {
                "name": "บอส",
                "gender": "male",
                "voice": {"voice": "Charon", "edge_voice": "th-TH-NiwatNeural", "gender": "male"},
                "emotions": {},
            }
        }
        try:
            with mock.patch("auto_cast_builder.ensure_script_cast_assets", return_value=fake_res):
                asd.register_shadian_custom_cast([{"id": "m07_boss", "name": "บอส"}], catalog={})
            spk_k, prof = asd.resolve_shadian_speaker_voice("m07_boss")
            self.assertEqual(spk_k, "m07_boss")
            self.assertEqual(prof["voice"], "Charon")
            self.assertEqual(prof["gender"], "male")
        finally:
            asd.SHADIAN_VOICE_CAST.pop("m07_boss", None)

        fake_script = {"episode_id": "SHADIAN_TEST", "title": "ทดสอบ", "scenes": [{"id": 1, "speaker": "ton", "narration": "สวัสดี"}]}
        with tempfile.TemporaryDirectory() as td:
            hf_dir = Path(td) / "_hf_project"
            hf_dir.mkdir(parents=True)
            stale_meta = hf_dir / "meta.json"
            stale_meta.write_text("{}", encoding="utf-8")
            saved_p = Path(td) / "director_script.json"
            with (
                mock.patch.dict(
                    os.environ,
                    {"CASTING_MODE": "USE_EXISTING_ONLY", "EXECUTION_STAGE": "SCRIPT_ONLY_REVIEW", "CUSTOM_PROMPT": "ทดสอบ"},
                    clear=False,
                ),
                mock.patch.object(asd, "HF_PROJECT_DIR", hf_dir),
                mock.patch.object(asd, "SAVED_SCRIPT_PATH", saved_p),
                mock.patch("drive_asset_bank.build_asset_catalog", return_value={"characters": {}, "backgrounds": [], "props": []}),
                mock.patch.object(asd, "_call_gemini_storyboard", return_value=fake_script),
                mock.patch.object(asd, "build_shadian_html_and_meta") as m_build,
            ):
                asd.main()
            m_build.assert_not_called()
            self.assertFalse(stale_meta.exists())

    def test_mode07_beat_analyzer_picks_comedy_bgm_not_anime(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ep_dir = Path(td)
            res = ba.pick_and_lock_episode_bgm(ep_dir, category="comedy", html_path=None, fx_mode="clean")
            chosen = (ep_dir / "chosen_bgm.txt").read_text(encoding="utf-8").strip()
            self.assertEqual(res.get("category"), "comedy")
            self.assertIn("assets/bgm/comedy/", chosen)

    def test_qc_2d_bundle_validates_scenes_key_and_blocks_overlong_scene_audio(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            (proj / "audio").mkdir()
            (proj / "index.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
            master_wav = proj / "master_audio.wav"
            _write_tone_wav(master_wav, 8.0)
            bad_scene_wav = proj / "audio" / "s01.wav"
            # 14s clip for an 18-char Thai line -> must fail _analyze_wav_health
            _write_tone_wav(bad_scene_wav, 14.0)
            meta = {
                "audio_wav": str(master_wav),
                "scenes": [
                    {"id": 1, "audio": "audio/s01.wav", "narration": "เฮ้ย กระดาษแดงเถือก"},
                ],
            }
            (proj / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            errs = qc_2d_bundle.run_qc(proj)
            self.assertTrue(
                any("scene audio QC failed" in e for e in errs),
                f"Expected qc_2d_bundle to flag overlong scene audio via meta['scenes'], got: {errs}",
            )

    def test_mode10_pure_60s_no_text_style_bgm_queue_and_meta_mode_code(self) -> None:
        self.assertIn("no text, no watermark, no letters", dp60.EPIC_CINEMA_DHARMA_STYLE)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            out_dir = td_p / "_hf_project"
            audio_dir = out_dir / "audio"
            audio_dir.mkdir(parents=True)
            voice_master = audio_dir / "episode_voice_master.wav"
            _write_tone_wav(voice_master, 6.0)
            fake_empty_repo = td_p / "empty_repo"
            fake_empty_repo.mkdir()
            import contextlib
            import shutil
            import subprocess as _sp

            orig_run = _sp.run

            def _fake_ffmpeg(cmd, *a, **kw):
                if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "ffmpeg":
                    out_wav = Path(cmd[-1])
                    out_wav.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(voice_master, out_wav)
                    return _sp.CompletedProcess(cmd, 0, "", "")
                return orig_run(cmd, *a, **kw)

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(dp60, "REPO_ROOT", fake_empty_repo))
                stack.enter_context(mock.patch.dict(os.environ, {"CHOSEN_BGM_PATH": "", "MODE_CODE": "10"}, clear=False))
                m_sel = stack.enter_context(mock.patch.object(smc, "select_bgm_for_mood", return_value=None))
                if not shutil.which("ffmpeg"):
                    stack.enter_context(mock.patch.object(_sp, "run", side_effect=_fake_ffmpeg))
                    if hasattr(_sp, "_v294_orig_run"):
                        stack.enter_context(mock.patch.object(_sp, "_v294_orig_run", side_effect=_fake_ffmpeg))
                master = dp60._build_master_audio_wav(out_dir, audio_dir, 6.0)
                self.assertTrue(master.is_file())
                m_sel.assert_called_once()
                self.assertEqual(m_sel.call_args.args[0], "dharma")

        # Offline mock smoke test of build_pure_dharma_bundle verifying mode_code, timings, scene_images, script_path
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "_hf_project"
            script = {
                "episode_id": "SUTTA60_TEST",
                "story_mode": "DHARMA_60S_PURE",
                "title": "รู้จักกาลามสูตร",
                "principle": "กาลามสูตร",
                "sutta_ref": "AN 3.65",
                "scenes": [
                    {"id": 1, "narration": "วันนี้มาทำความรู้จักกาลามสูตรกันครับ", "shots": ["ancient Bodhi tree at dawn"]},
                ],
            }

            def fake_voices(_texts, a_dir, **_kw):
                a_dir.mkdir(parents=True, exist_ok=True)
                s1 = a_dir / "s01.wav"
                vm = a_dir / "episode_voice_master.wav"
                _write_tone_wav(s1, 3.0)
                _write_tone_wav(vm, 3.0)
                return [s1], vm, "MockTTS"

            def fake_shot(_pr, out_jpg, _gi):
                Image.new("RGB", (64, 114), (20, 30, 50)).save(out_jpg, format="JPEG")
                return True

            def _fake_master_wav(_od, a_dir, _dur, **_kw):
                m_wav = a_dir / "master_audio.wav"
                shutil.copyfile(a_dir / "episode_voice_master.wav", m_wav)
                return m_wav

            with contextlib.ExitStack() as stack2:
                stack2.enter_context(mock.patch.dict(os.environ, {"MODE_CODE": "10", "DHARMA_GAS_URL": ""}, clear=False))
                stack2.enter_context(mock.patch("visual_bank.preflight_image_quota_check"))
                stack2.enter_context(mock.patch.object(dp60, "_generate_per_scene_synced_voices", side_effect=fake_voices))
                stack2.enter_context(mock.patch.object(dp60, "_generate_epic_cinema_shot", side_effect=fake_shot))
                stack2.enter_context(mock.patch("beat_analyzer.pick_and_lock_episode_bgm", return_value={}))
                stack2.enter_context(mock.patch.object(dp60, "_log_to_dharma_sheet"))
                stack2.enter_context(mock.patch("segment_cache.save_segment_cache"))
                if not shutil.which("ffmpeg"):
                    stack2.enter_context(mock.patch.object(dp60, "_build_master_audio_wav", side_effect=_fake_master_wav))
                dp60.build_pure_dharma_bundle(script, out_dir)

            meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["mode_code"], "10")
            self.assertTrue(meta["scene_images"])
            self.assertTrue(meta["script_path"] and Path(meta["script_path"]).is_file())
            self.assertEqual(len(meta["timings"]), 1)

    def test_dharma_hybrid_postprocess_does_not_overwrite_wav_with_raw_mp3(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_p = Path(td) / "voice_01.wav"
            _write_tone_wav(wav_p, 16.0, freq_hz=210.0)
            orig_header = wav_p.read_bytes()[:4]
            self.assertEqual(orig_header, b"RIFF")

            def fake_run(cmd, **_kw):
                cmd_s = " ".join(str(c) for c in cmd)
                if "edge_tts" in cmd_s:
                    Path(cmd[-1]).write_bytes(b"ID3" + b"\x00" * 2000)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                # Simulate ffmpeg failure so raw MP3 must NOT replace the .wav
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ffmpeg fail")

            with (
                mock.patch.object(dhe, "_v90_dharma_probe_dur", return_value=25.0),
                mock.patch.object(dhe, "_v897_dharma_est_f0", return_value=210.0),
                mock.patch("subprocess.run", side_effect=fake_run),
            ):
                dhe._v897_dharma_postprocess_tts(wav_p, "สวัสดีครับ", voice_hint="ton")

            self.assertEqual(wav_p.read_bytes()[:4], b"RIFF", "WAV file must never be overwritten by raw MP3 bytes")


if __name__ == "__main__":
    unittest.main()
