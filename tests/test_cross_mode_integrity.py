# -*- coding: utf-8 -*-
"""Cross-mode integrity & real FFmpeg audio ducking regression suite for all 8 modes."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np
import yaml
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audio_mastering as am  # noqa: E402
import dharma_drive_sync as dds  # noqa: E402
import physics_hydrogen_render as phr  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate as qg  # noqa: E402
import shared_media_core as smc  # noqa: E402
import visual_bank as vb  # noqa: E402

ALL_8_MODES = ("01", "02", "03", "05", "07", "08", "09", "92")
SPEECH_7_MODES = ("01", "02", "03", "05", "07", "09", "92")
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _write_synth_speech_wav(path: Path, dur: float = 12.0, lead_silence: float = 0.9) -> None:
    sr = 44100
    n = int(sr * dur)
    buf = bytearray(n * 2)
    bursts = [(lead_silence, 3.8), (4.6, 7.6), (8.4, 11.4)]
    for i in range(n):
        t = i / sr
        if any(a <= t <= b for a, b in bursts):
            env = 0.65 + 0.35 * math.sin(2.0 * math.pi * 4.2 * t)
            s = (
                0.45 * math.sin(2.0 * math.pi * 165.0 * t)
                + 0.30 * math.sin(2.0 * math.pi * 330.0 * t)
                + 0.15 * math.sin(2.0 * math.pi * 660.0 * t)
                + 0.10 * math.sin(2.0 * math.pi * 1100.0 * t)
            ) * env * 0.25
        else:
            s = 0.0
        struct.pack_into("<h", buf, i * 2, max(-32767, min(32767, int(s * 32767))))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf))


def _make_textured_image(path: Path, w: int = 540, h: int = 960, seed: int = 1) -> Path:
    rng = np.random.default_rng(seed)
    arr = rng.integers(20, 235, size=(h, w, 3), dtype=np.uint8)
    im = Image.fromarray(arr, mode="RGB")
    dr = ImageDraw.Draw(im)
    dr.ellipse([(w // 4, h // 4), (3 * w // 4, h // 2)], outline=(255, 220, 80), width=10)
    dr.rectangle([(40, h // 2 + 20), (w - 40, h // 2 + 120)], fill=(30, 90, 180), outline=(255, 255, 255), width=4)
    im.save(path, format="JPEG", quality=90)
    return path


def _make_gradient_image(path: Path, w: int = 540, h: int = 960, with_sub_bar: bool = False) -> Path:
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    x = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    glow = np.exp(-(x * x * 1.6 + (y - 0.36) ** 2 * 3.8))
    r = np.clip(14 + 28 * (1 - y) + 115 * glow, 0, 255)
    g = np.clip(24 + 34 * (1 - y) + 78 * glow, 0, 255)
    b = np.clip(44 + 42 * (1 - y) + 28 * glow, 0, 255)
    rgb = np.stack([r, g, b], axis=-1).astype(np.uint8)
    im = Image.fromarray(rgb, mode="RGB")
    if with_sub_bar:
        dr = ImageDraw.Draw(im)
        dr.rectangle([(30, int(h * 0.84)), (w - 30, int(h * 0.94))], fill=(255, 255, 255))
        dr.text((60, int(h * 0.87)), "SUBTITLE TEXT", fill=(0, 0, 0))
    im.save(path, format="JPEG", quality=90)
    return path


def _encode_frames_to_mp4(frames: list[Path], out_mp4: Path, fps: int = 1, audio_wav: Path | None = None) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error"]
    inputs = []
    for fp in frames:
        inputs += ["-loop", "1", "-t", "1.0", "-i", str(fp)]
    cmd += inputs
    if audio_wav is not None:
        cmd += ["-i", str(audio_wav)]
    concat_in = "".join(f"[{i}:v]" for i in range(len(frames)))
    fc = f"{concat_in}concat=n={len(frames)}:v=1:a=0,format=yuv420p[vout]"
    cmd += ["-filter_complex", fc, "-map", "[vout]"]
    if audio_wav is not None:
        cmd += ["-map", f"{len(frames)}:a", "-c:a", "aac", "-b:a", "160k", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-r", "24", str(out_mp4)]
    subprocess.run(cmd, check=True)


class TestCrossModeIntegrity(unittest.TestCase):
    def test_all_8_modes_delivery_profiles_and_style_isolation(self) -> None:
        self.assertEqual(set(pd.MODE_DELIVERY_PROFILES.keys()), set(ALL_8_MODES) | {"04", "06", "10", "11"})
        for m in ("01", "02", "03", "04", "92"):
            prof = pd.get_mode_delivery_profile(m)
            self.assertEqual(prof["group"], "longform")
            self.assertEqual(prof["aspect_ratio"], "16:9")
            self.assertEqual((prof["expected_width"], prof["expected_height"]), (1280, 720))
        for m in ("05", "06", "07", "08", "09", "10", "11"):
            prof = pd.get_mode_delivery_profile(m)
            self.assertEqual(prof["group"], "shortform")
            self.assertEqual(prof["aspect_ratio"], "9:16")
            self.assertEqual((prof["expected_width"], prof["expected_height"]), (1080, 1920))

        # Visual bank strictly isolates styles by mode and aspect ratio
        item_02 = {"file_id": "d2", "mode": "02", "aspect_ratio": "16:9", "qc_score": 9.0, "last_used_ep": 0}
        self.assertTrue(vb.is_item_eligible(item_02, mode="02", aspect_ratio="16:9", current_ep=1))
        self.assertFalse(vb.is_item_eligible(item_02, mode="09", aspect_ratio="16:9", current_ep=1))
        self.assertFalse(vb.is_item_eligible(item_02, mode="02", aspect_ratio="9:16", current_ep=1))

    def test_all_7_speech_modes_have_voice_first_ducking_config(self) -> None:
        for m in SPEECH_7_MODES:
            self.assertIn(m, am.MODE_DEFAULT_BGM_VOLUMES, f"Missing BGM volume for mode {m}")
            fc = am.build_ducking_and_master_filter(
                duration_sec=60.0,
                bgm_volume=am.get_default_bgm_volume(m),
                target_lufs=-14.5,
            )
            self.assertIn("sidechaincompress=", fc)
            self.assertIn("loudnorm=I=-14.5", fc)
            self.assertLess(fc.index("loudnorm=I=-14.5"), fc.index("amix="))

        # Check mode-specific mixer scripts wire voice-first ducking instead of un-ducked amix
        for rel in (
            "scripts/mix_bgm_sfx.py",
            "scripts/dharma_pure_60s_engine.py",
            "scripts/ton_freestyle_talk_engine.py",
            "scripts/asset_scene_director.py",
        ):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertTrue(
                ("build_ducking_and_master_filter" in src) or ("sidechaincompress=threshold=0.015" in src),
                f"Expected voice-first ducking in {rel}",
            )
            self.assertNotIn("bgm_vol = 0.26 if theme == \"DHARMA_GOLD\" else 0.34", src)

    def test_zero_hf_token_and_use_paid_image_false_everywhere(self) -> None:
        for p in sorted((ROOT / "scripts").glob("*.py")):
            txt = p.read_text(encoding="utf-8")
            self.assertNotIn("HF_TOKEN", txt, f"HF_TOKEN leaked in {p.name}")
            self.assertNotIn("router.huggingface.co", txt, f"HF router URL leaked in {p.name}")
            self.assertNotIn("hf-inference", txt, f"hf-inference leaked in {p.name}")

        for p in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            raw = p.read_text(encoding="utf-8")
            self.assertNotIn("HF_TOKEN", raw, f"HF_TOKEN leaked in {p.name}")
            wf = yaml.safe_load(raw)
            inputs = ((wf.get(True) or wf.get("on") or {}).get("workflow_dispatch") or {}).get("inputs") or {}
            if "use_paid_image" in inputs:
                self.assertIs(inputs["use_paid_image"].get("default"), False, f"use_paid_image must default false in {p.name}")
            for line in raw.splitlines():
                if "USE_PAID_IMAGE:" in line:
                    self.assertIn("false", line.lower(), f"USE_PAID_IMAGE must default false in {p.name}: {line}")

    def test_clean_drive_delivery_dedupe_policy(self) -> None:
        gas_txt = (ROOT / "scripts" / "gas_dharma_drive_organizer.gs").read_text(encoding="utf-8")
        self.assertIn("archiveOrReplaceExisting_", gas_txt)
        self.assertIn("upload_visual_bank_image", gas_txt)
        self.assertIn("AFS_Visual_Bank", gas_txt)

        dds_txt = (ROOT / "scripts" / "dharma_drive_sync.py").read_text(encoding="utf-8")
        self.assertIn('"replace_existing": True', dds_txt)
        self.assertIn('"dedupe_policy": "archive_or_replace"', dds_txt)

        with tempfile.TemporaryDirectory() as td:
            f1 = Path(td) / "EP01_caption.txt"
            f1.write_text("hello", encoding="utf-8")
            with mock.patch("production_delivery.dharma_drive_sync.upload_companion_file_to_drive", return_value="https://drive/ok") as m_up:
                pd.deliver_companions_to_drive(
                    "EP01",
                    {"thumb_path": str(f1), "caption_path": str(f1), "short_mp4_path": ""},
                    story_mode="AUTO_ANIME",
                )
            # Duplicate path/filename uploaded only once with replace_existing=True
            m_up.assert_called_once()
            self.assertTrue(m_up.call_args.kwargs.get("replace_existing"))

    def test_visual_bank_ratio_cooldown_save_on_pass_and_ken_burns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            idx_p = td_p / "visual_bank_index.json"
            good_img = _make_textured_image(td_p / "good.jpg", seed=11)
            good_img_2 = _make_textured_image(td_p / "good2.jpg", seed=22)
            flat_img = _make_gradient_image(td_p / "flat.jpg", with_sub_bar=False)

            uploaded = []

            def fake_upload(mode, img_path, filename=""):
                fid = f"fid_{len(uploaded) + 1}"
                uploaded.append((mode, Path(img_path).name, filename, fid))
                return {"ok": True, "file_id": fid, "file_url": f"https://drive/{fid}"}

            # Reject low QC score
            r_low = vb.save_image_on_pass(good_img, "09", "9:16", 7.5, ["city"], index_path=idx_p, upload_fn=fake_upload)
            self.assertFalse(r_low["saved"])
            # Reject flat/gradient
            r_flat = vb.save_image_on_pass(flat_img, "09", "9:16", 9.2, ["sky"], index_path=idx_p, upload_fn=fake_upload)
            self.assertFalse(r_flat["saved"])
            # Save valid high-QC textured image
            r_ok = vb.save_image_on_pass(good_img, "09", "9:16", 9.1, ["city", "night"], episode_no=1, ken_burns_dir="zoom_in", index_path=idx_p, upload_fn=fake_upload)
            self.assertTrue(r_ok["saved"])
            # Reject exact/near duplicate
            r_dup = vb.save_image_on_pass(good_img, "09", "9:16", 9.5, ["city"], episode_no=2, index_path=idx_p, upload_fn=fake_upload)
            self.assertFalse(r_dup["saved"])
            self.assertEqual(r_dup["reason"], "duplicate_in_index")
            # Save second distinct image
            r_ok2 = vb.save_image_on_pass(good_img_2, "09", "9:16", 8.8, ["forest", "mist"], episode_no=1, ken_burns_dir="pan_left", index_path=idx_p, upload_fn=fake_upload)
            self.assertTrue(r_ok2["saved"])
            self.assertEqual(len(uploaded), 2)

            # Full-screen narrative modes (02, 03, 05, 09, 10, 11) MUST enforce 100% fresh scenes (Monetization Protection)
            data = vb.load_index(idx_p)
            data["items"] = [
                {
                    "file_id": f"bank_{k}",
                    "mode": "09",
                    "aspect_ratio": "9:16",
                    "scene_tags": ["anime", f"tag{k}"],
                    "qc_score": 9.0,
                    "last_used_ep": 1,
                    "ken_burns_dir": "zoom_in" if k % 2 == 0 else "pan_left",
                }
                for k in range(6)
            ]
            vb.save_index(data, idx_p)
            plan_m09 = vb.plan_episode_shot_sources(10, "09", 7, "9:16", ["anime"] * 10, important_indices=[4], fresh_ratio=0.65, index_path=idx_p)
            self.assertTrue(all(s["source"] == "fresh" and s["bank_item"] is None for s in plan_m09))

            # 2.5D character stage modes (06, 07, 12) still support stage reuse with 5-ep cooldown & Ken Burns alternation
            data["items"] = [
                {
                    "file_id": f"stage_{k}",
                    "mode": "07",
                    "aspect_ratio": "9:16",
                    "scene_tags": ["cafe", f"tag{k}"],
                    "qc_score": 9.0,
                    "last_used_ep": 1,
                    "ken_burns_dir": "zoom_in" if k % 2 == 0 else "pan_left",
                }
                for k in range(6)
            ]
            vb.save_index(data, idx_p)

            # Within 5-ep cooldown (current_ep=6 -> 6-1=5 <= 5): ALL must be forced fresh
            plan_cd = vb.plan_episode_shot_sources(10, "07", 6, "9:16", ["cafe"] * 10, index_path=idx_p)
            self.assertTrue(all(s["source"] == "fresh" for s in plan_cd))

            # Past 5-ep cooldown (current_ep=7 -> 7-1=6 > 5): 60-70% fresh, 30-40% stage bank, opening/important/climax forced fresh
            plan = vb.plan_episode_shot_sources(10, "07", 7, "9:16", ["cafe"] * 10, important_indices=[4], fresh_ratio=0.65, index_path=idx_p)
            fresh_cnt = sum(1 for s in plan if s["source"] == "fresh")
            bank_cnt = sum(1 for s in plan if s["source"] == "bank")
            self.assertIn(fresh_cnt, (6, 7))
            self.assertIn(bank_cnt, (3, 4))
            self.assertEqual(plan[0]["source"], "fresh")
            self.assertEqual(plan[4]["source"], "fresh")
            self.assertEqual(plan[9]["source"], "fresh")
            bank_fids = [s["bank_item"]["file_id"] for s in plan if s["bank_item"]]
            self.assertEqual(len(bank_fids), len(set(bank_fids)))  # Zero same-episode duplicate
            # Ken Burns alternates directions across shots
            for prev_s, cur_s in zip(plan, plan[1:]):
                self.assertNotEqual(prev_s["ken_burns_dir"], cur_s["ken_burns_dir"])

    def test_fallback_chain_and_preflight_circuit_breaker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            idx_p = td_p / "empty_index.json"
            vb.save_index({"version": 1, "items": []}, idx_p)
            out_img = td_p / "out.jpg"

            # Circuit breaker aborts < 10s with WAITING_CF_RESET and notifies Telegram
            tg_resp = mock.MagicMock(status_code=200)
            with (
                mock.patch.dict(os.environ, {"CF_ACCOUNTS": "a1:t1", "NVIDIA_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:TOK", "TELEGRAM_CHAT_ID": "-100"}, clear=False),
                mock.patch("visual_bank.requests.post", return_value=mock.MagicMock(status_code=429, text="quota")),
                mock.patch("visual_bank._send_preflight_telegram_alert", return_value=True) as m_tg,
                mock.patch.object(smc, "_CF_DEAD_INDICES", set()),
            ):
                with self.assertRaises(vb.PreFlightCircuitBreakerError) as ctx:
                    vb.preflight_image_quota_check("02", "16:9", current_ep=1, index_path=idx_p, raise_on_block=True)
            self.assertEqual(ctx.exception.status, "WAITING_CF_RESET")
            self.assertLess(ctx.exception.report["elapsed_sec"], 10.0)
            m_tg.assert_called_once()

            # Fallback chain: CF fails -> NVIDIA succeeds
            good = _make_textured_image(td_p / "nv.jpg", seed=5)
            with (
                mock.patch("shared_media_core.generate_cf_flux_only", return_value=False),
                mock.patch("visual_bank.try_nvidia_nim_flux", side_effect=lambda _p, dst, **_k: (shutil.copy2(good, dst), True)[1]),
            ):
                res_nv = vb.generate_image_with_fallback("temple", out_img, mode="02", aspect_ratio="16:9", index_path=idx_p)
            self.assertTrue(res_nv["ok"])
            self.assertEqual(res_nv["source"], "nvidia_nim")

            # Full-screen narrative mode (02): CF fails + NVIDIA absent -> MUST NOT reuse Visual Bank
            data = {"version": 1, "items": [{"file_id": "vb_1", "mode": "02", "aspect_ratio": "16:9", "scene_tags": ["temple"], "qc_score": 9.0, "last_used_ep": 0, "ken_burns_dir": "zoom_in"}]}
            vb.save_index(data, idx_p)
            with (
                mock.patch.dict(os.environ, {"NVIDIA_API_KEY": ""}, clear=False),
                mock.patch("shared_media_core.generate_cf_flux_only", return_value=False),
                mock.patch("visual_bank.fetch_bank_image_to_path", return_value=True),
            ):
                res_m02 = vb.generate_image_with_fallback("ancient temple", out_img, mode="02", aspect_ratio="16:9", current_ep=2, index_path=idx_p)
            self.assertFalse(res_m02["ok"])
            self.assertEqual(res_m02["source"], "none")

            # 2.5D character stage mode (07): CF fails -> NVIDIA absent -> Visual Bank stage fallback succeeds
            data_07 = {"version": 1, "items": [{"file_id": "vb_stage_07", "mode": "07", "aspect_ratio": "9:16", "scene_tags": ["cafe"], "qc_score": 9.0, "last_used_ep": 0, "ken_burns_dir": "zoom_in"}]}
            vb.save_index(data_07, idx_p)
            with (
                mock.patch.dict(os.environ, {"NVIDIA_API_KEY": ""}, clear=False),
                mock.patch("shared_media_core.generate_cf_flux_only", return_value=False),
                mock.patch("visual_bank.fetch_bank_image_to_path", return_value=True),
            ):
                res_vb = vb.generate_image_with_fallback("cozy cafe", out_img, mode="07", aspect_ratio="9:16", current_ep=2, index_path=idx_p)
            self.assertTrue(res_vb["ok"])
            self.assertEqual(res_vb["source"], "visual_bank")
            self.assertEqual(res_vb["bank_file_id"], "vb_stage_07")
            self.assertNotEqual(res_vb["ken_burns_dir"], "zoom_in")

    def test_qc_gate_programmatic_detectors_and_audio_sync_rules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            solid = td_p / "solid.jpg"
            Image.new("RGB", (540, 960), (20, 30, 50)).save(solid, format="JPEG")
            grad = _make_gradient_image(td_p / "grad.jpg", with_sub_bar=False)
            grad_sub = _make_gradient_image(td_p / "grad_sub.jpg", with_sub_bar=True)
            tex = _make_textured_image(td_p / "tex.jpg", seed=77)

            # Mode 08 neon rings/balls on dark canvas must PASS programmatic detector
            m08 = Image.new("RGB", (540, 960), (10, 14, 28))
            dr = ImageDraw.Draw(m08)
            dr.ellipse([(90, 260), (450, 620)], outline=(0, 245, 255), width=10)
            dr.ellipse([(140, 310), (400, 570)], outline=(255, 80, 180), width=8)
            dr.ellipse([(240, 410), (290, 460)], fill=(255, 240, 100))

            self.assertTrue(qg.is_flat_or_gradient_image(solid)[0])
            self.assertTrue(qg.is_flat_or_gradient_image(grad)[0])
            self.assertTrue(qg.is_flat_or_gradient_image(grad_sub)[0])
            self.assertFalse(qg.is_flat_or_gradient_image(tex)[0])
            self.assertFalse(qg.is_flat_or_gradient_image(m08)[0])

            # Audio clarity check (< 18 dB fails, >= 18 dB passes)
            _, cl_bad = qg.check_voice_over_bgm_clarity(td_p / "v.mp4", mode="09", mastering_metrics={"voice_bgm_separation_db": 12.4})
            self.assertTrue(cl_bad)
            _, cl_ok = qg.check_voice_over_bgm_clarity(td_p / "v.mp4", mode="09", mastering_metrics={"voice_bgm_separation_db": 21.5})
            self.assertEqual(cl_ok, [])

            # Opening silence check (> 0.5s fails, <= 0.5s passes)
            with mock.patch("qc_gate.subprocess.run", return_value=mock.MagicMock(returncode=0, stderr="silence_start: 0.0\nsilence_end: 0.85 | silence_duration: 0.85\n")):
                _, os_bad = qg.check_opening_silence(td_p / "v.mp4")
            self.assertTrue(os_bad)
            with mock.patch("qc_gate.subprocess.run", return_value=mock.MagicMock(returncode=0, stderr="silence_start: 0.0\nsilence_end: 0.25 | silence_duration: 0.25\n")):
                _, os_ok = qg.check_opening_silence(td_p / "v.mp4")
            self.assertEqual(os_ok, [])

            # Subtitle sync vs actual speech end (<= 200ms passes, > 200ms fails)
            srt = td_p / "sub.srt"
            srt.write_text("1\n00:00:00,100 --> 00:00:10,500\nทดสอบ\n", encoding="utf-8")
            _, syn_bad = qg.check_srt_audio_sync(srt, video_duration=12.0, speech_end_sec=10.0, max_drift_sec=0.2)
            self.assertTrue(syn_bad)
            _, syn_ok = qg.check_srt_audio_sync(srt, video_duration=12.0, speech_end_sec=10.4, max_drift_sec=0.2)
            self.assertEqual(syn_ok, [])

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe required for real media tests")
    def test_real_ffmpeg_programmatic_hard_fail_on_gradient_and_duplicate_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            grad = _make_gradient_image(td_p / "grad.jpg", with_sub_bar=True)
            mp4_grad = td_p / "grad.mp4"
            _encode_frames_to_mp4([grad, grad, grad, grad], mp4_grad)
            meta_g, issues_g = qg.check_frames_programmatic(mp4_grad, sample_count=4)
            self.assertFalse(meta_g["passed"])
            self.assertTrue(any("gradient" in m or "สีพื้น" in m for m in issues_g))

            tex_same = _make_textured_image(td_p / "t1.jpg", seed=1)
            mp4_dup = td_p / "dup.mp4"
            _encode_frames_to_mp4([tex_same, tex_same, tex_same, tex_same], mp4_dup)
            meta_d, issues_d = qg.check_frames_programmatic(mp4_dup, sample_count=4)
            self.assertFalse(meta_d["passed"])
            self.assertTrue(any("เฟรมซ้ำ" in m for m in issues_d))

            tex_list = [_make_textured_image(td_p / f"u{i}.jpg", seed=10 + i * 7) for i in range(4)]
            mp4_ok = td_p / "ok.mp4"
            _encode_frames_to_mp4(tex_list, mp4_ok)
            meta_o, issues_o = qg.check_frames_programmatic(mp4_ok, sample_count=4)
            self.assertTrue(meta_o["passed"], issues_o)
            self.assertEqual(issues_o, [])

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe required for real audio tests")
    def test_real_ffmpeg_mode09_ducking_and_mode08_lufs_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            voice = td_p / "voice_09.wav"
            _write_synth_speech_wav(voice, dur=12.0, lead_silence=0.9)
            anime_tracks = sorted((ROOT / "assets" / "bgm" / "anime").glob("*.mp3"))
            self.assertTrue(anime_tracks, "Expected real anime BGM tracks in assets/bgm/anime/")

            for track in anime_tracks:
                sep = am.measure_voice_bgm_separation_db(voice, track, mode="09", target_lufs=-14.5)
                self.assertGreaterEqual(sep["separation_db"], 18.0, f"{track.name}: {sep}")
                out_wav = td_p / f"mix_{track.stem}.wav"
                am.normalize_and_duck_audio(
                    voice,
                    out_wav,
                    bgm_path=track,
                    bgm_category="anime",
                    bgm_volume=am.get_default_bgm_volume("09"),
                    target_lufs=-14.5,
                    true_peak_db=-1.5,
                    trim_opening_silence=True,
                )
                st = am._measure_loudnorm_stats(out_wav, target_lufs=-14.5, true_peak_db=-1.5, detect_opening=True)
                self.assertIsNotNone(st)
                self.assertGreaterEqual(st["input_i"], -16.0, track.name)
                self.assertLessEqual(st["input_i"], -14.0, track.name)
                self.assertLessEqual(st["input_tp"], -1.0, track.name)
                self.assertLessEqual(st["opening_silence_sec"], 0.5, track.name)

            # Mode 08 high-crest SFX mastering
            raw08 = td_p / "raw08.wav"
            out08 = td_p / "out08.wav"
            events = [
                {"t": 0.9, "type": "note", "freq": 440.0, "dur": 0.2, "gain": 0.28},
                {"t": 5.5, "type": "shatter", "gain": 0.35},
                {"t": 12.0, "type": "bass", "gain": 0.38},
                {"t": 22.0, "type": "note", "freq": 523.25, "dur": 0.22, "gain": 0.26},
            ]
            phr.synthesize_audio_from_events(events, 30.0, raw08)
            am.normalize_and_duck_audio(
                raw08,
                out08,
                auto_pick_bgm=False,
                compress_transients=True,
                target_lufs=-14.5,
                true_peak_db=-1.5,
                trim_opening_silence=True,
            )
            st08 = am._measure_loudnorm_stats(out08, target_lufs=-14.5, true_peak_db=-1.5, detect_opening=True)
            self.assertIsNotNone(st08)
            self.assertGreaterEqual(st08["input_i"], -16.0)
            self.assertLessEqual(st08["input_i"], -14.0)
            self.assertLessEqual(st08["input_tp"], -1.0)
            self.assertLessEqual(st08["opening_silence_sec"], 0.5)


if __name__ == "__main__":
    unittest.main()
