# -*- coding: utf-8 -*-
"""Unit tests for scripts/segment_cache.py (offline, mocked FFmpeg)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import qc_gate as qg  # noqa: E402
import segment_cache as sc  # noqa: E402


def _write_wav(path: Path, duration_sec: float = 1.0, sr: int = 8000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, int(round(duration_sec * sr)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x01\x00" * n_frames)
    return path


class TestSegmentCache(unittest.TestCase):
    def test_mode_normalization_and_artifact_name(self) -> None:
        self.assertEqual(sc.normalize_mode_code("01"), "01")
        self.assertEqual(sc.normalize_mode_code("AUDIOBOOK"), "01")
        self.assertEqual(sc.normalize_mode_code("BOOK_FILE"), "01")
        self.assertEqual(sc.normalize_mode_code("2"), "02")
        self.assertEqual(sc.normalize_mode_code("TRIPITAKA_SERIES"), "02")
        self.assertEqual(sc.normalize_mode_code("SUTTACENTRAL_VERBATIM"), "02")
        self.assertEqual(sc.normalize_mode_code("PROMPT_HISTORY"), "03")
        self.assertEqual(sc.normalize_mode_code("HISTORY_LONGFORM"), "03")
        self.assertEqual(sc.normalize_mode_code("9"), "09")
        self.assertEqual(sc.normalize_mode_code("AUTO_ANIME"), "09")
        self.assertEqual(sc.artifact_name_for_episode("TRIPITAKA_SERIES", "ud 1.1/part1"), "segment-cache-02-ud_1.1_part1")

    def test_save_load_manifest_schema_and_image_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src_dir = td_p / "src"
            src_dir.mkdir()
            w1 = _write_wav(src_dir / "a1.wav", 1.5)
            w2 = _write_wav(src_dir / "a2.wav", 2.0)
            w3 = _write_wav(src_dir / "a3.wav", 1.25)
            img1 = src_dir / "scene_a.jpg"
            img2 = src_dir / "scene_b.jpg"
            img1.write_bytes(b"IMG-BYTES-1")
            img2.write_bytes(b"IMG-BYTES-2")

            bgm_repo = ROOT / "assets" / "bgm" / "dharma"
            repo_bgm = next((p for p in sorted(bgm_repo.glob("*.mp3")) if p.is_file()), None)
            bgm_arg = str(repo_bgm) if repo_bgm else ""

            cache_dir = td_p / "cache"
            manifest = sc.save_segment_cache(
                cache_dir,
                mode="TRIPITAKA_SERIES",
                episode_id="UD1_1",
                bgm_path=bgm_arg,
                title="ทดสอบตอนที่ 1",
                segments=[
                    {
                        "line_id": 1,
                        "text_display": "พุทธกาลมีเรื่องเล่าสำคัญ",
                        "text_tts": "พุด-ทะ-กานมีเรื่องเล่าสำคัญ",
                        "audio_path": str(w1),
                        "scene_image_path": str(img1),
                        "start_sec": 0.0,
                        "end_sec": 1.5,
                    },
                    {
                        "line_id": 2,
                        "text_display": "ทว่าคนทั้งหลายไม่ทันสังเกต",
                        "text_tts": "ทะว่าคนทั้งหลายไม่ทันสังเกต",
                        "audio_path": str(w2),
                        "scene_image_path": str(img1),  # shared image
                        "start_sec": 1.5,
                        "end_sec": 3.5,
                    },
                    {
                        "line_id": 3,
                        "text_display": "จึงเกิดความเข้าใจคลาดเคลื่อน",
                        "text_tts": "จึงเกิดความเข้าใจคลาดเคลื่อน",
                        "audio_path": str(w3),
                        "scene_image_path": str(img2),
                        "start_sec": 3.5,
                        "end_sec": 4.75,
                    },
                ],
            )

            self.assertEqual(manifest["mode"], "02")
            self.assertEqual(manifest["episode_id"], "UD1_1")
            if repo_bgm:
                self.assertTrue(manifest["bgm_path"].startswith("assets/bgm/"))
            self.assertEqual(len(manifest["segments"]), 3)
            self.assertEqual(manifest["segments"][0]["audio_path"], "audio/seg_001.wav")
            self.assertEqual(manifest["segments"][1]["audio_path"], "audio/seg_002.wav")
            self.assertEqual(manifest["segments"][2]["audio_path"], "audio/seg_003.wav")
            # Shared image deduplicated
            self.assertEqual(manifest["segments"][0]["scene_image_path"], manifest["segments"][1]["scene_image_path"])
            self.assertNotEqual(manifest["segments"][0]["scene_image_path"], manifest["segments"][2]["scene_image_path"])
            self.assertEqual(len(list((cache_dir / "images").iterdir())), 2)
            self.assertEqual(sc.probe_wav_duration(cache_dir / "audio" / "seg_002.wav"), 2.0)

            loaded, root_dir = sc.load_segment_cache(cache_dir)
            self.assertEqual(root_dir.resolve(), cache_dir.resolve())
            self.assertEqual(loaded["episode_id"], "UD1_1")

            srt_text = (cache_dir / "subtitles.srt").read_text(encoding="utf-8")
            meta, issues = qg.validate_srt_content(srt_text)
            self.assertEqual(issues, [])
            self.assertEqual(meta["cue_count"], 3)
            # Raw display text kept untouched in SRT
            self.assertIn("พุทธกาล", srt_text)
            self.assertNotIn("พุด-ทะ-กาน", srt_text)

    def test_mp3_conversion_mocked_and_fallback_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mp3_src = td_p / "s01.mp3"
            mp3_src.write_bytes(b"FAKE-MP3-DATA")

            def fake_ffmpeg(cmd, **_kwargs):
                out_wav = Path(cmd[-1])
                _write_wav(out_wav, 1.0)
                m = mock.MagicMock()
                m.returncode = 0
                m.stdout = ""
                m.stderr = ""
                return m

            with mock.patch("segment_cache.subprocess.run", side_effect=fake_ffmpeg) as m_run:
                res = sc.save_segment_cache(
                    td_p / "cache_ok",
                    mode="09",
                    episode_id="EP01",
                    segments=[{"line_id": 1, "text_display": "สวัสดี", "text_tts": "สวัสดี", "audio_path": str(mp3_src), "scene_image_path": "", "start_sec": 0.0, "end_sec": 1.0}],
                )
            self.assertEqual(res["segments"][0]["audio_path"], "audio/seg_001.wav")
            self.assertEqual(m_run.call_args.args[0][0], "ffmpeg")

            with mock.patch("segment_cache.subprocess.run", side_effect=FileNotFoundError("no ffmpeg")):
                res_fb = sc.save_segment_cache(
                    td_p / "cache_fb",
                    mode="09",
                    episode_id="EP01",
                    segments=[{"line_id": 1, "text_display": "สวัสดี", "text_tts": "สวัสดี", "audio_path": str(mp3_src), "scene_image_path": "", "start_sec": 0.0, "end_sec": 1.0}],
                )
            self.assertEqual(res_fb["segments"][0]["audio_path"], "audio/seg_001.mp3")
            self.assertTrue((td_p / "cache_fb" / "audio" / "seg_001.mp3").is_file())

    def test_pack_unpack_zip_folder_nested_and_zipslip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            w1 = _write_wav(td_p / "w1.wav", 1.1)
            cache_dir = td_p / "orig_cache"
            sc.save_segment_cache(
                cache_dir,
                mode="03",
                episode_id="HIST01",
                segments=[{"line_id": 1, "text_display": "ประวัติศาสตร์", "text_tts": "ประวัติศาสตร์", "audio_path": str(w1), "scene_image_path": "", "start_sec": 0.0, "end_sec": 1.1}],
            )

            folder_copy = sc.pack_segment_cache(cache_dir, td_p / "packed_dir", fmt="folder")
            self.assertTrue((folder_copy / sc.MANIFEST_FILENAME).is_file())

            zip_path = sc.pack_segment_cache(cache_dir, td_p / "packed.zip", fmt="zip")
            self.assertTrue(zip_path.is_file())

            loaded_zip, unpacked_dir = sc.load_segment_cache(zip_path, extract_dir=td_p / "unpacked")
            self.assertEqual(loaded_zip["episode_id"], "HIST01")
            self.assertTrue((unpacked_dir / "audio" / "seg_001.wav").is_file())

            # Nested artifact download folder containing zip
            dl_parent = td_p / "artifact_dl"
            dl_parent.mkdir()
            (dl_parent / "segment-cache-03-HIST01.zip").write_bytes(zip_path.read_bytes())
            loaded_nested, _ = sc.load_segment_cache(dl_parent, episode_id="HIST01")
            self.assertEqual(loaded_nested["episode_id"], "HIST01")

            # Zip-slip guard
            evil_zip = td_p / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../escape.txt", "boom")
            with self.assertRaises(ValueError):
                sc.unpack_segment_cache(evil_zip, td_p / "safe_out")

    def test_recalculate_timeline_and_invalid_manifest(self) -> None:
        segs = [
            {"line_id": 1, "text_display": "a", "text_tts": "a", "audio_path": "audio/seg_001.wav", "scene_image_path": "", "start_sec": 0.0, "end_sec": 2.0},
            {"line_id": 2, "text_display": "b", "text_tts": "b", "audio_path": "audio/seg_002.wav", "scene_image_path": "", "start_sec": 2.5, "end_sec": 4.0},
            {"line_id": 3, "text_display": "c", "text_tts": "c", "audio_path": "audio/seg_003.wav", "scene_image_path": "", "start_sec": 9.0, "end_sec": 10.0},
        ]
        recalc = sc.recalculate_timeline(segs, preserve_gaps=True)
        self.assertEqual(recalc[0]["start_sec"], 0.0)
        self.assertEqual(recalc[0]["end_sec"], 2.0)
        self.assertEqual(recalc[1]["start_sec"], 2.5)
        self.assertEqual(recalc[1]["end_sec"], 4.0)
        # Gap clamped to 2.0s max
        self.assertEqual(recalc[2]["start_sec"], 6.0)
        self.assertEqual(recalc[2]["end_sec"], 7.0)

        with self.assertRaises(ValueError):
            sc.validate_manifest({"mode": "02", "episode_id": "EP1", "bgm_path": "", "segments": []})
        with self.assertRaises(ValueError):
            sc.validate_manifest(
                {
                    "mode": "02",
                    "episode_id": "EP1",
                    "bgm_path": "",
                    "segments": [{"line_id": 1, "text_display": "x", "text_tts": "x", "audio_path": "a.wav", "scene_image_path": "", "start_sec": 2.0, "end_sec": 1.0}],
                }
            )


if __name__ == "__main__":
    unittest.main()
