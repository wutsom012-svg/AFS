# -*- coding: utf-8 -*-
"""Comprehensive regression suite for Mode 11 — Thai 2D Aesthetic Lyric MV Shorts."""
from __future__ import annotations

import io
import json
import math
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

import auto_seo_pack as asp  # noqa: E402
import dharma_drive_sync as dds  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate as qg  # noqa: E402
import shared_media_core as smc  # noqa: E402
import thai_mv_audio as tma  # noqa: E402
import thai_mv_director as tmd  # noqa: E402
import thai_mv_render as tmr  # noqa: E402

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _write_song_with_chorus_peak_wav(path: Path, total_dur: float = 90.0, sr: int = 44100) -> Path:
    """Synthesize a 90s stereo song whose loud rhythmic chorus sits at 32s-76s."""
    t = np.arange(int(total_dur * sr), dtype=np.float32) / float(sr)
    # Soft verse everywhere
    env = np.full_like(t, 0.08)
    # High-energy chorus with rhythmic onset pulses at 32s..76s
    chorus = (t >= 32.0) & (t <= 76.0)
    beat = 0.55 + 0.45 * np.maximum(0.0, np.sin(2.0 * np.pi * 2.2 * t))
    env[chorus] = 0.42 * beat[chorus]
    # Add small quiet dip right at 32.0s for boundary snap test
    dip = (t >= 31.6) & (t <= 32.2)
    env[dip] = 0.03

    left = env * (
        0.55 * np.sin(2.0 * np.pi * 261.63 * t)
        + 0.30 * np.sin(2.0 * np.pi * 523.25 * t)
        + 0.15 * np.sin(2.0 * np.pi * 783.99 * t)
    )
    right = env * (
        0.55 * np.sin(2.0 * np.pi * 329.63 * t)
        + 0.30 * np.sin(2.0 * np.pi * 659.25 * t)
        + 0.15 * np.sin(2.0 * np.pi * 987.77 * t)
    )
    stereo = np.stack([left, right], axis=-1)
    pcm = np.clip(stereo * 32767.0, -32767, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


class TestMode11ThaiMV(unittest.TestCase):
    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg required for Mode 11 audio tests")
    def test_auto_hook_slicer_subtle_sped_up_vocal_focus_and_lufs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            song_wav = _write_song_with_chorus_peak_wav(td_p / "song90.wav", total_dur=90.0)

            # 1) Auto-hook slicer (default 45s -> clamped inside 35-55s) + mastering -16..-14 LUFS + vocal focus
            out_orig = td_p / "master_orig.m4a"
            vocal_orig = td_p / "vocal_focus.mp3"
            info_orig = tma.slice_and_master_music(
                song_wav,
                out_orig,
                clip_mode="auto_hook",
                duration_sec=42.0,
                audio_style="original",
                vocal_focus_out=vocal_orig,
            )
            self.assertTrue(out_orig.is_file() and out_orig.stat().st_size > 20_000)
            self.assertTrue(vocal_orig.is_file() and vocal_orig.stat().st_size > 5_000)
            self.assertGreaterEqual(info_orig["slice_start_sec"], 22.0)
            self.assertLessEqual(info_orig["slice_start_sec"], 45.0)
            self.assertGreaterEqual(info_orig["duration_sec"], 35.0)
            self.assertLessEqual(info_orig["duration_sec"], 55.0)
            self.assertGreaterEqual(info_orig["integrated_lufs"], -16.0)
            self.assertLessEqual(info_orig["integrated_lufs"], -14.0)
            self.assertLessEqual(info_orig["true_peak_dbtp"], -1.0)
            self.assertEqual(info_orig["sample_rate"], 48000)
            self.assertEqual(info_orig["channels"], 2)

            # Confirm vocal-focus temp file is 16kHz mono and did not overwrite master audio
            pr_voc = subprocess.check_output(
                [
                    "ffprobe", "-v", "error", "-select_streams", "a:0",
                    "-show_entries", "stream=sample_rate,channels", "-of", "json", str(vocal_orig),
                ],
                text=True,
            )
            voc_st = json.loads(pr_voc)["streams"][0]
            self.assertEqual(int(voc_st["sample_rate"]), 16000)
            self.assertEqual(int(voc_st["channels"]), 1)

            # 2) subtle_sped_up (+3%) via asetrate=48000*1.03,aresample=48000
            out_fast = td_p / "master_fast.m4a"
            info_fast = tma.slice_and_master_music(
                song_wav,
                out_fast,
                clip_mode="manual",
                start_sec=32.0,
                duration_sec=36.0,
                audio_style="subtle_sped_up",
            )
            self.assertEqual(info_fast["audio_style"], "subtle_sped_up")
            self.assertAlmostEqual(info_fast["speed_factor"], 1.03, places=2)
            self.assertGreaterEqual(info_fast["duration_sec"], 34.0)
            self.assertLessEqual(info_fast["duration_sec"], 38.0)
            self.assertGreaterEqual(info_fast["integrated_lufs"], -16.0)
            self.assertLessEqual(info_fast["integrated_lufs"], -14.0)
            self.assertLessEqual(info_fast["true_peak_dbtp"], -1.0)

    def test_fail_fast_guard_on_youtube_bot_check_and_missing_sources(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(tma.AudioExtractionError) as ctx_empty:
                tma.acquire_source_audio(audio_url="", youtube_url="", dest_dir=td)
            self.assertIn("audio_url", str(ctx_empty.exception))

            fake_proc = subprocess.CompletedProcess(
                args=["yt-dlp"],
                returncode=1,
                stdout="",
                stderr="ERROR: [youtube] Sign in to confirm you're not a bot. Use --cookies",
            )
            with (
                mock.patch("thai_mv_audio.shutil.which", return_value="/usr/bin/yt-dlp"),
                mock.patch("thai_mv_audio.subprocess.run", return_value=fake_proc),
            ):
                with self.assertRaises(tma.AudioExtractionError) as ctx_bot:
                    tma.download_youtube_audio("https://youtu.be/dQw4w9WgXcQ", td)
            msg = str(ctx_bot.exception)
            self.assertIn("audio_url", msg)
            self.assertIn("YT_COOKIES_B64", msg)

    def test_lyric_json_validator_thai_line_limit_and_storyboard(self) -> None:
        noisy_raw = [
            {
                "start": 12.0,
                "end": 18.0,
                "text": "คืนนี้มีดาวเต็มฟ้าและแสงจันทร์ส่องลงมาอบอุ่นใจของเราสองคนเสมอไปไม่เปลี่ยนแปลง",
                "words": [],
            },
            {
                "start": -2.0,
                "end": 13.5,  # overlaps with next cue & negative start
                "text": "ใต้แสงจันทร์คืนนี้ มีเพียงเราสองคนข้างกัน",
                "words": [{"text": "ใต้แสงจันทร์", "start": 0.0, "end": 1.5}],
            },
            {
                "start": 17.5,
                "end": 55.0,  # exceeds clip duration 40s
                "text": "ขอเก็บความทรงจำนี้ไว้ในหัวใจตลอดไป",
            },
        ]
        validated = tmd.validate_and_normalize_lyrics(noisy_raw, duration_sec=40.0, mood="romantic")
        self.assertGreaterEqual(len(validated), 3)

        prev_end = 0.0
        for cue in validated:
            self.assertGreaterEqual(cue["start"], 0.0)
            self.assertLess(cue["start"], cue["end"])
            self.assertLessEqual(cue["end"], 40.0)
            self.assertGreaterEqual(cue["start"], prev_end - 1e-6)
            prev_end = cue["end"]

            lines = cue["text"].splitlines()
            self.assertGreaterEqual(len(lines), 1)
            self.assertLessEqual(len(lines), 2)
            for ln in lines:
                self.assertLessEqual(len(ln), 24, f"Line exceeds 24 chars: {ln!r} ({len(ln)})")
                # Never start a line with an orphaned Thai combining mark
                self.assertIsNone(tmd._THAI_COMBINING_RE.match(ln[0]), f"Orphan combining mark in {ln!r}")

            self.assertTrue(cue["words"])
            w_prev = cue["start"]
            for w in cue["words"]:
                self.assertGreaterEqual(w["start"], cue["start"] - 1e-3)
                self.assertLess(w["start"], w["end"])
                self.assertLessEqual(w["end"], cue["end"] + 1e-3)
                self.assertGreaterEqual(w["start"], w_prev - 1e-3)
                w_prev = w["end"]

        # Custom lyrics deterministic alignment fallback
        custom_res = tmd.validate_and_normalize_lyrics(
            [],
            duration_sec=36.0,
            custom_lyrics="คิดถึงเธอทุกคืน\nใต้แสงจันทร์สีทอง\nอยากจับมือเธอไว้",
            mood="nostalgic",
        )
        self.assertEqual(len(custom_res), 3)
        self.assertIn("คิดถึงเธอ", custom_res[0]["text"])

        # Storyboard covers 6-8 continuous scenes spanning [0.0, 40.0]
        sb = tmd.validate_and_normalize_storyboard([], duration_sec=40.0, mood="heartbreak", seed=777)
        self.assertGreaterEqual(len(sb), 6)
        self.assertLessEqual(len(sb), 8)
        self.assertEqual(sb[0]["start"], 0.0)
        self.assertEqual(sb[-1]["end"], 40.0)
        for i in range(1, len(sb)):
            self.assertAlmostEqual(sb[i]["start"], sb[i - 1]["end"], places=3)
            self.assertIn(sb[i]["scene_type"], tmd.VALID_SCENE_TYPES)
            self.assertIn(sb[i]["couple_pose"], tmd.VALID_COUPLE_POSES)

    def test_playwright_renders_all_8_scenes_and_4_moods_with_thai_gold_karaoke(self) -> None:
        if tmr.sync_playwright is None:
            self.skipTest("playwright required for Mode 11 2D SVG render test")

        html_file = ROOT / "engine" / "thai_mv_2d" / "index.html"
        self.assertTrue(html_file.is_file())

        # Build a plan containing ALL 8 curated scenes cycling through ALL 4 moods
        storyboard = []
        poses = list(tmd.VALID_COUPLE_POSES)
        motions = list(tmd.VALID_CAMERA_MOTIONS)
        moods = list(tmd.VALID_MOODS)
        for idx, sc_type in enumerate(tmd.VALID_SCENE_TYPES):
            storyboard.append({
                "index": idx,
                "start": float(idx * 4.0),
                "end": float((idx + 1) * 4.0),
                "scene_type": sc_type,
                "mood": moods[idx % len(moods)],
                "couple_pose": poses[idx % len(poses)],
                "camera_motion": motions[idx % len(motions)],
            })

        lyrics = tmd.validate_and_normalize_lyrics(
            [
                {"start": 0.5, "end": 7.5, "text": "ใต้แสงจันทร์คืนนี้\nมีเพียงเราสองคนข้างกัน"},
                {"start": 8.5, "end": 15.5, "text": "สายฝนโปรยลงเบาๆ\nยังจำวันเก่าได้ดี"},
                {"start": 16.5, "end": 23.5, "text": "แสงเย็นส่องทางเดิน\nความทรงจำไม่เคยจาง"},
                {"start": 24.5, "end": 31.5, "text": "แสงเช้ากำลังทอประกาย\nเริ่มต้นใหม่ไปด้วยกัน"},
            ],
            duration_sec=32.0,
        )

        with tempfile.TemporaryDirectory() as td:
            wm_dir = Path(td) / "wm"
            wm_dir.mkdir()
            shutil.copy2(ROOT / "assets" / "watermarks" / "config.json", wm_dir / "config.json")
            # Create a custom 11.png logo (Mode 11 @wureqphysics) to verify engine loads PNG watermark at x=44, y=215
            im_wm = Image.new("RGBA", (240, 120), (0, 0, 0, 0))
            ImageDraw.Draw(im_wm).rounded_rectangle((40, 20, 200, 100), radius=16, fill=(255, 255, 255, 255))
            im_wm.save(wm_dir / "11.png", format="PNG")
            wm_payload = tmr.load_mode11_watermark_payload(watermarks_dir=wm_dir)
            self.assertTrue(wm_payload["has_logo"])

            plan = {
                "song_title": "คืนนี้ใต้แสงจันทร์",
                "artist": "Test Artist",
                "duration_sec": 32.0,
                "fps": 30,
                "seed": tmd.derive_song_seed("คืนนี้ใต้แสงจันทร์"),
                "detected_mood": "romantic",
                "lyrics": lyrics,
                "storyboard": storyboard,
                "watermark": wm_payload,
            }

            scene_means = []
            with tmr.sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
                page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
                page.goto(html_file.resolve().as_uri(), wait_until="load")
                boot = page.evaluate("(pl) => window.initMV(pl)", plan)
                self.assertTrue(boot["ok"])
                self.assertTrue(page.evaluate("() => window.waitWatermarkReady()"))

                for idx, sc_type in enumerate(tmd.VALID_SCENE_TYPES):
                    t_probe = idx * 4.0 + 1.8
                    st = page.evaluate("(t) => window.seekTime(t)", t_probe)
                    self.assertEqual(st["sceneType"], sc_type)
                    self.assertEqual(st["mood"], moods[idx % len(moods)])
                    self.assertEqual(st["watermark"]["left"], 44)
                    self.assertEqual(st["watermark"]["top"], 215)
                    self.assertTrue(st["watermark"]["hasImg"])
                    self.assertGreaterEqual(st["lyricBoxTop"], 1290)
                    self.assertLessEqual(st["lyricBoxBottom"], 1560)
                    if st["activeLyric"]:
                        self.assertEqual(st["activeWordColor"], "rgb(253, 224, 71)")

                    shot = page.screenshot(type="jpeg", quality=92)
                    with Image.open(io.BytesIO(shot)) as im:
                        self.assertEqual(im.size, (1080, 1920))
                        arr = np.asarray(im, dtype=np.float32)
                        self.assertGreater(float(arr.std()), 15.0, f"Blank/flat render for scene {sc_type}")
                        scene_means.append(tuple(arr.mean(axis=(0, 1)).round(1)))

                browser.close()

            # Ensure the 4 moods + 8 scenes produce visually distinct frames
            self.assertGreaterEqual(len(set(scene_means)), 4)

    def test_mode11_workflow_yaml_delivery_profile_and_drive_mapping(self) -> None:
        wf_path = ROOT / ".github" / "workflows" / "11_thai_mv_shorts.yml"
        self.assertTrue(wf_path.is_file())
        raw = wf_path.read_text(encoding="utf-8")
        self.assertNotIn("HF_TOKEN", raw)
        self.assertIn("USE_PAID_IMAGE: 'false'", raw)
        self.assertIn("fonts-thai-tlwg", raw)

        wf = yaml.safe_load(raw)
        on_cfg = wf.get(True) if True in wf else wf.get("on", {})
        inputs = on_cfg["workflow_dispatch"]["inputs"]
        self.assertLessEqual(len(inputs), 10)
        self.assertEqual(
            list(inputs.keys()),
            [
                "youtube_url",
                "audio_url",
                "song_title",
                "clip_mode",
                "start_sec",
                "duration_sec",
                "audio_style",
                "custom_lyrics",
                "mood_override",
                "send_telegram",
            ],
        )
        self.assertEqual(inputs["clip_mode"]["default"], "auto_hook")
        self.assertEqual(inputs["audio_style"]["default"], "original")
        self.assertEqual(inputs["mood_override"]["default"], "auto")
        self.assertIs(inputs["send_telegram"]["default"], True)

        # Delivery profile Mode 11: 9:16 shortform, no _SHORT.mp4, no _thumb.jpg
        prof = pd.get_mode_delivery_profile("11")
        self.assertEqual(prof["group"], "shortform")
        self.assertEqual(prof["aspect_ratio"], "9:16")
        self.assertEqual((prof["expected_width"], prof["expected_height"]), (1080, 1920))
        self.assertFalse(prof["generate_short"])
        self.assertFalse(prof["generate_thumbnail"])

        # Drive folder mapping in both Python & GAS
        self.assertEqual(dds.resolve_drive_subfolder("THAI_MV_2D", "MV11_TEST"), "11_MVเพลงไทย_2D")
        gas_txt = (ROOT / "scripts" / "gas_dharma_drive_organizer.gs").read_text(encoding="utf-8")
        self.assertIn("11_MVเพลงไทย_2D", gas_txt)

        # SEO caption pack for Mode 11: includes song credit & #Shorts, NO long Timestamps
        with tempfile.TemporaryDirectory() as td:
            seo = asp.generate_seo_pack(
                "MV11_DEMO",
                "เพลง: คืนนี้ใต้แสงจันทร์ — ศิลปินตัวอย่าง",
                td,
                mode="11",
                reference="เพลง: คืนนี้ใต้แสงจันทร์ — ศิลปินตัวอย่าง",
                keys=[],
            )
            cap_txt = Path(seo["caption_path"]).read_text(encoding="utf-8")
            self.assertIn("คืนนี้ใต้แสงจันทร์", cap_txt)
            self.assertIn("=== YOUTUBE SHORTS ===", cap_txt)
            self.assertIn("=== TIKTOK ===", cap_txt)
            self.assertIn("=== FACEBOOK REELS ===", cap_txt)
            self.assertIn("#Shorts", cap_txt)
            self.assertNotIn("Timestamps:", cap_txt)

        # QC Gate skips voice-over-BGM clarity for music-only Mode 11
        clarity_meta, clarity_issues = qg.check_voice_over_bgm_clarity(Path("dummy.mp4"), mode="11")
        self.assertTrue(clarity_meta["skipped"])
        self.assertEqual(clarity_issues, [])

        # Confirm Mode 10 (dharma_studio.yml) was not overwritten
        self.assertTrue((ROOT / ".github" / "workflows" / "dharma_studio.yml").is_file())

    def test_mode11_qc_gate_lyric_outro_sync_and_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # 1) Normal Thai MV with 3s instrumental outro after final sung lyric (32s vs 35s) -> PASS
            srt_ok = td_p / "mv_ok.srt"
            srt_ok.write_text(
                "1\n00:00:01,000 --> 00:00:15,000\nใต้แสงจันทร์คืนนี้\n\n"
                "2\n00:00:16,000 --> 00:00:32,000\nมีเพียงเราสองคนข้างกัน\n",
                encoding="utf-8",
            )
            meta_ok, issues_ok = qg.check_srt_audio_sync(
                srt_ok,
                video_duration=35.0,
                speech_end_sec=35.0,
                mode="11",
            )
            self.assertEqual(issues_ok, [], f"Mode 11 should allow instrumental outro: {issues_ok}")
            self.assertTrue(meta_ok.get("lyric_music_mode"))
            self.assertEqual(meta_ok.get("drift_ms"), 0.0)

            # 2) Same SRT in speech mode ("09") MUST still fail speech-end ±200ms drift check
            _, issues_speech = qg.check_srt_audio_sync(
                srt_ok,
                video_duration=35.0,
                speech_end_sec=35.0,
                mode="09",
            )
            self.assertTrue(any("±200ms" in x for x in issues_speech), f"Speech mode must keep strict sync: {issues_speech}")

            # 3) Mode 11 lyric extending past video end MUST fail
            srt_over = td_p / "mv_over.srt"
            srt_over.write_text(
                "1\n00:00:01,000 --> 00:00:36,200\nเนื้อร้องเกินความยาวคลิป\n",
                encoding="utf-8",
            )
            _, issues_over = qg.check_srt_audio_sync(
                srt_over,
                video_duration=35.0,
                mode="11",
            )
            self.assertTrue(any("เกินความยาวคลิปเพลง" in x for x in issues_over), f"Expected overflow error: {issues_over}")

            # 4) Mode 11 overlapping cues MUST still fail
            srt_overlap = td_p / "mv_overlap.srt"
            srt_overlap.write_text(
                "1\n00:00:01,000 --> 00:00:10,000\nท่อนแรก\n\n"
                "2\n00:00:09,000 --> 00:00:15,000\nท่อนสองทับซ้อน\n",
                encoding="utf-8",
            )
            _, issues_ov = qg.check_srt_audio_sync(
                srt_overlap,
                video_duration=35.0,
                mode="11",
            )
            self.assertTrue(any("ทับซ้อนเวลา" in x for x in issues_ov), f"Expected overlap error: {issues_ov}")

    def test_mode11_cli_safe_numeric_parsing_and_workflow_secrets(self) -> None:
        # 1) _parse_sec_value tolerates whitespace, unit suffixes, MM:SS, and invalid strings
        self.assertEqual(tmr._parse_sec_value("45", 45.0), 45.0)
        self.assertEqual(tmr._parse_sec_value("45s", 45.0), 45.0)
        self.assertEqual(tmr._parse_sec_value("35 วิ", 45.0), 35.0)
        self.assertEqual(tmr._parse_sec_value("1:15", 0.0), 75.0)
        self.assertEqual(tmr._parse_sec_value("   ", 45.0), 45.0)
        self.assertEqual(tmr._parse_sec_value("abc", 45.0), 45.0)
        self.assertEqual(tmr._parse_int_safe("30fps", 30), 30)
        self.assertEqual(tmr._parse_int_safe("", 30), 30)

        # 2) Workflow wires NVIDIA_API_KEY, Free-Only lock, and zero stale BGM path refs
        stale_bgm_prefix = "/".join(("assets", "audio", "bgm"))
        wf_raw = (ROOT / ".github" / "workflows" / "11_thai_mv_shorts.yml").read_text(encoding="utf-8")
        self.assertNotIn(stale_bgm_prefix, wf_raw)
        wf = yaml.safe_load(wf_raw)
        job_env = wf["jobs"]["render_thai_mv_shorts"]["env"]
        self.assertEqual(job_env.get("USE_PAID_IMAGE"), "false")
        self.assertEqual(job_env.get("KEY_PRIORITY"), "FREE_ONLY")
        self.assertEqual(job_env.get("NVIDIA_API_KEY"), "${{ secrets.NVIDIA_API_KEY }}")


if __name__ == "__main__":
    unittest.main()
