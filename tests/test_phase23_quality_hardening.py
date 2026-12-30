# -*- coding: utf-8 -*-
"""Unit tests covering Phase 2 & 3 delivery profiles, strict QC gate, and mode-specific bug fixes."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_compile_longform as acl  # noqa: E402
import auto_seo_pack as seo  # noqa: E402
import physics_hydrogen_render as phr  # noqa: E402
import production_delivery as pd  # noqa: E402
import qc_gate as qg  # noqa: E402
import single_shot_tts as sst  # noqa: E402
import ton_freestyle_talk_engine as tft  # noqa: E402


def _mock_proc(returncode: int = 0, stdout: str = "", stderr: str = ""):
    p = mock.MagicMock()
    p.returncode = returncode
    p.stdout = stdout
    p.stderr = stderr
    return p


class TestPhase2DeliveryProfilesAndQCGate(unittest.TestCase):
    def test_mode_delivery_profiles_split_long_and_short(self) -> None:
        for m in ("01", "02", "03", "92"):
            prof = pd.get_mode_delivery_profile(m)
            self.assertEqual(prof["group"], "longform")
            self.assertEqual(prof["aspect_ratio"], "16:9")
            self.assertFalse(prof["generate_short"])
            self.assertTrue(prof["generate_thumbnail"])
            self.assertEqual(prof["caption_platforms"], ("youtube_long", "facebook"))

        for m in ("05", "07", "08", "09"):
            prof = pd.get_mode_delivery_profile(m)
            self.assertEqual(prof["group"], "shortform")
            self.assertEqual(prof["aspect_ratio"], "9:16")
            self.assertEqual((prof["expected_width"], prof["expected_height"]), (1080, 1920))
            self.assertFalse(prof["generate_short"])
            self.assertFalse(prof["generate_thumbnail"])
            self.assertEqual(prof["caption_platforms"], ("youtube_shorts", "tiktok", "facebook_reels"))

    def test_strict_qc_gate_raises_qc_gate_blocked_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mp4 = td_p / "ep.mp4"
            mp4.write_bytes(b"MP4")
            qc_bad = qg.QCResult(passed=False, issues=["LUFS fail"], metrics={}, telegram_summary="❌ QC FAILED")
            with (
                mock.patch.dict(os.environ, {"ENABLE_PRODUCTION_SUITE": "true", "STRICT_QC_GATE": "true"}, clear=False),
                mock.patch("production_delivery.apply_branding_to_video", return_value={"branding_type": "watermark", "applied": False}),
                mock.patch("production_delivery.audio_mastering.normalize_and_duck_audio", return_value={"target_lufs": -14.5, "true_peak_db": -1.5, "bgm_used": False}),
                mock.patch("production_delivery.auto_seo_pack.generate_seo_pack", side_effect=RuntimeError("skip")),
                mock.patch("production_delivery.qc_gate.run_qc_gate", return_value=qc_bad),
                mock.patch("production_delivery.shared_media_core.ffprobe_video_meta", return_value=(1080, 1920, 30)),
            ):
                with self.assertRaises(pd.QCGateBlockedError):
                    pd.run_delivery_production_suite(mp4, mode="08", episode_id="PHYS1", aspect_ratio="9:16", output_dir=td_p / "out")
            # Bundle is still written for debugging before raising
            self.assertTrue((td_p / "out" / pd.BUNDLE_FILENAME).is_file())

    def test_qc_gate_lufs_sync_geometry_caption_and_vision_score(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "ep.mp4"
            vid.write_bytes(b"MP4")
            srt = td_p / "ep.srt"
            srt.write_text("1\n00:00:02,000 --> 00:00:10,500\nซับเกิน\n", encoding="utf-8")

            # LUFS out of range and TP > -1.0
            bad_ln = '{"input_i" : "-12.20", "input_tp" : "-0.40"}'
            with mock.patch("qc_gate.subprocess.run", return_value=_mock_proc(0, stderr=bad_ln)):
                _, l_issues = qg.check_audio_loudness_lufs(vid, require_lufs=True)
            self.assertEqual(len(l_issues), 2)

            good_ln = '{"input_i" : "-14.60", "input_tp" : "-1.50"}'
            with mock.patch("qc_gate.subprocess.run", return_value=_mock_proc(0, stderr=good_ln)):
                _, l_ok = qg.check_audio_loudness_lufs(vid, require_lufs=True)
            self.assertEqual(l_ok, [])

            # SRT sync drift > 200ms fails
            _, s_issues = qg.check_srt_audio_sync(srt, video_duration=14.0, intro_duration=2.0, outro_duration=4.0, max_drift_sec=0.2)
            self.assertTrue(any("+500ms" in m for m in s_issues))
            _, s_ok = qg.check_srt_audio_sync(srt, video_duration=14.4, intro_duration=2.0, outro_duration=4.0, max_drift_sec=0.2)
            self.assertEqual(s_ok, [])

            # Geometry mismatch on 9:16
            geom_bad = json.dumps({"streams": [{"width": 720, "height": 1280, "sample_aspect_ratio": "1:1"}]})
            with mock.patch("qc_gate.subprocess.run", return_value=_mock_proc(0, stdout=geom_bad)):
                _, g_issues = qg.check_video_geometry(vid, expected_aspect_ratio="9:16", expected_width=1080, expected_height=1920)
            self.assertTrue(g_issues)

            # Caption checks
            cap_long_bad = td_p / "long_bad.txt"
            cap_long_bad.write_text("=== YOUTUBE ===\n#Shorts\n=== TIKTOK ===\n=== FACEBOOK ===\n", encoding="utf-8")
            meta_fb = td_p / "m.json"
            meta_fb.write_text('{"source":"fallback"}', encoding="utf-8")
            _, c_issues = qg.check_caption_and_meta(cap_long_bad, meta_fb, mode="02")
            self.assertTrue(any("fallback" in m for m in c_issues))
            self.assertTrue(any("TIKTOK" in m for m in c_issues))
            self.assertTrue(any("#Shorts" in m for m in c_issues))

            cap_short_bad = td_p / "short_bad.txt"
            cap_short_bad.write_text("=== YOUTUBE SHORTS ===\nTimestamps:\n00:00 A\n=== TIKTOK ===\n=== FACEBOOK REELS ===\n", encoding="utf-8")
            _, cs_issues = qg.check_caption_and_meta(cap_short_bad, mode="07")
            self.assertTrue(any("#Shorts" in m for m in cs_issues))
            self.assertTrue(any("Timestamps" in m for m in cs_issues))

            # Vision QC score < 8 fails
            thumb = td_p / "t.jpg"
            Image.new("RGB", (64, 64), (40, 40, 40)).save(thumb, format="JPEG")
            def _fake_vis(**_kw):
                return "", {
                    "ok": True,
                    "model": "gemini-2.5-flash",
                    "value": {
                        "double_subtitles": False,
                        "wall_of_text": False,
                        "text_clipping_or_unreadable": False,
                        "thai_font_broken": False,
                        "geometry_distorted": False,
                        "style_violation": True,
                        "thumb_issue": False,
                        "score": 6.5,
                        "summary": "ดวงจันทร์ซ้อน",
                    },
                }
            with mock.patch("gemini_client.generate_content_with_rotation", side_effect=_fake_vis):
                vr = qg.run_visual_qc(thumb_path=thumb, keys=["free-k"], mode="02")
            self.assertFalse(vr["passed"])
            self.assertTrue(any("style_violation" in m for m in vr["issues"]))
            self.assertTrue(any("6.5/10" in m for m in vr["issues"]))

    def test_seo_json_leak_sanitization(self) -> None:
        raw = '{"youtube_shorts":{"title":"t"}}'
        self.assertEqual(seo._sanitize_json_leak_text(raw), "")
        self.assertEqual(seo._sanitize_json_leak_text("ข้อความปกติ"), "ข้อความปกติ")


class TestPhase3ModeFixes(unittest.TestCase):
    def test_karaoke_scene_bounds_and_js_rules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            kmap = sst.build_karaoke_map_for_scenes(
                ["ฉากแรกทดสอบ", "ฉากสองทดสอบ"],
                [Path(td) / "s01.mp3", Path(td) / "s02.mp3"],
                category="anime",
                enabled=True,
                scene_bounds=[(0.0, 2.0), (2.25, 5.0)],
            )
        self.assertEqual(kmap["scenes"][0]["start"], 0.0)
        self.assertEqual(kmap["scenes"][0]["end"], 2.0)
        self.assertEqual(kmap["scenes"][1]["start"], 2.25)
        self.assertEqual(kmap["scenes"][1]["end"], 5.0)
        self.assertEqual(kmap["total_duration"], 5.0)

        k_js = (ROOT / "engine" / "karaoke_sync.js").read_text(encoding="utf-8")
        self.assertIn(".sub-clip,.sub-inner,.subtitle-box{display:none!important", k_js)
        self.assertIn("'Loma'", k_js)

        ck_js = (ROOT / "engine" / "v92_comic_kit_loader.js").read_text(encoding="utf-8")
        self.assertIn("KIT.enable_danmaku === true", ck_js)
        self.assertIn('angerEl = mk("anger", 84)', ck_js)

    def test_mode05_dangling_short_tail_merged(self) -> None:
        cues = tft._split_sub_cues("นี่คือประโยคยาวพอดีเลยครับ เอง", 0.0, 4.0)
        flat = " ".join(c["html"] for c in cues)
        self.assertNotIn("<br/>เอง", flat)

    def test_mode08_expected_size_check_and_prompt_rules(self) -> None:
        b1 = io.BytesIO()
        b2 = io.BytesIO()
        im1 = Image.new("RGB", (200, 400), (10, 10, 30))
        im2 = Image.new("RGB", (200, 400), (10, 10, 30))
        im1.paste((255, 255, 255), (20, 120, 80, 180))
        im2.paste((255, 255, 255), (100, 200, 160, 260))
        im1.save(b1, format="JPEG")
        im2.save(b2, format="JPEG")
        ok_1arg, _ = phr._check_physics_frames_active([b1.getvalue(), b2.getvalue()])
        self.assertTrue(ok_1arg)
        ok_bad_sz, reason = phr._check_physics_frames_active([b1.getvalue(), b2.getvalue()], expected_size=(1080, 1920))
        self.assertFalse(ok_bad_sz)
        self.assertIn("mismatch", reason)
        self.assertNotIn("?!", phr.FALLBACK_JS)
        prompt = phr.build_generation_prompt("", "BOUNCING_RING")
        self.assertIn("ctx.scale", prompt)
        self.assertIn("Liberation Sans", prompt)
        self.assertIn("ENGLISH", prompt.upper())
        self.assertIsNone(phr.THAI_CHAR_RE.search(phr.FALLBACK_JS))
        self.assertIsNone(phr.THAI_CHAR_RE.search(prompt))

    def test_mode92_github_artifact_fallback_and_fps_norm(self) -> None:
        self.assertEqual(acl._normalize_fps(23.98), 24.0)
        kept, skipped = acl.filter_compatible_clips([
            ("a.mp4", {"vcodec": "h264", "width": 1280, "height": 720, "fps": 23.98, "acodec": "aac", "sample_rate": "44100"}),
            ("b.mp4", {"vcodec": "h264", "width": 1280, "height": 720, "fps": 24.0, "acodec": "aac", "sample_rate": "44100"}),
        ])
        self.assertEqual(len(kept), 2)
        self.assertEqual(skipped, [])

        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("tripitaka_ud1.mp4", b"X" * 25_000)
            zf.writestr("tripitaka_ud1_SHORT.mp4", b"Y" * 25_000)

        def fake_get(url, **_kw):
            resp = mock.MagicMock()
            resp.status_code = 200
            if "/runs?" in url:
                resp.json.return_value = {"workflow_runs": [{"id": 12345, "artifacts_url": "https://api.github.com/r/1/artifacts"}]}
            elif "/artifacts" in url:
                resp.json.return_value = {"artifacts": [
                    {"name": "segment-cache-02-x", "expired": False, "archive_download_url": "https://skip"},
                    {"name": "tripitaka-long-mp4-1", "expired": False, "archive_download_url": "https://dl/zip"},
                ]}
            else:
                resp.content = zbuf.getvalue()
            return resp

        with tempfile.TemporaryDirectory() as td:
            dest = Path(td)
            with (
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok", "GITHUB_REPOSITORY": "o/r"}, clear=False),
                mock.patch("requests.get", side_effect=fake_get),
            ):
                cnt = acl.download_from_github_artifacts("02_พระไตรปิฎก_SuttaCentral", dest, limit=3)
            self.assertEqual(cnt, 1)
            files = [p.name for p in dest.glob("*.mp4")]
            self.assertEqual(files, ["12345_tripitaka_ud1.mp4"])

    def test_audio_mastering_stereo_first_and_transient_rescue(self) -> None:
        import audio_mastering as am

        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "mono.mp4"
            out = Path(td) / "out.mp4"
            inp.write_bytes(b"MP4")
            seen_afs = []
            seq_stats = [
                '{\n  "input_i": "-24.10",\n  "input_tp": "-10.60",\n  "input_lra": "5.50",\n  "input_thresh": "-34.00",\n  "target_offset": "1.23"\n}\n',
                '{\n  "input_i": "-16.20",\n  "input_tp": "-1.30",\n  "input_lra": "4.00",\n  "input_thresh": "-26.00",\n  "target_offset": "1.70"\n}\n',
                '{\n  "input_i": "-14.55",\n  "input_tp": "-1.35",\n  "input_lra": "3.80",\n  "input_thresh": "-24.50",\n  "target_offset": "0.05"\n}\n',
            ]
            stat_idx = {"i": 0}

            def fake_run_2pass(cmd, **_kw):
                af = cmd[cmd.index("-af") + 1] if "-af" in cmd else ""
                seen_afs.append(af)
                if cmd[-1] == "-":
                    idx = min(stat_idx["i"], len(seq_stats) - 1)
                    stat_idx["i"] += 1
                    return mock.MagicMock(returncode=0, stdout="", stderr=seq_stats[idx])
                Path(cmd[-1]).write_bytes(b"OUT")
                return _mock_proc(0)

            with mock.patch("audio_mastering.subprocess.run", side_effect=fake_run_2pass):
                res_m = am.normalize_and_duck_audio(inp, out, auto_pick_bgm=False, compress_transients=True, target_lufs=-14.5, true_peak_db=-1.5)
            self.assertEqual(res_m["post_trim_iterations"], 1)
            self.assertEqual(res_m["measured_lufs"], -14.55)
            self.assertTrue(seen_afs[0].startswith("aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,acompressor=threshold=-24dB:ratio=5:attack=2:release=100:makeup=6dB,loudnorm="))
            self.assertIn("volume=+9.60dB", seen_afs[1])
            self.assertIn("alimiter=limit=0.841", seen_afs[1])
            # Post-limiter trim boosted delta above +9.60dB after seeing -16.20
            self.assertIn("volume=+11.73dB", seen_afs[3])

            seen_fb = []

            def fake_run_fallback(cmd, **_kw):
                af = cmd[cmd.index("-af") + 1] if "-af" in cmd else ""
                seen_fb.append(af)
                if cmd[-1] != "-":
                    Path(cmd[-1]).write_bytes(b"OUT")
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with mock.patch("audio_mastering.subprocess.run", side_effect=fake_run_fallback):
                am.normalize_and_duck_audio(inp, out, auto_pick_bgm=False, compress_transients=True, target_lufs=-14.5, true_peak_db=-1.5)
            self.assertIn("linear=false", seen_fb[1])
            self.assertIn("alimiter=limit=0.841", seen_fb[1])

    def test_tripitaka_engine_has_shutil_for_qc_replace(self) -> None:
        import tripitaka_audiobook_engine as tae
        self.assertTrue(hasattr(tae, "shutil"))
        self.assertTrue(callable(tae.shutil.copy2))


if __name__ == "__main__":
    unittest.main()
